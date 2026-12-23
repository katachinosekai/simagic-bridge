"""Read and edit the enrolled GTS leather wheel's lighting profile."""

from dataclasses import dataclass, field, replace
from fcntl import ioctl
from hashlib import sha256
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
import stat
from struct import pack, unpack_from
from tempfile import NamedTemporaryFile
from time import sleep

from alpha_profile import WheelProfile
from bridge_state import reserve_wheel_access
from gts_rpm_matrix import RpmPalette, palette_from_pair, render_matrix
from wheelbase_backups import save_gts_report_backup
from wheelbase_settings import (
    _FIRMWARE_OFFSET, _current_profile, _device, _read_status, _require_same_device, _supports_writes,
)


_GET_PROFILE = 0xC0F14807  # HIDIOCGFEATURE(241)
_SET_PART = 0xC03E4806  # HIDIOCSFEATURE(62)
_PROFILE_ID = 0x90
_PART_ID = 0x91
_PROFILE_SIZE = 241
_PART_PAYLOAD = 60
_PART_COUNT = 4
_REPETITIONS = 3
_PART_INTERVAL = 0.023
_COLOR_OFFSET = 54
_COLOR_MASK = 0xF0
_TRIGGER_MASK = 0x0F
_NORMAL_TRIGGER = 0x03
_BRIGHTNESS_OFFSETS = (231, 234)
_STAGE_THRESHOLDS = slice(41, 50)
_REDLINE_THRESHOLD = 50
_V2_PREFIX = "v2 "
_V3_PREFIX = b"v3 "
_V4_PREFIX = b"v4 "
_ENROLLMENT_LIMIT = 4096
_RPM_MATRIX = slice(81, 171)
_EFFECTS = {"Static": 0, "ABS": 1, "Traction Control": 2, "Pit Limiter": 3, "DRS": 4, "Flag": 5}
_COLORS = {
    "Red": 0x10,
    "Orange": 0x20,
    "Yellow": 0x30,
    "Green": 0x40,
    "Blue": 0x50,
    "Cyan": 0x60,
    "Purple": 0x70,
    "White": 0x80,
    "Off": 0x90,
}
COLOR_CHOICES = tuple(_COLORS)
EFFECT_CHOICES = tuple(_EFFECTS)
# Each SimPro assignment change and revert touched only its own GET byte.
_BUTTON_OFFSETS = {"B1": 51, "B2": 52, "B3": 53, "B4": _COLOR_OFFSET, "B5": 55, "B6": 56, "B7": 57}
BUTTON_CHOICES = tuple(_BUTTON_OFFSETS)
RPM_STAGE_COUNT = _STAGE_THRESHOLDS.stop - _STAGE_THRESHOLDS.start
_SIMPRO_PORTS = {4010, 56789}
_LISTEN_STATE = "0A"

# These report ranges stayed fixed across the GTS captures with valid fields
# on the verified Alpha Ultimate v195. The other bytes include editable fields
# and preset data that varied in the captures. Always take that data from the
# current wheel report when constructing a write.
_GTS_LAYOUT_REGIONS = (slice(0, 8), slice(9, 24), slice(25, 27), slice(28, 33),
                       slice(232, 233), slice(235, 241))
_GTS_LAYOUT_FINGERPRINT = "fad3c16758cb275951d2f9e7e2404841f6318b44fe0290f2d25eb86fd6af8006"


@dataclass(frozen=True)
class ButtonLighting:
    color: str
    effect: str


@dataclass(frozen=True)
class LightingSnapshot:
    color: str
    effect: str
    brightness: int | None
    rpm_thresholds: tuple[int, ...]
    rpm_redline: int
    supports_extended_editing: bool
    _profile: WheelProfile = field(repr=False)
    _node_identity: tuple[int, int, int] = field(repr=False)
    _report: bytes = field(repr=False)
    rpm_colors: tuple[int, ...] | None = None
    rpm_redline_colors: tuple[int, ...] | None = None
    rpm_redline_enabled: bool | None = None
    buttons: tuple[ButtonLighting, ...] | None = None
    rpm_enrollment_mismatch: bool = False
    compatible_preset: bool = False


@dataclass(frozen=True)
class _PaletteState:
    thresholds: tuple[int, ...]
    palette: RpmPalette

    def report_settings(self) -> bytes:
        return bytes(self.thresholds + (self.palette.threshold,)) + render_matrix(self.palette, self.thresholds)


