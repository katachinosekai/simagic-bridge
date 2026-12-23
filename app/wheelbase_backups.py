"""Keep private before-change copies of verified wheelbase settings."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from uuid import uuid4

from wheelbase_presets import _private, _unique_keys, _validate_settings


_VERSION = 1
_MAX_SIZE = 8192
_STAMP_FORMAT = "%Y%m%dT%H%M%S.%fZ"
_NAME = re.compile(r"(\d{8}T\d{6}\.\d{6}Z)-([0-9a-f]{32})\.json")


def _scope(snapshot):
    return {
        "model": snapshot.model,
        "firmware_number": snapshot._firmware_number,
        "usb_revision": snapshot.identity.usb_revision,
        "descriptor_sha256": snapshot.identity.descriptor_sha256,
    }


def _prefix(scope):
    return sha256(json.dumps(scope, sort_keys=True).encode("ascii")).hexdigest() + "-"


def _directory(*, create=False):
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config_home.is_absolute():
        config_home = Path.home() / ".config"
    directory = config_home / "assetto-corsa-ffb" / "wheelbase-backups"
    return _private_directory(directory, "wheelbase backup", create=create)


def _private_directory(directory: Path, label: str, *, create: bool) -> Path:
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or not _private(info):
        raise PermissionError(f"The {label} directory must be private")
    return directory


def backup_label(name):
    match = _NAME.fullmatch(name)
    if not match:
        raise ValueError("Invalid wheelbase backup name")
    stamp = datetime.strptime(match[1], _STAMP_FORMAT)
    return f"{stamp:%Y-%m-%d %H:%M:%S} UTC · {match[2][:8]}"


def save_backup(snapshot):
    """Atomically save fresh, decoded settings before a wheelbase write."""
    if not snapshot.writable:
        raise ValueError("This wheelbase does not expose a verified writable settings profile")
    scope = _scope(snapshot)
    values = _validate_settings(snapshot.values)
    record = {"version": _VERSION, "wheelbase": scope, "settings": values}
    name = f"{datetime.now(timezone.utc):{_STAMP_FORMAT}}-{uuid4().hex}.json"
    target = _directory(create=True) / (_prefix(scope) + name)
    data = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
    _save_private_backup(target, data)
    return name


def save_gts_report_backup(directory: Path, report: bytes) -> Path:
    """Save the complete raw GTS report before applying a hardware edit."""
    directory = _private_directory(directory, "GTS lighting backup", create=True)
    target = directory / f"{datetime.now(timezone.utc):{_STAMP_FORMAT}}-{uuid4().hex}.bin"
    _save_private_backup(target, report)
    return target


def _save_private_backup(target: Path, data: bytes) -> None:
    directory = target.parent
    with tempfile.NamedTemporaryFile(dir=directory, prefix="backup-", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.link(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    for entry in (directory, directory.parent, directory.parent.parent):
        fd = os.open(entry, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _read_backup(path, snapshot):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or not _private(info):
            raise ValueError("The wheelbase backup must be a private regular file")
        data = file.read(_MAX_SIZE + 1)
    if len(data) > _MAX_SIZE:
        raise ValueError("The wheelbase backup is too large")
    try:
        record = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys)
        if (not isinstance(record, dict) or record.keys() != {"version", "wheelbase", "settings"}
                or type(record["version"]) is not int or record["version"] != _VERSION
                or record["wheelbase"] != _scope(snapshot)):
            raise ValueError("Invalid or incompatible wheelbase backup")
        values = _validate_settings(record["settings"])
        if not values.keys() <= snapshot.values.keys():
            raise ValueError("The backup contains settings unavailable on this wheelbase")
        return values
    except (ValueError, RecursionError) as error:
        raise ValueError("Invalid or incompatible wheelbase backup") from error


def list_backups(snapshot):
    """Return readable backups for this exact wheelbase layout, newest first."""
    try:
        directory = _directory()
    except FileNotFoundError:
        return []
    prefix = _prefix(_scope(snapshot))
    names = []
    for path in directory.iterdir():
        name = path.name.removeprefix(prefix)
        if path.name.startswith(prefix) and _NAME.fullmatch(name):
            try:
                backup_label(name)
                _read_backup(path, snapshot)
            except (OSError, ValueError):
                continue
            names.append(name)
    return sorted(names, reverse=True)


def load_backup(snapshot, name):
    """Load validated settings for a matching wheelbase snapshot."""
    backup_label(name)
    prefix = _prefix(_scope(snapshot))
    try:
        return _read_backup(_directory() / (prefix + name), snapshot)
    except FileNotFoundError as error:
        raise ValueError("The backup is unavailable for this wheelbase and firmware") from error
