"""Remember the user's local gain opt-in for an unverified Alpha profile."""

from collections.abc import Mapping
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import tempfile


_MODELS = ("Alpha", "Alpha Mini", "Alpha Ultimate")
_USB_ID = "0483:0522"
_MARKER = b"enabled-v1\n"


def _profile_key(report: Mapping) -> str | None:
    model = report.get("model")
    descriptor = report.get("descriptor_sha256")
    revision = report.get("usb_revision")
    if (model not in _MODELS or report.get("usb_id") != _USB_ID
            or report.get("verified") is not False or report.get("trial_allowed") is not True
            or report.get("output_matches") is not True or "usb_revision" not in report):
        return None
    if not isinstance(descriptor, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", descriptor):
        return None
    if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{4}", revision)):
        return None
    identity = "\n".join((model, _USB_ID, revision or "", descriptor.lower()))
    return sha256(identity.encode("ascii")).hexdigest()


def local_gain_eligible(report: Mapping) -> bool:
    return _profile_key(report) is not None


def _directory() -> Path:
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config_home.is_absolute():
        config_home = Path.home() / ".config"
    return config_home / "assetto-corsa-ffb" / "alpha-local-gain"


def _private(info: os.stat_result) -> bool:
    return info.st_uid == os.geteuid() and not (info.st_mode & 0o077)


def _check_directory(directory: Path) -> None:
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or not _private(info):
        raise PermissionError("The local gain settings directory must be private")


def local_gain_enabled(report: Mapping) -> bool:
    key = _profile_key(report)
    if key is None:
        return False
    try:
        directory = _directory()
        _check_directory(directory)
        fd = os.open(directory / key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as marker:
            info = os.fstat(marker.fileno())
            return (stat.S_ISREG(info.st_mode) and _private(info)
                    and marker.read(len(_MARKER) + 1) == _MARKER)
    except (OSError, RuntimeError):
        return False


def set_local_gain(report: Mapping, enabled: bool) -> None:
    if not isinstance(enabled, bool):
        raise ValueError("Local gain must be enabled or disabled")
    key = _profile_key(report)
    if key is None:
        if enabled:
            raise ValueError("This wheel profile is ineligible for local gain")
        return

    directory = _directory()
    if not enabled:
        try:
            _check_directory(directory)
            (directory / key).unlink()
        except FileNotFoundError:
            pass
        return

    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_directory(directory)
    with tempfile.NamedTemporaryFile(dir=directory, prefix="setting-", delete=False) as marker:
        temporary = Path(marker.name)
        try:
            marker.write(_MARKER)
            marker.close()
            temporary.replace(directory / key)
        finally:
            temporary.unlink(missing_ok=True)