@dataclass(frozen=True)
class _PaletteEnrollment:
    digest: str
    states: tuple[_PaletteState, ...]
    all_buttons: bool = False

    def verify_layout(self, report: bytes, *, allow_compatible_preset: bool = False) -> bool:
        if self.digest == _palette_signature(report, all_buttons=self.all_buttons):
            return False
        if allow_compatible_preset and _matches_gts_preset_layout(report):
            return True
        raise ValueError("The GTS lighting profile does not match the local enrollment")

    def find_rpm_state(self, report: bytes) -> _PaletteState | None:
        settings = _rpm_settings(report)
        for state in self.states:
            if state.report_settings() == settings:
                return state
        return None

    def match(self, report: bytes, *, allow_compatible_preset: bool = False) -> _PaletteState:
        self.verify_layout(report, allow_compatible_preset=allow_compatible_preset)
        state = self.find_rpm_state(report)
        if state is None:
            raise ValueError("The GTS lighting profile does not match the local enrollment")
        return state


def enrollment_path() -> Path:
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config_home.is_absolute():
        config_home = Path.home() / ".config"
    return config_home / "assetto-corsa-ffb" / "gts-lighting.sha256"


def profile_signature(report: bytes) -> str:
    """Fingerprint a legacy enrollment, ignoring only the observed color nibble."""
    _validate_report_header(report)
    if report[_COLOR_OFFSET] & _TRIGGER_MASK != _NORMAL_TRIGGER:
        raise ValueError("Unsupported GTS lighting trigger configuration")
    normalized = bytearray(report)
    normalized[_COLOR_OFFSET] &= _TRIGGER_MASK
    return sha256(normalized).hexdigest()


def _validate_report_header(report: bytes) -> None:
    if len(report) != _PROFILE_SIZE or report[0] != _PROFILE_ID:
        raise ValueError("Unexpected GTS lighting profile report")


def _matches_gts_preset_layout(report: bytes) -> bool:
    _validate_report_header(report)
    fingerprint = sha256(b"".join(report[region] for region in _GTS_LAYOUT_REGIONS)).hexdigest()
    return fingerprint == _GTS_LAYOUT_FINGERPRINT


def _mask_buttons(report: bytearray, all_buttons: bool) -> None:
    for offset in _BUTTON_OFFSETS.values() if all_buttons else (_COLOR_OFFSET,):
        report[offset] = 0


def _extended_signature(report: bytes, *, all_buttons: bool = False) -> str:
    _validate_report_header(report)
    normalized = bytearray(report)
    _mask_buttons(normalized, all_buttons)
    # Keep the stage order and ties in the fingerprint. SimPro has been
    # observed to rearrange matrix slots when a stage crosses another stage.
    ranks = _threshold_ranks(report[_STAGE_THRESHOLDS.start:_REDLINE_THRESHOLD + 1])
    normalized[_STAGE_THRESHOLDS] = bytes(ranks[:-1])
    for offset in _BRIGHTNESS_OFFSETS:
        normalized[offset] = 0
    prefix = _V4_PREFIX.decode("ascii") if all_buttons else _V2_PREFIX
    return prefix + sha256(normalized).hexdigest()


def _rpm_settings(report: bytes) -> bytes:
    return report[_STAGE_THRESHOLDS.start:_REDLINE_THRESHOLD + 1] + report[_RPM_MATRIX]


def _palette_signature(report: bytes, *, all_buttons: bool = False) -> str:
    _validate_report_header(report)
    normalized = bytearray(report)
    _mask_buttons(normalized, all_buttons)
    normalized[_STAGE_THRESHOLDS] = bytes(_threshold_ranks(report[_STAGE_THRESHOLDS]))
    normalized[_REDLINE_THRESHOLD] = 0
    normalized[_RPM_MATRIX] = bytes(_RPM_MATRIX.stop - _RPM_MATRIX.start)
    for offset in _BRIGHTNESS_OFFSETS:
        normalized[offset] = 0
    return sha256(normalized).hexdigest()


