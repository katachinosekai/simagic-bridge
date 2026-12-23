"""Mask one selected physical Alpha wheel's device nodes for a game command."""

import os
from pathlib import Path
import re
import stat

from alpha_profile import WheelProfile


BUBBLEWRAP = Path("/usr/bin/bwrap")
DEVICES = Path("/dev")
DEVICE_NODE = re.compile(r"(?:input/(?:event|js)[0-9]+|hidraw[0-9]+|bus/usb/[0-9]{3}/[0-9]{3})")


def _raise_walk_error(error: OSError) -> None:
    raise error


def _wheel_nodes(wheel: Path) -> list[Path]:
    nodes = set()
    for directory, directories, files in os.walk(wheel, onerror=_raise_walk_error):
        sysfs = Path(directory)
        if sysfs != wheel and "idVendor" in files and "idProduct" in files:
            directories.clear()
            continue
        if "uevent" not in files:
            continue
        lines = (sysfs / "uevent").read_text().splitlines()
        fields = dict(line.split("=", 1) for line in lines if "=" in line)
        name = fields.get("DEVNAME", "")
        if not DEVICE_NODE.fullmatch(name):
            continue
        node = DEVICES / name
        try:
            expected = (int(fields["MAJOR"]), int(fields["MINOR"]))
            info = node.stat()
        except (KeyError, OSError, ValueError) as error:
            raise ValueError(f"Cannot verify Alpha device node {node}") from error
        actual = (os.major(info.st_rdev), os.minor(info.st_rdev))
        if not stat.S_ISCHR(info.st_mode) or actual != expected:
            raise ValueError(f"Alpha device node changed during discovery: {node}")
        nodes.add(name)

    for prefix in ("input/event", "hidraw", "bus/usb/"):
        if not any(name.startswith(prefix) for name in nodes):
            raise ValueError(f"Cannot hide the wheel: missing Alpha {prefix} device node")
    return [DEVICES / name for name in sorted(nodes)]


def hidden_game_command(command: list[str], profile: WheelProfile) -> list[str]:
    """Wrap the command so physical wheel aliases resolve to masked device nodes."""
    if not os.access(BUBBLEWRAP, os.X_OK):
        raise ValueError(f"Hiding the wheel requires Bubblewrap at {BUBBLEWRAP}")

    try:
        wheel = profile.usb_path
        if wheel.stat().st_ino != profile.usb_inode:
            raise ValueError("The selected Alpha wheel changed during device discovery")
        nodes = _wheel_nodes(wheel)
        if wheel.stat().st_ino != profile.usb_inode:
            raise ValueError("The selected Alpha wheel changed during device discovery")
        if profile.event_path not in nodes or (
                profile.raw_path is not None and profile.raw_path not in nodes):
            raise ValueError("The selected Alpha device nodes changed during device discovery")
    except OSError as error:
        raise ValueError(f"Cannot discover the selected Alpha device nodes: {error}") from error

    sandbox = [str(BUBBLEWRAP), "--bind", "/", "/", "--dev-bind", "/dev", "/dev"]
    for node in nodes:
        sandbox.extend(("--ro-bind", "/dev/null", str(node)))
    return [*sandbox, "--", *command]
