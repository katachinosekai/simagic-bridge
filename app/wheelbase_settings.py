"""Read and apply supported SIMAGIC Alpha Ultimate settings over Linux hidraw.

Wire-format reference: JacKeTUs/simagic-ff (GPL-2.0), commit 6fa8c4bc,
hid-simagic-settings.c/.h and hid-simagic-sysfs.c. This module implements
the feature-report layout using Python's Linux hidraw interface.
https://github.com/JacKeTUs/simagic-ff/tree/6fa8c4bc6e9ad09e3913630978f742785fdf6428
"""

from contextlib import contextmanager
from dataclasses import dataclass
from fcntl import ioctl
import os
import stat
from struct import pack_into, unpack, unpack_from
from time import sleep

from evdev import _input, ecodes

from alpha_profile import HID_USB_ALPHA, WheelProfile, canonical_model, select_wheel
from bridge_state import reserve_wheel_access
from motor import HIDIOCGFEATURE_64, HIDIOCGRAWINFO


SETTINGS = {
    "max_angle": ("Maximum steering angle", 90, 2520, "°"),
    "ff_strength": ("Force feedback strength", -100, 100, "%"),
    "max_torque": ("Max Torque", 0, 100, "%"),
    "smoothness": ("Smoothness", 0, 10, ""),
    "feedback_frequency": ("Feedback Frequency", 0, 9, ""),
    "wheel_rotation_speed": ("Wheel rotation speed", 0, 100, "%"),
    "mechanical_centering": ("Mechanical spring", 0, 100, "%"),
    "mechanical_damper": ("Mechanical damping", 0, 100, "%"),
    "center_damper": ("Center damping", 0, 100, "%"),
    "mechanical_friction": ("Mechanical friction", 0, 100, "%"),
    "game_centering": ("Game spring", 0, 200, "%"),
    "game_inertia": ("Game inertia", 0, 200, "%"),
    "game_damper": ("Game damping", 0, 200, "%"),
    "game_friction": ("Game friction", 0, 200, "%"),
    "angle_lock": ("Steering lock angle", 90, 2520, "°"),
    "feedback_detail": ("Feedback detail", 0, 100, "%"),
    "angle_lock_strength": ("Steering lock strength", 0, 2, ""),
    "mechanical_inertia": ("Mechanical inertia", 0, 100, "%"),
    "filter_level": ("Filter level", 0, 20, ""),
}

_FIELDS = {
    "max_angle": (2, "<H"),
    "ff_strength": (4, "<h"),
    "smoothness": (6, "B"),
    "wheel_rotation_speed": (7, "B"),
    "mechanical_centering": (8, "B"),
    "mechanical_damper": (9, "B"),
    "center_damper": (10, "B"),
    "mechanical_friction": (11, "B"),
    "game_centering": (12, "B"),
    "game_inertia": (13, "B"),
    "game_damper": (14, "B"),
    "game_friction": (15, "B"),
    "angle_lock": (16, "<H"),
    "feedback_detail": (18, "B"),
    "feedback_frequency": (19, "B"),
    "angle_lock_strength": (20, "B"),
    "mechanical_inertia": (22, "B"),
    "max_torque": (23, "B"),
    "filter_level": (50, "B"),
}
_LEGACY_FIELDS = ("max_angle", "ff_strength", "mechanical_damper")
# Each command copies its full live status range to preserve unrelated bytes.
# The Alpha EVO slew-rate byte at 52 must be preserved in the filter command.
_GROUPS = {
    1: (b"\x80\x01", slice(2, 16)),
    2: (b"\x80\x02", slice(16, 24)),
    4: (b"\x80\x10\x39\x00\x07", slice(48, 53)),
}
_VERIFIED_STATUS_RANGES = (slice(0, 24), slice(47, 53), slice(58, 60))
_STATUS_ID = 0x81
_REPORT_LENGTH = 64
_WHEEL_CHANNEL_OFFSET = 55
_FIRMWARE_OFFSET = 58
_HIDIOCSFEATURE_64 = 0xC0404806
_OPEN_FLAGS = os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOFOLLOW


@dataclass(frozen=True)
class WheelbaseSettings:
    model: str
    firmware: str
    values: dict[str, int]
    identity: WheelProfile
    _firmware_number: int
    wheel_channel: int | None = None
    writable: bool = True
    verified_firmware: bool = True


