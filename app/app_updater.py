"""Fetch and install a verified Simagic Bridge release on explicit request."""

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import gzip
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
from struct import Struct
import tarfile
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zlib

from bridge_state import reserve_bridge_lock


VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", re.ASCII)
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}", re.ASCII)
ELF_MACHINES = {"x86_64": 62, "aarch64": 183}
ELF_HEADER = Struct("<16sHHIQQQIHHHHHH")
ELF_PROGRAM_HEADER_SIZE = 56
ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com",
               "github-releases.githubusercontent.com"}
METADATA_LIMIT = 1024 * 1024
DOWNLOAD_LIMIT = 32 * 1024 * 1024
ARCHIVE_LIMIT = 64 * 1024 * 1024
MEMBER_LIMIT = 128
MANIFEST = "app/release.json"
EXECUTABLES = {"Simagic Bridge", "app/assetto-corsa-ffb", "app/simagic-ffb-run"}
REQUIRED_FILES = EXECUTABLES | {MANIFEST, "README.md"} | {
    f"app/{name}.py" for name in (
        "alpha_profile", "app_updater", "bridge_state", "gts_lighting", "gts_lighting_widget",
        "gts_rpm", "gts_rpm_matrix", "local_gain", "motor", "rpm_telemetry", "setup_admin", "setup_bootstrap",
        "setup_requirements", "simagic_ffb_gui",
        "update_widget", "wheel_probe", "wheel_visibility", "wheelbase_presets", "wheelbase_settings",
        "wheelbase_widget",
    )
}
OPTIONAL_EXECUTABLES = {"install.sh"}
STABLE_LINKS = {"simagic-ffb-gui": "Simagic Bridge", "simagic-ffb-run": "app/simagic-ffb-run"}


class UpdateError(ValueError):
    """A problem that can be reported in the update panel."""


@dataclass(frozen=True)
class Build:
    version: str
    github_repo: str


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str


def version_key(version):
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise UpdateError("Expected a release version in MAJOR.MINOR.PATCH format.")
    return tuple(map(int, version.split(".")))


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise UpdateError("The release metadata contains duplicate fields.")
    return fields


def read_build(directory):
    try:
        with (directory / MANIFEST).open("rb") as manifest:
            data = manifest.read(4097)
        if len(data) > 4096:
            raise UpdateError("The release manifest is too large.")
        fields = json.loads(data, object_pairs_hook=unique_fields)
    except UpdateError:
        raise
    except (OSError, ValueError, RecursionError) as error:
        raise UpdateError("Could not read the release manifest.") from error
    if not isinstance(fields, dict) or fields.keys() != {"version", "github_repo"}:
        raise UpdateError("Invalid release manifest.")
    return release_build(fields["version"], fields["github_repo"])


def release_build(version, repo):
    version_key(version)
    if repo != "" and (not isinstance(repo, str) or not REPOSITORY.fullmatch(repo)
                       or repo.partition("/")[2] in {".", ".."}):
        raise UpdateError("Invalid GitHub release repository in the manifest.")
    return Build(version, repo)


