"""Check bridge setup using import checks and read-only device metadata."""

from dataclasses import dataclass
from importlib import import_module
import os
from pathlib import Path
import stat

import alpha_profile as alpha
from wheel_visibility import BUBBLEWRAP


@dataclass(frozen=True)
class SetupStatus:
    missing: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()


@dataclass(frozen=True)
class WheelConnection:
    devices: tuple[tuple[Path, tuple[str, int]], ...]
    permissions: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()
    waiting_for_nodes: bool = False


def _can_import(*modules: str) -> bool:
    try:
        for module in modules:
            import_module(module)
    except (ImportError, OSError, RuntimeError):
        return False
    return True


def _wheel_access(wheels=None) -> tuple[bool, list[str]]:
    if wheels is None:
        try:
            wheels = alpha._usb_candidates()
        except (OSError, RuntimeError):
            return False, ["Cannot read SIMAGIC wheel identification from sysfs."]
    if not wheels:
        return False, ["Connect an original SIMAGIC Alpha, Alpha Mini or Alpha Ultimate in normal USB mode."]
    if len(wheels) != 1:
        return False, ["Multiple supported SIMAGIC wheelbases detected. Connect one to check device access."]

    usb_path, (model, _) = next(iter(wheels.items()))
    try:
        event = alpha._primary_event(usb_path, model)
    except (OSError, RuntimeError, ValueError):
        return False, ["Could not identify a single steering event for the connected SIMAGIC wheelbase."]

    denied = False
    notices = []
    event_path = alpha.DEVICES / "input" / event.name
    try:
        if alpha._node_matches(event_path.lstat(), event):
            denied = not os.access(event_path, os.R_OK)
        else:
            notices.append("The SIMAGIC steering input device node could not be verified.")
    except PermissionError:
        denied = True
    except (OSError, UnicodeError):
        notices.append("The SIMAGIC steering input device node is unavailable.")

    hid = next((parent for parent in event.parents if alpha.HID_INTERFACE.fullmatch(parent.name)), None)
    try:
        raw_path = alpha._raw_path(hid) if hid is not None and usb_path in hid.parents else None
        if raw_path is None:
            notices.append("Could not verify a single hidraw device node for the connected SIMAGIC wheelbase.")
        elif not os.access(raw_path, os.R_OK | os.W_OK):
            denied = True
    except PermissionError:
        denied = True
    except (OSError, UnicodeError):
        notices.append("The SIMAGIC wheelbase hidraw device node is unavailable.")
    return denied, notices


def _uinput_access() -> tuple[bool, list[str]]:
    path = alpha.DEVICES / "uinput"
    try:
        if stat.S_ISCHR(path.stat().st_mode):
            return not os.access(path, os.R_OK | os.W_OK), []
    except PermissionError:
        return True, []
    except OSError:
        pass
    return False, ["/dev/uinput is unavailable. Check that the uinput kernel module is loaded."]


def _device_requirements(wheel_access):
    wheel_denied, wheel_notices = wheel_access
    uinput_denied, uinput_notices = _uinput_access()
    permissions = tuple(key for key, denied in (("wheel", wheel_denied), ("uinput", uinput_denied))
                        if denied)
    return permissions, tuple(wheel_notices + uinput_notices)


def wheel_connection() -> WheelConnection | None:
    """Observe supported USB identities and local device access without opening the wheel."""
    try:
        wheels = alpha._usb_candidates()
    except (OSError, RuntimeError):
        return None
    if not wheels:
        return WheelConnection(())
    wheel_access = _wheel_access(wheels)
    permissions, notices = _device_requirements(wheel_access)
    waiting = len(wheels) == 1 and not wheel_access[0] and bool(wheel_access[1])
    return WheelConnection(tuple(sorted(wheels.items())), permissions, notices, waiting)


def check_requirements() -> SetupStatus:
    """Check the current Python environment and device access for this user."""
    missing = []
    if not _can_import("PySide6.QtWidgets"):
        missing.append("pyside6")
    if not _can_import("evdev", "evdev._input"):
        missing.append("evdev")
    if not (BUBBLEWRAP.is_file() and os.access(BUBBLEWRAP, os.X_OK)):
        missing.append("bubblewrap")

    permissions, notices = _device_requirements(_wheel_access())
    return SetupStatus(tuple(missing), permissions, notices)
