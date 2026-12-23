"""Read-only discovery and compatibility assessment for original SIMAGIC Alpha bases."""

from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
import stat

USB_ID = "0483:0522"
HID_USB_ALPHA = (0x03, 0x0483, 0x0522)
DESCRIPTOR_SHA256 = "df322f37912fd5a0bf2da4d98ece10f932214a5160def841161d23fa8a0cc157"
USB_DEVICES = Path("/sys/bus/usb/devices")
INPUT_CLASS = Path("/sys/class/input")
DEVICES = Path("/dev")
MODELS = {name.lower(): name for name in ("Alpha", "Alpha Mini", "Alpha Ultimate")}
EVENT_NAME = re.compile(r"event[0-9]+")
RAW_NAME = re.compile(r"hidraw[0-9]+")
USB_REVISION = re.compile(r"[0-9a-f]{4}")
HID_INTERFACE = re.compile(r"0003:0483:0522\.[0-9a-fA-F]+")


@dataclass(frozen=True)
class WheelProfile:
    model: str
    event_path: Path
    raw_path: Path | None
    usb_path: Path
    usb_inode: int
    descriptor_sha256: str | None
    usb_revision: str | None
    output_matches: bool

    @property
    def verified(self) -> bool:
        return self.model == "Alpha Ultimate" and self.descriptor_sha256 == DESCRIPTOR_SHA256

    @property
    def trial_allowed(self) -> bool:
        return self.model in MODELS.values() and self.raw_path is not None and self.output_matches

    def diagnostics(self) -> dict:
        if self.verified and self.trial_allowed:
            eligibility = "verified"
        elif self.trial_allowed:
            eligibility = "compatible"
        else:
            eligibility = "unsupported"
        return {
            "model": self.model,
            "product": f"SIMAGIC {self.model}",
            "usb_id": USB_ID,
            "usb_revision": self.usb_revision,
            "descriptor_sha256": self.descriptor_sha256,
            "verified": self.verified,
            "output_matches": self.output_matches,
            "trial_allowed": self.trial_allowed,
            "eligibility": eligibility,
        }


def canonical_model(name: str) -> str | None:
    """Normalize only the supported USB and evdev product names."""
    name = name.strip().lower()
    # Linux may prepend the USB manufacturer to an already branded product name.
    return MODELS.get(name.removeprefix("simagic ").removeprefix("simagic "))


# Report 1 carries the historical wheel commands. Require every Output main
# item in the tested descriptor to match, including the separate ID 2 layout.
# HID globals are stored by tag: usage page, logical and physical ranges,
# unit exponent and unit, report size, report ID, and report count.
_USAGE = 0
_DECLARED_OUTPUT = (
    (
        ((1, ((_USAGE, 0x00010004),)),),
        ((0, 0xff00), (1, 0), (2, 1), (3, 0), (4, 270), (5, 0), (6, 0),
         (7, 8), (8, 1), (9, 20)),
        ((_USAGE, 0xff000002),),
        2,
    ),
    (
        ((1, ((_USAGE, 0x00010004),)),),
        ((0, 0xff00), (1, 0), (2, 1), (3, 0), (4, 270), (5, 0), (6, 0),
         (7, 8), (8, 2), (9, 63)),
        ((_USAGE, 0xff000003),),
        2,
    ),
)


def _short_items(descriptor: bytes):
    offset = 0
    while offset < len(descriptor):
        header = descriptor[offset]
        size = (0, 1, 2, 4)[header & 3]
        end = offset + 1 + size
        if header == 0xfe or end > len(descriptor):
            raise ValueError("Long or truncated HID item")
        yield (header >> 2) & 3, header >> 4, descriptor[offset + 1:end]
        offset = end


def _check_local_ranges(local_items: list[tuple[int, int]]) -> None:
    bounds = dict(local_items)
    for lower in (1, 4, 8):
        upper = lower + 1
        if (lower in bounds) != (upper in bounds):
            raise ValueError("Incomplete HID local range")
        if lower in bounds and (bounds[lower] > bounds[upper]
                                or sum(tag in (lower, upper) for tag, _ in local_items) != 2):
            raise ValueError("Invalid HID local range")
    if 1 in bounds and bounds[1] >> 16 != bounds[2] >> 16:
        raise ValueError("HID usage range crosses pages")