def _read_palette_enrollment(data: bytes) -> _PaletteEnrollment:
    try:
        if not data.endswith(b"\n"):
            raise ValueError
        document = json.loads(data[len(_V3_PREFIX):].decode("ascii"))
        if type(document) is not dict or document.keys() != {"digest", "states"}:
            raise ValueError
        digest, entries = document["digest"], document["states"]
        if (type(digest) is not str or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                or type(entries) is not list or not 1 <= len(entries) <= 2):
            raise ValueError
        states = []
        matrices = set()
        for entry in entries:
            if type(entry) is not dict or entry.keys() != {
                "thresholds", "widths", "normal", "redline", "enabled", "threshold",
            }:
                raise ValueError
            thresholds, widths, normal, redline = (
                entry[key] for key in ("thresholds", "widths", "normal", "redline")
            )
            if any(type(values) is not list or any(type(value) is not int for value in values)
                   for values in (thresholds, widths, normal, redline)):
                raise ValueError
            if type(entry["enabled"]) is not bool or type(entry["threshold"]) is not int:
                raise ValueError
            palette = RpmPalette(tuple(widths), tuple(normal), tuple(redline), entry["enabled"], entry["threshold"])
            state = _PaletteState(tuple(thresholds), palette)
            matrix = state.report_settings()
            if matrix in matrices:
                raise ValueError
            matrices.add(matrix)
            states.append(state)
        return _PaletteEnrollment(digest, tuple(states), all_buttons=data.startswith(_V4_PREFIX))
    except (TypeError, ValueError, RecursionError, OverflowError) as error:
        raise ValueError("The GTS lighting enrollment has an invalid RPM palette journal") from error


def _enrolled_signature() -> str | _PaletteEnrollment:
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(enrollment_path(), flags)
    except FileNotFoundError as error:
        raise ValueError("GTS lighting requires a local profile enrollment") from error
    with os.fdopen(fd, "rb") as enrollment:
        info = os.fstat(enrollment.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("The GTS lighting enrollment must be a private regular file")
        data = enrollment.read(_ENROLLMENT_LIMIT + 1)
    if len(data) <= _ENROLLMENT_LIMIT and data.startswith((_V3_PREFIX, _V4_PREFIX + b"{")):
        return _read_palette_enrollment(data)
    if re.fullmatch(rb"(v[24] )?[0-9A-Fa-f]{64}\n", data) is None:
        raise ValueError("The GTS lighting enrollment has an invalid fingerprint")
    return data[:-1].decode("ascii").lower()


def _save_enrollment(enrollment: str | _PaletteEnrollment) -> None:
    if isinstance(enrollment, _PaletteEnrollment):
        states = [
            {
                "thresholds": state.thresholds,
                "widths": state.palette.widths,
                "normal": state.palette.normal,
                "redline": state.palette.redline,
                "enabled": state.palette.enabled,
                "threshold": state.palette.threshold,
            }
            for state in enrollment.states
        ]
        prefix = _V4_PREFIX if enrollment.all_buttons else _V3_PREFIX
        data = prefix + json.dumps(
            {"digest": enrollment.digest, "states": states}, separators=(",", ":"),
        ).encode("ascii") + b"\n"
    else:
        data = enrollment.encode("ascii") + b"\n"
    path = enrollment_path()
    temporary_path = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, path)
        temporary_path = None
        # Persist the migration before an expanded edit can change the wheel.
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _upgraded_enrollment(signature: str, report: bytes) -> str:
    """Authorize precisely the additional fields derived from an enrolled report."""
    if signature != profile_signature(report):
        raise ValueError("The GTS lighting profile does not match the local enrollment")
    return _extended_signature(report)


def _check_simpro_closed() -> None:
    # Wine can listen on loopback directly or on a wildcard that includes it.
    # Linux exposes each 32-bit address word in native byte order in /proc.
    for table in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        try:
            with table.open(encoding="ascii") as connections:
                if next(connections, None) is None:
                    raise OSError("Could not verify that SimPro is closed")
                for row in connections:
                    _, local, _, state, *_ = row.split()
                    if state != _LISTEN_STATE:
                        continue
                    address, port = local.split(":")
                    if int(port, 16) not in _SIMPRO_PORTS:
                        continue
                    host = ip_address(b"".join(pack("=I", int(address[i:i + 8], 16))
                                               for i in range(0, len(address), 8)))
                    host = getattr(host, "ipv4_mapped", None) or host
                    if host.is_loopback or host.is_unspecified:
                        raise ValueError("Close SimPro completely before changing GTS lighting")
        except FileNotFoundError:
            if table.name != "tcp6":
                raise


