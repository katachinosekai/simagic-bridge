"""Keep named wheelbase settings locally without accessing the wheel."""

from collections.abc import Mapping
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from alpha_profile import MODELS
from wheelbase_settings import SETTINGS


_VERSION = 1
_MAX_SIZE = 8192
_FIRMWARE_VERSION = re.compile(r"v[1-9][0-9]{0,2}")
_FIELDS = {"version", "name", "model", "firmware", "firmware_number", "settings"}


def _scope(model: str, firmware: str, firmware_number: int | None) -> tuple:
    if not isinstance(model, str) or model not in MODELS.values():
        raise ValueError("Unsupported wheelbase preset model")
    if not isinstance(firmware, str) or not _FIRMWARE_VERSION.fullmatch(firmware):
        raise ValueError("Invalid wheelbase preset firmware version")
    if firmware_number is not None and (
        type(firmware_number) is not int or not 0 < firmware_number < 0xFFFF
        or firmware != f"v{firmware_number % 1000}"
    ):
        raise ValueError("Invalid wheelbase preset firmware number")
    return model, firmware, firmware_number


def _validate_name(name: str) -> None:
    if (not isinstance(name, str) or not 1 <= len(name) <= 64
            or name != name.strip() or not name.isprintable()
            or name in (".", "..") or "/" in name or "\\" in name):
        raise ValueError("Enter a preset name with 1–64 printable characters and no slashes or surrounding spaces")


def _validate_settings(values: Mapping) -> dict[str, int]:
    if not isinstance(values, Mapping) or not values:
        raise ValueError("A wheelbase preset must contain at least one setting")
    values = dict(values)
    for key, value in values.items():
        if key not in SETTINGS:
            raise ValueError("The wheelbase preset contains an unsupported setting")
        label, lower, upper, unit = SETTINGS[key]
        if type(value) is not int or not lower <= value <= upper:
            raise ValueError(f"{label} must be an integer from {lower}{unit} to {upper}{unit}")
    return values


def _directory(*, create: bool = False) -> Path:
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config_home.is_absolute():
        config_home = Path.home() / ".config"
    directory = config_home / "assetto-corsa-ffb" / "wheelbase-presets"
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or not _private(info):
        raise PermissionError("The wheelbase presets directory must be private")
    return directory


def _private(info: os.stat_result) -> bool:
    return info.st_uid == os.geteuid() and not (info.st_mode & 0o077)


def _prefix(scope: tuple) -> str:
    return sha256(json.dumps(scope).encode("ascii")).hexdigest() + "-"


def _filename(scope: tuple, name: str) -> str:
    return _prefix(scope) + sha256(name.encode("utf-8")).hexdigest() + ".json"


def _unique_keys(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate keys in preset data")
    return result


def _read_preset(path: Path, scope: tuple) -> tuple[str, dict[str, int]]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or not _private(info):
            raise ValueError("The wheelbase preset must be a private regular file")
        data = file.read(_MAX_SIZE + 1)
    if len(data) > _MAX_SIZE:
        raise ValueError("The wheelbase preset is too large")
    try:
        preset = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as error:
        raise ValueError("Invalid wheelbase preset JSON") from error
    if (not isinstance(preset, dict) or preset.keys() != _FIELDS
            or type(preset["version"]) is not int or preset["version"] != _VERSION):
        raise ValueError("Unsupported wheelbase preset format or version")
    if _scope(preset["model"], preset["firmware"], preset["firmware_number"]) != scope:
        raise ValueError("The preset is for a different wheelbase model or firmware")
    name = preset["name"]
    _validate_name(name)
    if path.name != _filename(scope, name):
        raise ValueError("The stored wheelbase preset name does not match its file")
    return name, _validate_settings(preset["settings"])


def list_presets(model: str, firmware: str, *, firmware_number: int | None = None) -> list[str]:
    """Return the names of readable presets for the supplied wheelbase and firmware."""
    scope = _scope(model, firmware, firmware_number)
    try:
        directory = _directory()
    except FileNotFoundError:
        return []
    names = []
    prefix = _prefix(scope)
    for path in directory.iterdir():
        if path.name.startswith(prefix) and path.suffix == ".json":
            try:
                name, _ = _read_preset(path, scope)
            except (OSError, ValueError):
                continue
            names.append(name)
    return sorted(names, key=lambda name: (name.casefold(), name))


def save_preset(model: str, firmware: str, name: str, values: Mapping, *,
                firmware_number: int | None = None, overwrite: bool = False) -> None:
    """Atomically save local values, keeping an existing name unless overwrite is requested."""
    scope = _scope(model, firmware, firmware_number)
    _validate_name(name)
    settings = _validate_settings(values)
    directory = _directory(create=True)
    target = directory / _filename(scope, name)
    preset = {"version": _VERSION, "name": name, "model": model, "firmware": firmware,
              "firmware_number": firmware_number, "settings": settings}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                     prefix="preset-", delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(preset, file, ensure_ascii=False, indent=2, sort_keys=True)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
            file.close()
            if overwrite:
                temporary.replace(target)
            else:
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    raise FileExistsError("A wheelbase preset with that name already exists") from None
        finally:
            temporary.unlink(missing_ok=True)


def load_preset(model: str, firmware: str, name: str, *, firmware_number: int | None = None) -> dict[str, int]:
    """Return local values for staging. Presets may contain a subset of current settings."""
    scope = _scope(model, firmware, firmware_number)
    _validate_name(name)
    _, values = _read_preset(_directory() / _filename(scope, name), scope)
    return values


def delete_preset(model: str, firmware: str, name: str, *, firmware_number: int | None = None) -> None:
    """Remove a local preset after the caller confirms the deletion."""
    scope = _scope(model, firmware, firmware_number)
    _validate_name(name)
    (_directory() / _filename(scope, name)).unlink()
