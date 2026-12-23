"""Exercise manual GitHub updates without a network or the real user installation."""

from contextlib import contextmanager
from dataclasses import replace
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
from struct import pack
import sys
import tarfile
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from PySide6.QtWidgets import QApplication, QMessageBox

from app_updater import (
    EXECUTABLES, GitHubRedirects, REQUIRED_FILES, STABLE_LINKS, Build, Release,
    UpdateError, Updater, asset_url, reserve_update,
)
from update_widget import UpdateWidget


REPOSITORY = "example/bridge"
BUILD = Build("1.2.3", REPOSITORY)
TARGET = "1.10.0"
ARCHITECTURE = "x86_64"
ELF = pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01", 3, 62, 1, 0, 64, 0, 0,
           64, 56, 1, 0, 0, 0) + bytes(56)
VERSION_URL = asset_url(REPOSITORY, TARGET, ARCHITECTURE)


def manifest(version, repository=REPOSITORY):
    return json.dumps({"version": version, "github_repo": repository}).encode()


def create_archive(extra=None, payload_version=TARGET, launcher=ELF, exclude=()):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        for name in (".", "./app"):
            directory = tarfile.TarInfo(name)
            directory.type = tarfile.DIRTYPE
            archive.addfile(directory)
        for name in sorted(REQUIRED_FILES.difference(exclude)):
            info = tarfile.TarInfo(f"./{name}")
            content = {
                "Simagic Bridge": launcher, "app/release.json": manifest(payload_version),
            }.get(name, b"mock packaged file\n")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        if extra is not None:
            archive.addfile(extra, io.BytesIO())
    return data.getvalue()


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        (self.home / "runtime").mkdir(mode=0o700)
        environment = patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.home / "runtime")})
        environment.start()
        self.addCleanup(environment.stop)
        self.root = self.home / ".local/share/assetto-corsa-ffb"
        self.versions = self.root / "versions"
        self.baseline = self.versions / BUILD.version
        self.baseline.mkdir(parents=True)
        for name in EXECUTABLES:
            entry = self.baseline / name
            entry.parent.mkdir(exist_ok=True)
            entry.write_bytes(b"installed baseline")
        (self.baseline / "app/release.json").write_bytes(manifest(BUILD.version))
        (self.root / "current").symlink_to(f"versions/{BUILD.version}")
        self.bin = self.home / ".local/bin"
        self.bin.mkdir()
        for name, target in STABLE_LINKS.items():
            (self.bin / name).symlink_to(self.root / "current" / target)

        self.set_archive(create_archive())
        self.calls = []
        self.updater = Updater(self.baseline, home=self.home, architecture=ARCHITECTURE,
                               transport=self.transport)

    def set_archive(self, archive):
        self.archive = archive
        digest = hashlib.sha256(archive).hexdigest()
        self.release = Release(TARGET, VERSION_URL, len(archive), digest)
        self.metadata = {
            "tag_name": f"v{TARGET}", "draft": False, "prerelease": False,
            "assets": [{"name": VERSION_URL.rsplit("/", 1)[1], "size": len(archive),
                        "state": "uploaded", "browser_download_url": VERSION_URL,
                        "digest": f"sha256:{digest}"}],
        }

    @contextmanager
    def transport(self, url, *, asset):
        self.calls.append((url, asset))
        with io.BytesIO(self.archive if asset else json.dumps(self.metadata).encode()) as response:
            yield response

    def assert_baseline_active(self):
        self.assertEqual((self.root / "current").readlink(), Path(f"versions/{BUILD.version}"))
        self.assertEqual((self.bin / "simagic-ffb-run").read_bytes(), b"installed baseline")
        self.assertFalse((self.versions / TARGET).exists())
        self.assertEqual(list(self.versions.iterdir()), [self.baseline])

    def test_check_is_metadata_only_and_install_switches_both_links(self):
        self.assertEqual(self.calls, [])
        self.assertEqual(self.updater.check(), self.release)
        self.assertEqual(self.calls, [(f"https://api.github.com/repos/{REPOSITORY}/releases/latest", False)])
        self.assert_baseline_active()
        self.updater.install(self.release)
        self.assertEqual(self.calls[-1], (VERSION_URL, True))
        self.assertFalse(self.updater.managed())
        self.assertEqual((self.baseline / "Simagic Bridge").read_bytes(), b"installed baseline")
        for name, target in STABLE_LINKS.items():
            self.assertEqual((self.bin / name).resolve(), self.versions / TARGET / target)
            self.assertTrue(os.access(self.bin / name, os.X_OK))

    def test_optional_first_install_script_is_executable(self):
        self.set_archive(create_archive(extra=tarfile.TarInfo("install.sh")))
        self.updater.install(self.release)
        self.assertTrue(os.access(self.versions / TARGET / "install.sh", os.X_OK))

    def test_same_and_older_release_do_not_use_assets(self):
        self.metadata["assets"] = []
        for version in (BUILD.version, "1.0.9"):
            self.metadata["tag_name"] = f"v{version}"
            self.assertIsNone(self.updater.check())

    def test_bad_release_metadata(self):
        for field, value in (
            ("size", True), ("size", 1 << 40), ("browser_download_url", "https://elsewhere.test/update"),
            ("digest", None), ("digest", "sha256:bad"), ("name", "wrong-architecture.tar.gz"),
        ):
            with self.subTest(field=field, value=value):
                self.set_archive(create_archive())
                self.metadata["assets"][0][field] = value
                with self.assertRaises(UpdateError):
                    self.updater.check()
        self.metadata["tag_name"] = "v1.2.4-rc1"
        with self.assertRaisesRegex(UpdateError, "MAJOR.MINOR.PATCH"):
            self.updater.check()

    def test_disabled_or_unmanaged_cannot_install(self):
        (self.bin / "simagic-ffb-run").unlink()
        with self.assertRaisesRegex(UpdateError, "managed installation"):
            self.updater.install(self.release)
        self.assertEqual(self.calls, [])
        (self.baseline / "app/release.json").write_bytes(manifest(BUILD.version, ""))
        disabled = Updater(self.baseline, home=self.home, transport=self.transport)
        with self.assertRaisesRegex(UpdateError, "configured"):
            disabled.check()
        self.assertEqual(self.calls, [])

    def test_invalid_archive_does_not_activate(self):
        linked = tarfile.TarInfo("app/redirect.py")
        linked.type = tarfile.SYMTYPE
        linked.linkname = "/home/other-user/file"
        hardlink = tarfile.TarInfo("app/hardlinked.py")
        hardlink.type = tarfile.LNKTYPE
        hardlink.linkname = "app/release.json"
        repeated_directory = tarfile.TarInfo("app")
        repeated_directory.type = tarfile.DIRTYPE
        for archive in (
            create_archive(extra=tarfile.TarInfo("../outside")),
            create_archive(extra=tarfile.TarInfo("/app/bad.py")),
            create_archive(extra=tarfile.TarInfo("app/release.json")),
            create_archive(extra=linked), create_archive(extra=hardlink),
            create_archive(extra=repeated_directory),
            create_archive(payload_version="2.0.0"), create_archive(launcher=b"not the launcher"),
            create_archive(launcher=ELF[:64]),
            create_archive(exclude={"app/simagic-ffb-run"}),
            gzip.compress(gzip.decompress(create_archive()) + b"trailing content"),
        ):
            self.set_archive(archive)
            with self.assertRaises(UpdateError):
                self.updater.install(self.release)
            self.assert_baseline_active()

    def test_invalid_release_descriptor_is_rejected_before_download(self):
        for release in (replace(self.release, size=True), replace(self.release, sha256="invalid")):
            with self.subTest(release=release), self.assertRaises(UpdateError):
                self.updater.install(release)
        self.assertFalse(self.calls)

    def test_checksum_mismatch_does_not_activate(self):
        self.archive = bytes(len(self.archive))
        with self.assertRaisesRegex(UpdateError, "SHA-256"):
            self.updater.install(self.release)
        self.assert_baseline_active()

    def test_install_rechecks_bridge_lock_after_download(self):
        @contextmanager
        def busy_bridge_during_activation(url, *, asset):
            with self.transport(url, asset=asset) as response:
                yield response
            lock = reserve_update()
            lock.__enter__()
            self.addCleanup(lock.__exit__, None, None, None)

        self.updater.transport = busy_bridge_during_activation
        with self.assertRaisesRegex(UpdateError, "Stop the running bridge"):
            self.updater.install(self.release)
        self.assert_baseline_active()

    def test_install_rejects_unverifiable_runtime_before_download(self):
        with (
            patch("app_updater.reserve_bridge_lock", side_effect=OSError("runtime verification failed")),
            self.assertRaisesRegex(UpdateError, "runtime lock could not be verified"),
        ):
            self.updater.install(self.release)
        self.assertFalse(self.calls)
        self.assert_baseline_active()

    def test_failed_switch_rolls_back_new_release(self):
        with patch.object(Path, "replace", side_effect=PermissionError("simulated failure")):
            with self.assertRaisesRegex(UpdateError, "previous version is still active"):
                self.updater.install(self.release)
        self.assert_baseline_active()
        self.updater.install(self.release)
        self.assertEqual((self.root / "current").readlink(), Path(f"versions/{TARGET}"))

    def test_redirect_only_to_https_asset_origin(self):
        redirect = GitHubRedirects(asset=True)
        request = Request(VERSION_URL)
        for url in (
            "http://release-assets.githubusercontent.com/update",
            "https://release-assets.githubusercontent.com.example.com/update",
            "https://other-host@release-assets.githubusercontent.com/update",
            "https://api.github.com/repos/other/repository",
        ):
            with self.subTest(url=url), self.assertRaises(UpdateError):
                redirect.redirect_request(request, None, 302, "Found", {}, url)
        known = "https://release-assets.githubusercontent.com/update?signature=test"
        self.assertEqual(redirect.redirect_request(request, None, 302, "Found", {}, known).full_url, known)


class UpdateWidgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def finish_operation(self, widget):
        deadline = time.monotonic() + 3
        while widget.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertFalse(widget.busy)

    def test_check_and_confirmation_are_required(self):
        with patch("update_widget.Updater") as updater:
            api = updater.return_value
            api.managed.return_value = True
            api.build = BUILD
            api.check.return_value = Release(TARGET, VERSION_URL, 100, "0" * 64)
            widget = UpdateWidget()
            widget.show()
            changes = []
            widget.busy_changed.connect(changes.append)
            self.assertFalse(widget.update_button.isEnabled())
            api.check.assert_not_called()
            api.install.assert_not_called()

            widget.check_button.click()
            self.finish_operation(widget)
            api.check.assert_called_once()
            self.assertTrue(widget.update_button.isEnabled())
            api.install.assert_not_called()

            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                widget.update_button.click()
            api.install.assert_not_called()
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                widget.update_button.click()
            self.finish_operation(widget)
            api.install.assert_called_once_with(api.check.return_value)
            self.assertIn("Restart Simagic Bridge", widget.status_label.text())
            self.assertEqual(changes, [True, False, True, False])
            widget.close()


if __name__ == "__main__":
    unittest.main()