def _verify_firmware(fd: int, profile: WheelProfile) -> None:
    status = _read_status(fd)
    firmware = unpack_from("<H", status, _FIRMWARE_OFFSET)[0]
    if not _supports_writes(profile, firmware):
        raise ValueError("GTS lighting requires the verified Alpha Ultimate firmware v195")


def _node_identity(fd: int) -> tuple[int, int, int]:
    node = os.fstat(fd)
    return node.st_dev, node.st_ino, node.st_rdev


def _get_profile(fd: int) -> bytes:
    report = bytearray(_PROFILE_SIZE)
    report[0] = _PROFILE_ID
    if ioctl(fd, _GET_PROFILE, report, True) != len(report) or report[0] != _PROFILE_ID:
        raise OSError("Incomplete or unexpected GTS lighting profile report")
    return bytes(report)


def _get_stable_profile(fd: int, profile: WheelProfile) -> bytes:
    report = _get_profile(fd)
    if _get_profile(fd) != report:
        raise OSError("The GTS lighting profile is changing. Read GTS lighting again")
    _require_same_device(fd, profile)
    return report


def _threshold_ranks(thresholds: tuple[int, ...] | bytes) -> tuple[int, ...]:
    ordered = sorted(set(thresholds))
    return tuple(ordered.index(threshold) for threshold in thresholds)


def validate_rpm_thresholds(
    snapshot: LightingSnapshot, thresholds: tuple[int, ...], *, redline: int | None = None,
) -> None:
    if (not isinstance(thresholds, tuple) or len(thresholds) != RPM_STAGE_COUNT
            or any(type(threshold) is not int or not 0 <= threshold <= 100 for threshold in thresholds)):
        raise ValueError("Enter nine GTS RPM stage thresholds from 0% to 100%")
    if snapshot.rpm_colors is not None:
        if _threshold_ranks(snapshot.rpm_thresholds) != _threshold_ranks(thresholds):
            raise ValueError("Keep the existing order and ties among the nine RPM stages")
        if (snapshot.rpm_redline if redline is None else redline) < max(thresholds):
            raise ValueError("Set the GTS RPM redline at or above the highest stage threshold")
        return
    old = snapshot.rpm_thresholds + (snapshot.rpm_redline,)
    new = thresholds + (snapshot.rpm_redline,)
    if _threshold_ranks(old) != _threshold_ranks(new):
        raise ValueError("Keep the existing RPM threshold order and ties, including the redline")


def _decode_button(button: str, value: int) -> ButtonLighting:
    color = next((name for name, code in _COLORS.items() if code == value & _COLOR_MASK), None)
    if color is None:
        raise ValueError(f"Unsupported GTS {button} effect color in the wheel profile")
    effect = next((name for name, code in _EFFECTS.items() if code == value & _TRIGGER_MASK), None)
    if effect is None:
        raise ValueError(f"Unsupported GTS {button} lighting effect assignment in the wheel profile")
    return ButtonLighting(color, effect)


def _uses_all_buttons(signature: str | _PaletteEnrollment) -> bool:
    if isinstance(signature, _PaletteEnrollment):
        return signature.all_buttons
    return signature.startswith(_V4_PREFIX.decode("ascii"))