class GitHubRedirects(HTTPRedirectHandler):
    def __init__(self, asset):
        self.asset = asset

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            destination = urlsplit(newurl)
        except ValueError as error:
            raise UpdateError("GitHub returned an unexpected redirect.") from error
        if (not self.asset or destination.scheme != "https"
                or destination.netloc not in ASSET_HOSTS or destination.fragment):
            raise UpdateError("GitHub returned an unexpected redirect.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@contextmanager
def github_response(url, *, asset):
    headers = {"User-Agent": "Simagic-Bridge"}
    if not asset:
        headers.update({"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    request = Request(url, headers=headers)
    try:
        with build_opener(GitHubRedirects(asset)).open(request, timeout=15) as response:
            if response.status != 200:
                raise UpdateError("GitHub returned an unexpected response.")
            yield response
    except HTTPError as error:
        if error.code == 404 and not asset:
            raise UpdateError("The configured GitHub repository has no accessible release.") from error
        raise UpdateError(f"GitHub returned HTTP {error.code}.") from error
    except UpdateError:
        raise
    except ValueError as error:
        raise UpdateError("GitHub returned an unexpected response.") from error
    except (OSError, HTTPException) as error:
        raise UpdateError("Could not connect to GitHub. Try again later.") from error


def response_chunks(response, limit):
    size = 0
    deadline = time.monotonic() + 60
    while True:
        chunk = response.read1(64 * 1024)
        if time.monotonic() > deadline:
            raise UpdateError("The GitHub download timed out.")
        if not chunk:
            return
        size += len(chunk)
        if size > limit:
            raise UpdateError("The GitHub response exceeds its expected size.")
        yield chunk


def asset_url(repository, version, architecture):
    name = f"simagic-bridge-linux-{architecture}.tar.gz"
    return f"https://github.com/{repository}/releases/download/v{version}/{name}"


def latest_release(build, architecture, transport):
    endpoint = f"https://api.github.com/repos/{build.github_repo}/releases/latest"
    with transport(endpoint, asset=False) as response:
        data = b"".join(response_chunks(response, METADATA_LIMIT))
    try:
        fields = json.loads(data, object_pairs_hook=unique_fields)
    except UpdateError:
        raise
    except (ValueError, RecursionError) as error:
        raise UpdateError("GitHub returned invalid release metadata.") from error
    if (not isinstance(fields, dict) or fields.get("draft") is not False
            or fields.get("prerelease") is not False):
        raise UpdateError("GitHub did not return a stable public release.")
    tag = fields.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise UpdateError("The GitHub release tag must use vMAJOR.MINOR.PATCH.")
    version = tag[1:]
    if version_key(version) <= version_key(build.version):
        return None

    url = asset_url(build.github_repo, version, architecture)
    assets = fields.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("GitHub did not return a list of release files.")
    entries = [item for item in assets if isinstance(item, dict) and item.get("name") == url.rsplit("/", 1)[1]]
    if len(entries) != 1:
        raise UpdateError(f"The release has no unique Linux {architecture} package.")
    asset = entries[0]
    size = asset.get("size")
    digest = asset.get("digest")
    if (asset.get("state") != "uploaded" or asset.get("browser_download_url") != url
            or type(size) is not int or not 0 < size <= DOWNLOAD_LIMIT):
        raise UpdateError("GitHub returned invalid release package details.")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise UpdateError("GitHub did not provide a SHA-256 checksum for the package.")
    return Release(version, url, size, digest.removeprefix("sha256:"))


def download_release(release, archive, transport):
    digest = hashlib.sha256()
    with transport(release.url, asset=True) as response, archive.open("xb") as output:
        for chunk in response_chunks(response, release.size):
            digest.update(chunk)
            output.write(chunk)
        if output.tell() != release.size or digest.hexdigest() != release.sha256:
            raise UpdateError("The package does not match GitHub’s size and SHA-256 checksum.")


def extract_release(archive, directory):
    """Extract a bounded, flat release tree with explicitly controlled file modes."""
    directory.mkdir(mode=0o700)
    unpacked = directory.parent / "release.tar"
    try:
        with gzip.open(archive, "rb") as compressed, unpacked.open("xb") as output:
            for chunk in iter(lambda: compressed.read(64 * 1024), b""):
                if output.tell() + len(chunk) > ARCHIVE_LIMIT:
                    raise UpdateError("The unpacked release is too large.")
                output.write(chunk)

        with tarfile.open(unpacked, mode="r:") as bundle:
            entries = set()
            files = set()
            for index, member in enumerate(bundle):
                if index >= MEMBER_LIMIT:
                    raise UpdateError("The release contains too many archive entries.")
                raw_name = member.name.removeprefix("./")
                path = PurePosixPath(raw_name)
                name = path.as_posix()
                if raw_name != name or name in entries:
                    raise UpdateError("The release contains an unexpected archive entry.")
                entries.add(name)
                if member.isdir() and name in {".", "app"}:
                    continue
                runtime_module = len(path.parts) == 2 and path.parts[0] == "app" and re.fullmatch(
                    r"[A-Za-z_][A-Za-z_0-9]*\.py", path.name)
                if (member.type not in {tarfile.REGTYPE, tarfile.AREGTYPE}
                        or member.issparse() or not 0 <= member.size <= ARCHIVE_LIMIT
                        or (name not in REQUIRED_FILES | OPTIONAL_EXECUTABLES and not runtime_module)):
                    raise UpdateError("The release contains an unexpected archive entry.")
                files.add(name)
                target = directory / name
                target.parent.mkdir(exist_ok=True)
                with bundle.extractfile(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(0o755 if name in EXECUTABLES | OPTIONAL_EXECUTABLES else 0o644)

            # tarfile stops even on some truncated or invalid headers. A finished
            # release has at least two zero blocks and only padding after them.
            bundle.fileobj.seek(bundle.offset)
            ending = bundle.fileobj.read(2 * tarfile.BLOCKSIZE)
            if ending != bytes(2 * tarfile.BLOCKSIZE) or any(
                chunk.strip(b"\x00") for chunk in iter(lambda: bundle.fileobj.read(64 * 1024), b"")
            ):
                raise UpdateError("The release archive is damaged.")
    except (gzip.BadGzipFile, EOFError, tarfile.TarError, zlib.error) as error:
        raise UpdateError("The release archive is damaged.") from error
    if not REQUIRED_FILES <= files:
        raise UpdateError("The release is missing required application files.")


def check_launcher(directory, architecture):
    with (directory / "Simagic Bridge").open("rb") as launcher:
        header = launcher.read(ELF_HEADER.size)
        size = os.fstat(launcher.fileno()).st_size
    if len(header) != ELF_HEADER.size:
        raise UpdateError("The package launcher has an incomplete ELF header.")
    ident, kind, machine, version, _, phoff, _, _, ehsize, phsize, phnum, *_ = ELF_HEADER.unpack(header)
    if ident[:7] != b"\x7fELF\x02\x01\x01" or machine != ELF_MACHINES[architecture]:
        raise UpdateError("The package launcher is for a different platform.")
    if (kind not in (2, 3) or version != 1 or ehsize != ELF_HEADER.size
            or phsize != ELF_PROGRAM_HEADER_SIZE or phnum == 0
            or phoff < ehsize or phoff + phsize * phnum > size):
        raise UpdateError("The package launcher has an invalid ELF program header table.")


@contextmanager
def reserve_update():
    with ExitStack() as stack:
        try:
            stack.enter_context(reserve_bridge_lock())
        except BlockingIOError as error:
            raise UpdateError("Stop the running bridge and try the update again.") from error
        except OSError as error:
            raise UpdateError("The bridge runtime lock could not be verified.") from error
        yield


def same_payload(staging, destination):
    """Recognize an intact release left after interruption before activation."""
    for name in (".", "app"):
        old_dir = destination / name
        if old_dir.is_symlink() or not old_dir.is_dir():
            return False
        old_entries = {entry.name: entry for entry in old_dir.iterdir()}
        new_entries = {entry.name: entry for entry in (staging / name).iterdir()}
        if old_entries.keys() != new_entries.keys():
            return False
        for filename, new_file in new_entries.items():
            old_file = old_entries[filename]
            if old_file.is_symlink():
                return False
            if new_file.is_file():
                if not old_file.is_file() or old_file.stat().st_mode != new_file.stat().st_mode:
                    return False
                with new_file.open("rb") as new, old_file.open("rb") as old:
                    for chunk in iter(lambda: new.read(64 * 1024), b""):
                        if chunk != old.read(len(chunk)):
                            return False
                    if old.read(1):
                        return False
    return True


class Updater:
    def __init__(self, directory, *, home=None, transport=github_response, architecture=None):
        self.directory = directory.resolve()
        self.home = Path.home() if home is None else home
        self.root = self.home / ".local/share/assetto-corsa-ffb"
        self.versions = self.root / "versions"
        self.current = self.root / "current"
        self.transport = transport
        self.build = read_build(self.directory)
        self.architecture = platform.machine() if architecture is None else architecture

    def managed(self):
        expected = self.versions / self.build.version
        try:
            if (self.root.is_symlink() or self.versions.is_symlink() or expected.is_symlink()
                    or self.directory != expected.resolve(strict=True)
                    or self.current.readlink() != Path("versions") / self.build.version):
                return False
            for name, target in STABLE_LINKS.items():
                link = self.home / ".local/bin" / name
                if (Path(os.path.abspath(link.parent / link.readlink())) != self.current / target
                        or link.resolve(strict=True) != self.directory / target
                        or not link.is_file()):
                    return False
        except (OSError, RuntimeError):
            return False
        return True

    def check(self):
        if not self.build.github_repo:
            raise UpdateError("This build has no GitHub release repository configured.")
        if platform.system() != "Linux" or self.architecture not in ELF_MACHINES:
            raise UpdateError("Updates are unavailable for this platform.")
        return latest_release(self.build, self.architecture, self.transport)

    def install(self, release):
        if (not self.build.github_repo or platform.system() != "Linux"
                or self.architecture not in ELF_MACHINES
                or version_key(release.version) <= version_key(self.build.version)
                or release.url != asset_url(self.build.github_repo, release.version, self.architecture)
                or type(release.size) is not int or not 0 < release.size <= DOWNLOAD_LIMIT
                or not isinstance(release.sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", release.sha256)):
            raise UpdateError("This package cannot update the current build.")
        if not self.managed():
            raise UpdateError("The current managed installation could not be verified. Reopen Simagic Bridge.")
        # Check early without holding the lock across the network request.
        with reserve_update():
            pass

        with tempfile.TemporaryDirectory(prefix=".update-", dir=self.versions,
                                         ignore_cleanup_errors=True) as temporary:
            scratch = Path(temporary)
            archive = scratch / "release.tar.gz"
            staging = scratch / "payload"
            download_release(release, archive, self.transport)
            extract_release(archive, staging)
            if read_build(staging) != Build(release.version, self.build.github_repo):
                raise UpdateError("The package manifest does not match the GitHub release.")
            check_launcher(staging, self.architecture)
            self.activate(release.version, staging)

    def activate(self, version, staging):
        destination = self.versions / version
        pointer = staging.parent / "current"
        pointer.symlink_to(Path("versions") / version)
        with reserve_update():
            if not self.managed():
                raise UpdateError("The managed installation changed during the download. Reopen Simagic Bridge.")
            installed = False
            try:
                if not os.path.lexists(destination):
                    staging.rename(destination)
                    installed = True
                elif not same_payload(staging, destination):
                    raise UpdateError("A different installation already uses this release version.")
                # One rename commits both stable entry points. The old release stays in versions.
                pointer.replace(self.current)
            except OSError as error:
                if installed:
                    shutil.rmtree(destination)
                raise UpdateError("Could not activate the update. The previous version is still active.") from error