def _output_layout(descriptor: bytes) -> tuple:
    if not 0 < len(descriptor) <= 4096:
        raise ValueError("Invalid HID descriptor size")
    global_items: dict[int, int] = {}
    global_stack: list[dict[int, int]] = []
    collections: list[tuple] = []
    local_items: list[tuple[int, int]] = []
    reports: dict[tuple[int, int], int] = {}
    output = []
    for kind, tag, data in _short_items(descriptor):
        value = int.from_bytes(data, "little")
        if kind == 1:
            if tag == 10 and not data:
                global_stack.append(global_items.copy())
            elif tag == 11 and not data and global_stack:
                global_items = global_stack.pop()
            elif tag <= 9 and data:
                if tag in (1, 3) or (tag in (2, 4) and global_items.get(tag - 1, 0) < 0):
                    value = int.from_bytes(data, "little", signed=True)
                if ((tag == 0 and value > 0xffff) or (tag == 8 and not 1 <= value <= 255)
                        or (tag == 7 and not 1 <= value <= 32)):
                    raise ValueError("Invalid HID global item")
                global_items[tag] = value
            else:
                raise ValueError("Unsupported HID global item")
            continue
        if kind == 2:
            if tag not in (0, 1, 2, 3, 4, 5, 7, 8, 9) or not data:
                raise ValueError("Unsupported HID local item")
            if tag <= 2 and len(data) != 4:
                value |= global_items.get(0, 0) << 16
            local_items.append((tag, value))
            continue
        if kind != 0:
            raise ValueError("Reserved HID item")

        _check_local_ranges(local_items)
        if tag == 10 and len(data) == 1 and (value <= 6 or value >= 0x80):
            if not collections and (value != 1 or not any(local == _USAGE for local, _ in local_items)):
                raise ValueError("HID descriptor needs a named Application collection")
            collections.append((value, tuple(local_items)))
        elif tag == 12 and not data and collections and not local_items:
            collections.pop()
        elif tag in (8, 9, 11) and data and collections and value <= 0x1ff:
            size, count = global_items.get(7, 0), global_items.get(9, 0)
            if (not size or not count or global_items.get(1, 0) > global_items.get(2, 0)
                    or global_items.get(3, 0) > global_items.get(4, 0)
                    or (tag == 8 and value & 0x80)):
                raise ValueError("Invalid HID report globals")
            report_id = global_items.get(8, 0)
            key = (tag, report_id)
            reports[key] = reports.get(key, 0) + size * count
            if reports[key] > 16384 * 8:
                raise ValueError("HID report exceeds kernel buffer limits")
            if tag == 9:
                output.append((tuple(collections), tuple(sorted(global_items.items())),
                               tuple(local_items), value))
        else:
            raise ValueError("Invalid HID main item")
        local_items.clear()

    if collections or global_stack or local_items or not reports:
        raise ValueError("Incomplete HID descriptor")
    if any((tag, 0) in reports for tag, report_id in reports if report_id):
        raise ValueError("Mixed numbered and unnumbered HID reports")
    return tuple(output)


def output_layout_matches(descriptor: bytes) -> bool:
    try:
        return _output_layout(descriptor) == _DECLARED_OUTPUT
    except ValueError:
        return False


def _read_attribute(path: Path) -> str:
    return path.read_text(encoding="ascii").strip()


def _usb_candidates() -> dict[Path, tuple[str, int]]:
    matches = {}
    for entry in USB_DEVICES.iterdir():
        try:
            if (_read_attribute(entry / "idVendor"), _read_attribute(entry / "idProduct")) != ("0483", "0522"):
                continue
            model = canonical_model(_read_attribute(entry / "product"))
            if model is not None:
                path = entry.resolve(strict=True)
                matches[path] = (model, path.stat().st_ino)
        except (FileNotFoundError, UnicodeError):
            # USB interface directories have no idVendor/idProduct attributes.
            continue
    return matches


def _node_matches(info: os.stat_result, sys_node: Path) -> bool:
    device_number = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
    return stat.S_ISCHR(info.st_mode) and device_number == _read_attribute(sys_node / "dev")