def _snapshot(
    fd: int, profile: WheelProfile, report: bytes, signature: str | _PaletteEnrollment,
    *, allow_changed_rpm: bool = False, allow_compatible_preset: bool = False,
) -> LightingSnapshot:
    palette = None
    rpm_enrollment_mismatch = False
    compatible_preset = False
    if isinstance(signature, _PaletteEnrollment):
        compatible_preset = signature.verify_layout(report, allow_compatible_preset=allow_compatible_preset)
        state = signature.find_rpm_state(report)
        # Two states may mean an interrupted write. Require a complete saved
        # state before allowing any further edits in that case.
        if state is None and (not allow_changed_rpm or len(signature.states) != 1):
            raise ValueError("The GTS lighting profile does not match the local enrollment")
        rpm_enrollment_mismatch = state is None
        if state is not None:
            palette = state.palette
        extended = True
    else:
        all_buttons = _uses_all_buttons(signature)
        extended = all_buttons or signature.startswith(_V2_PREFIX)
        fingerprint = _extended_signature(report, all_buttons=all_buttons) if extended else profile_signature(report)
        if fingerprint != signature:
            raise ValueError("The GTS lighting profile does not match the local enrollment")
    b4 = _decode_button("B4", report[_COLOR_OFFSET])
    buttons = None
    try:
        buttons = tuple(_decode_button(name, report[offset]) for name, offset in _BUTTON_OFFSETS.items())
    except ValueError:
        if compatible_preset or _uses_all_buttons(signature):
            raise
    brightness, duplicate = (report[offset] for offset in _BRIGHTNESS_OFFSETS)
    if brightness != duplicate or brightness > 100:
        brightness = None
    thresholds = tuple(report[_STAGE_THRESHOLDS])
    redline = report[_REDLINE_THRESHOLD]
    supports_extended = brightness is not None and max(thresholds + (redline,)) <= 100
    if extended and not supports_extended:
        raise ValueError("Unsupported GTS brightness or RPM stage values in the wheel profile")
    return LightingSnapshot(
        b4.color, b4.effect, brightness, thresholds, redline, supports_extended, profile, _node_identity(fd), report,
        rpm_colors=palette.normal if palette else None,
        rpm_redline_colors=palette.redline if palette else None,
        rpm_redline_enabled=palette.enabled if palette else None,
        buttons=buttons,
        rpm_enrollment_mismatch=rpm_enrollment_mismatch,
        compatible_preset=compatible_preset,
    )


def read_lighting() -> LightingSnapshot:
    with reserve_wheel_access():
        signature = _enrolled_signature()
        profile = _current_profile()
        with _device(profile) as fd:
            _verify_firmware(fd, profile)
            report = _get_stable_profile(fd, profile)
            return _snapshot(fd, profile, report, signature,
                             allow_changed_rpm=True, allow_compatible_preset=True)


def enroll_rpm_palette(active: bytes, inactive: bytes) -> LightingSnapshot:
    """Enroll the normal and redline palettes from a paired SimPro capture."""
    for report in (active, inactive):
        if type(report) is not bytes:
            raise ValueError("Provide both complete binary GTS profile reports")
        _validate_report_header(report)
    state = _PaletteState(tuple(active[_STAGE_THRESHOLDS]), palette_from_pair(active, inactive))
    if state.report_settings() != _rpm_settings(active):
        raise ValueError("The paired GTS profile reports do not reproduce the active RPM settings")

    with reserve_wheel_access():
        signature = _enrolled_signature()
        if isinstance(signature, _PaletteEnrollment):
            raise ValueError("The GTS RPM palette is already enrolled")
        profile = _current_profile()
        with _device(profile) as fd:
            _verify_firmware(fd, profile)
            _check_simpro_closed()
            report = _get_stable_profile(fd, profile)
            _snapshot(fd, profile, report, signature)
            if _rpm_settings(report) != _rpm_settings(active):
                raise ValueError("The active capture does not match the current wheel RPM settings")
            all_buttons = _uses_all_buttons(signature)
            enrollment = _PaletteEnrollment(
                _palette_signature(report, all_buttons=all_buttons), (state,), all_buttons=all_buttons,
            )
            snapshot = _snapshot(fd, profile, report, enrollment)
            _save_enrollment(enrollment)
            return snapshot


def _send_profile(fd: int, profile: WheelProfile, report: bytes) -> None:
    # A SET part replaces the GET report ID with a two-byte part header.
    parts = []
    for index in range(_PART_COUNT):
        start = 1 + index * _PART_PAYLOAD
        parts.append(bytes((_PART_ID, index)) + report[start:start + _PART_PAYLOAD])

    for number, part in enumerate(parts * _REPETITIONS):
        if number:
            sleep(_PART_INTERVAL)
        if number % _PART_COUNT == 0:
            _require_same_device(fd, profile)
            _check_simpro_closed()
        data = bytearray(part)
        if ioctl(fd, _SET_PART, data, True) != len(data):
            raise OSError("Incomplete GTS lighting write")