def _current_profile() -> WheelProfile:
    profile = select_wheel()
    if not profile.verified or not profile.output_matches or profile.raw_path is None:
        raise ValueError("Wheelbase settings require a verified SIMAGIC Alpha Ultimate in normal USB mode")
    return profile


def _same_node(fd, path):
    opened = os.fstat(fd)
    current = path.lstat()
    return stat.S_ISCHR(opened.st_mode) and (opened.st_dev, opened.st_ino, opened.st_rdev) == (
        current.st_dev, current.st_ino, current.st_rdev
    )


def _require_same_device(fd, profile):
    if _current_profile() != profile or not _same_node(fd, profile.raw_path):
        raise ValueError("The selected wheelbase changed. Read wheelbase settings again")


def _matches_settings_layout(profile):
    return profile.verified and profile.output_matches and profile.usb_revision == "0210"


def _supports_writes(profile, firmware):
    return _matches_settings_layout(profile) and firmware == 18195


@contextmanager
def _device(profile, *, write=False):
    mode = os.O_RDWR if write else os.O_RDONLY
    fd = os.open(profile.raw_path, mode | _OPEN_FLAGS)
    try:
        if unpack("=Ihh", ioctl(fd, HIDIOCGRAWINFO, bytes(8))) != HID_USB_ALPHA:
            raise ValueError("Raw HID device does not match the selected Alpha Ultimate")
        _require_same_device(fd, profile)
        yield fd
    finally:
        os.close(fd)


def _validate(name, value):
    if name not in SETTINGS:
        raise ValueError(f"Unsupported wheelbase setting: {name}")
    label, lower, upper, unit = SETTINGS[name]
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{label} must be an integer from {lower}{unit} to {upper}{unit}")


def _read_status(fd):
    status = bytearray(_REPORT_LENGTH)
    status[0] = _STATUS_ID
    if ioctl(fd, HIDIOCGFEATURE_64, status, True) != len(status) or status[:2] != b"\x81\x06":
        raise OSError("Unexpected Alpha Ultimate status report")
    return status


def _decode_settings(status, field_names):
    values = {}
    for name in field_names:
        offset, fmt = _FIELDS[name]
        value = unpack_from(fmt, status, offset)[0]
        try:
            _validate(name, value)
        except ValueError as error:
            raise ValueError(f"The wheelbase reported unsupported values. {error}") from error
        values[name] = value
    return values


def _snapshot(profile, status):
    firmware = unpack_from("<H", status, _FIRMWARE_OFFSET)[0]
    if firmware in (0, 0xFFFF) or firmware % 1000 == 0:
        raise ValueError("Alpha Ultimate reported an invalid firmware version")
    writable = _matches_settings_layout(profile)
    verified = _supports_writes(profile, firmware)
    if writable and not verified:
        try:
            values = _decode_settings(status, _FIELDS)
        except ValueError:
            writable = False
            values = _decode_settings(status, _LEGACY_FIELDS)
    else:
        values = _decode_settings(status, _FIELDS if writable else _LEGACY_FIELDS)
    wheel_channel = status[_WHEEL_CHANNEL_OFFSET] if writable else None
    # The upstream fw_version attribute uses the last three decimal digits.
    return WheelbaseSettings(profile.model, f"v{firmware % 1000}", values, profile, firmware,
                             wheel_channel=wheel_channel, writable=writable,
                             verified_firmware=verified)


def read_settings() -> WheelbaseSettings:
    with reserve_wheel_access():
        profile = _current_profile()
        with _device(profile) as fd:
            settings = _snapshot(profile, _read_status(fd))
            _require_same_device(fd, profile)
    return settings


def _check_rotation(profile, old_angle, angle):
    fd = os.open(profile.event_path, os.O_RDONLY | _OPEN_FLAGS)
    try:
        device = _input.ioctl_devinfo(fd)
        if (device[:3] != HID_USB_ALPHA or canonical_model(device[4]) != profile.model
                or not _same_node(fd, profile.event_path)):
            raise ValueError("The selected wheelbase steering axis changed")
        value, minimum, maximum, *_ = _input.ioctl_EVIOCGABS(fd, ecodes.ABS_X)
    finally:
        os.close(fd)
    span = maximum - minimum
    if span <= 0 or not minimum <= value <= maximum:
        raise ValueError("The wheelbase reported an invalid steering position")
    offset = abs(value - (minimum + maximum) / 2) / span
    # Require the wheel to be within 2% of the axis midpoint and well inside
    # the proposed travel. The latter also covers large reductions in angle.
    if offset > 0.02 or offset * old_angle > angle / 4:
        raise ValueError("Center the steering wheel before changing its steering angles")