def _check_event_node(event_path: Path, sys_event: Path, model: str) -> None:
    from evdev import _input, ecodes as e

    fd = os.open(event_path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        if not _node_matches(os.fstat(fd), sys_event):
            raise ValueError("The steering event number changed during discovery")
        bus, vendor, product, _, name, _, _ = _input.ioctl_devinfo(fd)
        if (bus, vendor, product) != HID_USB_ALPHA or canonical_model(name) != model:
            raise ValueError("The steering event identity differs from its USB device")
        keys = _input.ioctl_capabilities(fd).get(e.EV_KEY, ())
        if not any(e.BTN_JOYSTICK <= key < e.BTN_DIGI or e.BTN_WHEEL <= key < e.KEY_OK
                   or e.BTN_TRIGGER_HAPPY1 <= key <= e.BTN_TRIGGER_HAPPY40 for key in keys):
            raise ValueError("The SIMAGIC steering event has no joystick buttons")
        _, minimum, maximum, _, _, _ = _input.ioctl_EVIOCGABS(fd, e.ABS_X)
        if minimum >= maximum:
            raise ValueError("The SIMAGIC steering event has an invalid steering range")
    finally:
        os.close(fd)


def _primary_event(usb_path: Path, model: str) -> Path:
    candidates = []
    for entry in INPUT_CLASS.glob("event*"):
        if not EVENT_NAME.fullmatch(entry.name):
            continue
        try:
            event = entry.resolve(strict=True)
            if usb_path not in event.parents:
                continue
            if canonical_model(_read_attribute(event.parent / "name")) != model:
                continue
            # ABS_X starts at the lowest bit of the last machine word.
            axes = _read_attribute(event.parent / "capabilities/abs").split()
            if axes and int(axes[-1], 16) & 1:
                candidates.append(event)
        except (FileNotFoundError, UnicodeError):
            continue
        except ValueError:
            raise ValueError("Cannot parse the SIMAGIC steering event capabilities") from None
    if len(candidates) != 1:
        raise ValueError("Expected one primary SIMAGIC steering event on the selected USB wheel")
    return candidates[0]


def _raw_path(hid: Path) -> Path | None:
    nodes = [node for node in (hid / "hidraw").glob("hidraw*") if RAW_NAME.fullmatch(node.name)]
    if len(nodes) == 1:
        path = DEVICES / nodes[0].name
        try:
            if _node_matches(path.lstat(), nodes[0]):
                return path
        except FileNotFoundError:
            pass
    return None


def _read_profile(event_path: Path | None) -> WheelProfile:
    wheels = _usb_candidates()
    if event_path is None and len(wheels) != 1:
        raise ValueError("Expected one connected SIMAGIC Alpha, Alpha Mini or Alpha Ultimate. Use --device to choose a wheel.")
    if event_path is not None:
        event_path = event_path.resolve(strict=True)
        if event_path.parent != DEVICES / "input" or not EVENT_NAME.fullmatch(event_path.name):
            raise ValueError("The requested path does not resolve to a Linux input event node")
        selected = (INPUT_CLASS / event_path.name).resolve(strict=True)
        wheels = {path: identity for path, identity in wheels.items() if path in selected.parents}
        if len(wheels) != 1:
            raise ValueError("The requested event does not belong to a supported SIMAGIC Alpha USB wheel")

    usb_path, (model, usb_inode) = next(iter(wheels.items()))
    event = _primary_event(usb_path, model)
    primary_path = DEVICES / "input" / event.name
    if event_path is not None and event_path != primary_path:
        raise ValueError("The requested event is not the primary SIMAGIC steering event")
    _check_event_node(primary_path, event, model)

    hid = next((parent for parent in event.parents if HID_INTERFACE.fullmatch(parent.name)), None)
    descriptor = b""
    raw_path = None
    if hid is not None and usb_path in hid.parents:
        try:
            descriptor = (hid / "report_descriptor").read_bytes()
        except OSError:
            # Read-only diagnostics can still describe a wheel without a descriptor.
            pass
        raw_path = _raw_path(hid)
    try:
        revision = _read_attribute(usb_path / "bcdDevice").lower()
    except (OSError, UnicodeError):
        revision = ""
    if (usb_path.stat().st_ino != usb_inode
            or (INPUT_CLASS / event.name).resolve(strict=True) != event):
        raise ValueError("The SIMAGIC USB wheel changed during discovery")
    return WheelProfile(
        model=model,
        event_path=primary_path,
        raw_path=raw_path,
        usb_path=usb_path,
        usb_inode=usb_inode,
        descriptor_sha256=sha256(descriptor).hexdigest() if descriptor else None,
        usb_revision=revision if USB_REVISION.fullmatch(revision) else None,
        output_matches=output_layout_matches(descriptor),
    )


def select_wheel(event_path: Path | None = None) -> WheelProfile:
    """Find the primary steering input and inspect its USB HID descriptor read-only."""
    try:
        return _read_profile(event_path)
    except (OSError, UnicodeError, RuntimeError):
        raise ValueError("Cannot read the SIMAGIC Alpha USB wheel. Check its connection and input access.") from None