def _readback(fd: int, profile: WheelProfile, expected: bytes) -> None:
    for _ in range(5):
        sleep(0.05)
        if _get_profile(fd) == expected and _get_profile(fd) == expected:
            _require_same_device(fd, profile)
            return
    raise OSError("The wheel did not confirm the requested settings and preservation of the full lighting profile")


def apply_color(snapshot: LightingSnapshot, color: str) -> LightingSnapshot:
    if color is None:
        raise ValueError("Select a supported GTS B4 effect color")
    return apply_lighting(snapshot, color=color)


def apply_lighting(
    snapshot: LightingSnapshot, *, color: str | None = None, effect: str | None = None,
    brightness: int | None = None, rpm_thresholds: tuple[int, ...] | None = None,
    rpm_colors: tuple[int, ...] | None = None, rpm_redline_colors: tuple[int, ...] | None = None,
    rpm_redline_enabled: bool | None = None, rpm_redline_threshold: int | None = None,
    buttons: dict[str, ButtonLighting] | None = None,
) -> LightingSnapshot:
    if color is not None and (not isinstance(color, str) or color not in _COLORS):
        raise ValueError("Select a supported GTS B4 effect color")
    if effect is not None and (not isinstance(effect, str) or effect not in _EFFECTS):
        raise ValueError("Select a supported GTS B4 lighting effect assignment")
    button_changes = {}
    if buttons is not None:
        if not isinstance(buttons, dict) or (buttons and snapshot.buttons is None):
            raise ValueError("Read a profile with supported GTS button lighting settings")
        if "B4" in buttons and (color is not None or effect is not None):
            raise ValueError("Provide one setting per GTS button")
        previous_buttons = dict(zip(BUTTON_CHOICES, snapshot.buttons or ()))
        for button, setting in buttons.items():
            if (button not in previous_buttons or not isinstance(setting, ButtonLighting)
                    or not isinstance(setting.color, str) or setting.color not in _COLORS
                    or not isinstance(setting.effect, str) or setting.effect not in _EFFECTS):
                raise ValueError("Select a supported color and lighting effect for each GTS button")
            if button == "B4":
                color, effect = setting.color, setting.effect
            elif setting != previous_buttons[button]:
                button_changes[button] = setting
    if brightness is not None and (type(brightness) is not int or not 0 <= brightness <= 100):
        raise ValueError("Enter a GTS lighting brightness from 0% to 100%")
    for colors in (rpm_colors, rpm_redline_colors):
        if colors is not None and (
            not isinstance(colors, tuple) or len(colors) != RPM_STAGE_COUNT
            or any(type(value) is not int or not 1 <= value <= len(COLOR_CHOICES) for value in colors)
        ):
            raise ValueError("Select nine supported GTS RPM colors")
    if rpm_redline_enabled is not None and type(rpm_redline_enabled) is not bool:
        raise ValueError("Set whether the GTS RPM redline is enabled")
    if rpm_redline_threshold is not None and (
        type(rpm_redline_threshold) is not int or not 0 <= rpm_redline_threshold <= 100
    ):
        raise ValueError("Enter a GTS RPM redline threshold from 0% to 100%")
    palette_fields = (
        ("normal", rpm_colors, snapshot.rpm_colors),
        ("redline", rpm_redline_colors, snapshot.rpm_redline_colors),
        ("enabled", rpm_redline_enabled, snapshot.rpm_redline_enabled),
        ("threshold", rpm_redline_threshold, snapshot.rpm_redline),
    )
    if snapshot.rpm_colors is None and any(value is not None for _, value, _ in palette_fields):
        raise ValueError("Enroll both GTS RPM palettes before editing RPM colors or redline")
    if snapshot.rpm_enrollment_mismatch and rpm_thresholds is not None:
        raise ValueError("Read an enrolled GTS RPM palette before editing RPM thresholds")
    thresholds = snapshot.rpm_thresholds if rpm_thresholds is None else rpm_thresholds
    if rpm_thresholds is not None or rpm_redline_threshold is not None:
        validate_rpm_thresholds(snapshot, thresholds, redline=rpm_redline_threshold)

    palette_changes = {
        key: value for key, value, previous in palette_fields if value is not None and value != previous
    }
    stages_edit = thresholds != snapshot.rpm_thresholds
    expanded_edit = (bool(palette_changes or button_changes) or stages_edit
                     or (effect is not None and effect != snapshot.effect)
                     or (brightness is not None and brightness != snapshot.brightness))
    if expanded_edit and not snapshot.supports_extended_editing:
        raise ValueError("The enrolled GTS lighting profile has unsupported brightness or RPM stage values")
    color_edit = color is not None and color != snapshot.color
    will_write = expanded_edit or color_edit

    with reserve_wheel_access():
        profile = _current_profile()
        stale = "The selected wheel or GTS lighting profile changed. Read GTS lighting again"
        if profile != snapshot._profile:
            raise ValueError(stale)
        with _device(profile, write=will_write) as fd:
            if _node_identity(fd) != snapshot._node_identity:
                raise ValueError(stale)
            _verify_firmware(fd, profile)
            report = _get_stable_profile(fd, profile)
            if report != snapshot._report:
                raise ValueError(stale)
            signature = _enrolled_signature()
            current = _snapshot(fd, profile, report, signature,
                                allow_changed_rpm=True, allow_compatible_preset=True)
            if current != snapshot:
                raise ValueError(stale)
            if not will_write:
                return current

            updated = bytearray(report)
            for button, setting in button_changes.items():
                updated[_BUTTON_OFFSETS[button]] = _COLORS[setting.color] | _EFFECTS[setting.effect]
            if color is not None:
                updated[_COLOR_OFFSET] = (updated[_COLOR_OFFSET] & _TRIGGER_MASK) | _COLORS[color]
            if effect is not None:
                updated[_COLOR_OFFSET] = (updated[_COLOR_OFFSET] & _COLOR_MASK) | _EFFECTS[effect]
            if brightness is not None:
                for offset in _BRIGHTNESS_OFFSETS:
                    updated[offset] = brightness
            updated[_STAGE_THRESHOLDS] = bytes(thresholds)
            backup = None
            try:
                pending = None
                migrate_buttons = bool(button_changes) and not current.compatible_preset and not _uses_all_buttons(signature)
                if isinstance(signature, _PaletteEnrollment):
                    if migrate_buttons:
                        pending = replace(
                            signature, digest=_palette_signature(report, all_buttons=True), all_buttons=True,
                        )
                    if palette_changes or stages_edit:
                        previous = signature.match(report, allow_compatible_preset=current.compatible_preset)
                        candidate = _PaletteState(thresholds, replace(previous.palette, **palette_changes))
                        settings = candidate.report_settings()
                        stage_end = RPM_STAGE_COUNT + 1
                        updated[_STAGE_THRESHOLDS.start:_REDLINE_THRESHOLD + 1] = settings[:stage_end]
                        updated[_RPM_MATRIX] = settings[stage_end:]
                        # An inactive or fully masked color can change without changing a USB byte.
                        # A single entry then gives that same matrix the newly selected color.
                        states = (candidate,) if settings == _rpm_settings(report) else (previous, candidate)
                        pending = replace(pending or signature, states=states)
                elif migrate_buttons:
                    pending = _extended_signature(report, all_buttons=True)
                elif expanded_edit and not (_uses_all_buttons(signature) or signature.startswith(_V2_PREFIX)):
                    pending = _upgraded_enrollment(signature, report)
                expected = bytes(updated)
                result = _snapshot(fd, profile, expected, pending or signature,
                                   allow_changed_rpm=True, allow_compatible_preset=current.compatible_preset)
                if pending is not None or expected != report:
                    _check_simpro_closed()
                if expected != report:
                    directory = enrollment_path().with_name("gts-lighting-backups")
                    try:
                        backup = save_gts_report_backup(directory, report)
                    except OSError as error:
                        raise OSError(f"Could not save a GTS lighting backup in {directory}. "
                                      f"The apply was canceled. {error}") from error
                    if _get_stable_profile(fd, profile) != report:
                        raise ValueError("The GTS lighting profile changed while saving the backup")
                if pending is not None:
                    if signature != _enrolled_signature():
                        raise ValueError("The GTS lighting profile does not match the local enrollment")
                    _save_enrollment(pending)
                if expected != report:
                    _send_profile(fd, profile, expected)
                    _readback(fd, profile, expected)
                return result
            except (OSError, ValueError) as error:
                backup_message = f" Before-change GTS lighting backup: {backup}." if backup is not None else ""
                raise OSError(f"{error}.{backup_message} Read GTS lighting again before retrying") from error