def _settings_payload(group, status, changes):
    header, body = _GROUPS[group]
    expected = status.copy()
    for name, value in changes.items():
        offset, fmt = _FIELDS[name]
        pack_into(fmt, expected, offset, value)
    report = bytearray(_REPORT_LENGTH)
    payload = header + expected[body]
    report[:len(payload)] = payload
    return report, expected


def _readback(fd, profile, expected):
    for attempt in range(5):
        if attempt:
            sleep(0.05)
        _require_same_device(fd, profile)
        status = _read_status(fd)
        if all(status[region] == expected[region] for region in _VERIFIED_STATUS_RANGES):
            _require_same_device(fd, profile)
            return status
    raise OSError("The wheelbase did not confirm the requested settings and preservation of related settings")


def apply_settings(snapshot: WheelbaseSettings, changes: dict[str, int]) -> WheelbaseSettings:
    from wheelbase_backups import backup_label, save_backup

    changes = dict(changes)
    for name, value in changes.items():
        _validate(name, value)

    with reserve_wheel_access():
        profile = _current_profile()
        if profile != snapshot.identity:
            raise ValueError("The selected wheelbase changed. Read wheelbase settings again")
        with _device(profile, write=bool(changes)) as fd:
            status = _read_status(fd)
            current = _snapshot(profile, status)
            _require_same_device(fd, profile)
            if not current.writable and any(current.values.get(name) != value for name, value in changes.items()):
                raise ValueError("This Alpha Ultimate settings report is supported for readback only")
            if (current._firmware_number != snapshot._firmware_number or current.values != snapshot.values
                    or current.writable != snapshot.writable):
                raise ValueError("Wheelbase settings changed. Read wheelbase settings again")
            changes = {name: value for name, value in changes.items() if current.values[name] != value}
            if not changes:
                return current
            old_angle = current.values["max_angle"]
            old_lock = current.values["angle_lock"]
            angle = changes.get("max_angle", old_angle)
            lock = changes.get("angle_lock", old_lock)
            if old_lock > old_angle:
                raise ValueError("The current steering lock exceeds the current maximum steering angle")
            if lock > angle:
                raise ValueError(f"Maximum steering angle must be at least the steering lock ({lock}°)")
            changing_travel = "max_angle" in changes or "angle_lock" in changes
            if changing_travel:
                _check_rotation(profile, old_angle, lock)
            try:
                backup = save_backup(current)
            except (OSError, ValueError) as error:
                raise OSError(f"Backup failed. The apply was canceled. {error}") from error
            fresh_status = _read_status(fd)
            _require_same_device(fd, profile)
            if any(fresh_status[region] != status[region] for region in _VERIFIED_STATUS_RANGES):
                raise ValueError("Wheelbase settings changed while saving the backup. Refresh before applying")
            status = fresh_status
            # Lower the existing lock first when it would exceed the new maximum.
            # Otherwise the maximum can go first, including when raising both.
            groups = (2, 1, 4) if angle < old_lock else (1, 2, 4)
            confirmed = False
            try:
                for group in groups:
                    _, body = _GROUPS[group]
                    group_changes = {name: value for name, value in changes.items()
                                     if body.start <= _FIELDS[name][0] < body.stop}
                    if not group_changes:
                        continue
                    if confirmed and ("max_angle" in group_changes or "angle_lock" in group_changes):
                        current_angle = unpack_from("<H", status, _FIELDS["max_angle"][0])[0]
                        _check_rotation(profile, current_angle, lock)
                    report, expected = _settings_payload(group, status, group_changes)
                    _require_same_device(fd, profile)
                    if ioctl(fd, _HIDIOCSFEATURE_64, report, True) != len(report):
                        raise OSError("Incomplete Alpha Ultimate settings request")
                    status = _readback(fd, profile, expected)
                    confirmed = True
            except (OSError, ValueError) as error:
                prefix = "Some changes were confirmed before the operation stopped. " if confirmed else ""
                raise OSError(f"{prefix}{error}. Before-change backup: {backup_label(backup)}. "
                              "Refresh to read the current settings before retrying") from error
            return _snapshot(profile, status)
