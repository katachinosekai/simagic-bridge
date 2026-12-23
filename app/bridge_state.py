"""Share a ready virtual wheel between a manually started bridge and Steam."""

from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from fcntl import LOCK_EX, LOCK_NB, flock
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import stat

from alpha_profile import WheelProfile, canonical_model


VIRTUAL_NAME = "Assetto Corsa FFB Probe Wheel"
INPUT_DEVICES = Path("/dev/input")
INPUT_CLASS = Path("/sys/class/input")
VIRTUAL_INPUT = Path("/sys/devices/virtual/input")
_BRIDGE_LOCK = "bridge.lock"
_READY_STATUS = "ready.json"
_READY_LIMIT = 16 * 1024
_SAFE_OPEN = os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY


class RuntimeLockBusy(BlockingIOError):
    """Another operation holds the runtime lock."""


class ForceMode(str, Enum):
    NATIVE = "native"
    DKMS_TRIAL = "dkms-trial"
    BALANCED = "balanced"
    ALPHA_TRIAL = "alpha-trial"
    ALPHA_LOCAL = "alpha-local"
    STEERING_ONLY = "steering-only"


@dataclass(frozen=True)
class BridgeSession:
    device: Path
    owner: str
    pid: int
    started: str
    virtual_device: tuple[Path, int]
    force_mode: ForceMode | None
    alpha_trial: bool


def runtime_dir():
    runtime_home = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_home:
        return Path(runtime_home) / "simagic-ffb"
    system_runtime = Path("/run/user") / str(os.getuid())
    if system_runtime.is_dir():
        return system_runtime / "simagic-ffb"
    state_home = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state"
    return Path(state_home) / "assetto-corsa-ffb" / "runtime"


@contextmanager
def _open_runtime(*, create=False):
    directory = runtime_dir()
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | _SAFE_OPEN)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise OSError(f"The SIMAGIC runtime directory must be private and owned by the current user: {directory}")
        yield directory, fd
    finally:
        os.close(fd)


def _single_owner_file(info):
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1


@contextmanager
def _open_lock(directory_fd, name, *, create=False):
    flags = os.O_RDWR | os.O_CREAT if create else os.O_RDONLY
    fd = os.open(name, flags | _SAFE_OPEN, 0o600, dir_fd=directory_fd)
    try:
        info = os.fstat(fd)
        mode = stat.S_IMODE(info.st_mode)
        # Older bridge releases created an empty lock with the default umask.
        legacy = name == _BRIDGE_LOCK and mode == 0o644 and info.st_size == 0
        if not _single_owner_file(info) or (mode & 0o077 and not legacy):
            raise OSError(f"The SIMAGIC lock must be a private regular file owned by the current user: {name}")
        yield fd, legacy
    finally:
        os.close(fd)


def _lock_held(directory_fd):
    with _open_lock(directory_fd, _BRIDGE_LOCK) as (fd, _):
        try:
            flock(fd, LOCK_EX | LOCK_NB)
        except BlockingIOError:
            return True
    return False


@contextmanager
def reserve_runtime_lock(name):
    with _open_runtime(create=True) as runtime:
        _, directory_fd = runtime
        with _open_lock(directory_fd, name, create=True) as (fd, legacy):
            try:
                flock(fd, LOCK_EX | LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeLockBusy(f"Another operation already holds {name}") from error
            if legacy:
                # Tighten permissions in place while holding the original lock.
                os.fchmod(fd, 0o600)
            yield runtime


@contextmanager
def reserve_bridge_lock():
    """Coordinate the updater with wheel access using the same lock inode."""
    with reserve_runtime_lock(_BRIDGE_LOCK) as runtime:
        yield runtime


def _read_ready(directory_fd):
    fd = os.open(_READY_STATUS, os.O_RDONLY | _SAFE_OPEN, dir_fd=directory_fd)
    with os.fdopen(fd, "rb") as status:
        info = os.fstat(status.fileno())
        if (not _single_owner_file(info) or info.st_mode & 0o022
                or info.st_size > _READY_LIMIT):
            return None
        data = status.read(_READY_LIMIT + 1)
        if len(data) > _READY_LIMIT:
            return None
    return json.loads(data)


def process_start(pid):
    process = Path("/proc") / str(pid)
    if process.stat().st_uid != os.getuid():
        return None
    fields = (process / "stat").read_text().rsplit(") ", 1)[1].split()
    return None if fields[0] == "Z" else fields[19]


def virtual_device_identity(device, *, native_identity, model):
    if not isinstance(device, str) or not re.fullmatch(r"/dev/input/event[0-9]+", device):
        return None
    node = INPUT_DEVICES / Path(device).name
    if not node.exists():
        return None
    info = (INPUT_CLASS / node.name / "device").resolve(strict=True)
    if info.parent != VIRTUAL_INPUT:
        return None
    name = (info / "name").read_text().strip()
    if native_identity:
        if (canonical_model(name) != model
                or (info / "id/vendor").read_text().strip() != "0483"
                or (info / "id/product").read_text().strip() != "0522"):
            return None
    elif name != VIRTUAL_NAME:
        return None
    return info, info.stat().st_ino


def ready_reusable_bridge(profile: WheelProfile):
    """Return the session of a ready GUI or terminal bridge for this wheel."""
    try:
        with _open_runtime() as (_, directory_fd):
            if not _lock_held(directory_fd):
                return None
            metadata = _read_ready(directory_fd)
        if not isinstance(metadata, dict) or metadata.get("managed") is not False:
            return None
        if any(type(metadata.get(field, False)) is not bool for field in ("gui_session", "native_identity")):
            return None
        legacy = {"physical_usb", "physical_model", "alpha_trial"}.isdisjoint(metadata)
        alpha_trial = metadata.get("alpha_trial", False)
        if legacy:
            # Older bridges did not publish physical identity. Automatic Steam
            # discovery only reaches this fallback with one connected wheel.
            if not profile.verified or profile.model != "Alpha Ultimate":
                return None
        elif (not isinstance(metadata.get("physical_usb"), list) or len(metadata["physical_usb"]) != 2
              or type(metadata["physical_usb"][1]) is not int
              or metadata["physical_usb"] != [str(profile.usb_path), profile.usb_inode]
              or metadata.get("physical_model") != profile.model
              or not isinstance(metadata.get("alpha_trial"), bool)):
            return None
        if profile.usb_path.stat().st_ino != profile.usb_inode:
            return None
        pid = metadata.get("pid")
        started = metadata.get("started")
        if (type(pid) is not int or not 0 < pid <= 2**31 - 1
                or not isinstance(started, str) or not re.fullmatch(r"[0-9]{1,20}", started)):
            return None
        if process_start(pid) != started:
            return None
        device = metadata.get("device")
        virtual_device = virtual_device_identity(device, native_identity=metadata.get("native_identity") is True,
                                                 model=profile.model)
        if virtual_device is None:
            return None
        force_mode = None
        if "force_mode" in metadata:
            force_mode = ForceMode(metadata["force_mode"])
            if (force_mode is ForceMode.ALPHA_TRIAL) != alpha_trial:
                return None
        owner = "GUI" if metadata.get("gui_session") is True else "terminal"
        return BridgeSession(Path(device), owner, pid, started, virtual_device, force_mode, alpha_trial)
    except (OSError, ValueError, IndexError, RecursionError):
        # Shutdown, an old record after a crash, or a partially removed device.
        return None


def bridge_lock_held():
    try:
        with _open_runtime() as (_, directory_fd):
            return _lock_held(directory_fd)
    except FileNotFoundError:
        return False


@contextmanager
def _reserve_wheel_lock():
    try:
        with reserve_bridge_lock() as runtime:
            yield runtime
    except RuntimeLockBusy as error:
        raise OSError("Another SIMAGIC bridge or settings operation already owns the wheel") from error


@contextmanager
def reserve_wheel_access():
    """Keep bridge motor output and wheel settings from running together."""
    with _reserve_wheel_lock() as (directory, _):
        yield directory


@contextmanager
def reserve_bridge():
    with _reserve_wheel_lock() as (_, directory_fd):
        def clear_status():
            try:
                os.unlink(_READY_STATUS, dir_fd=directory_fd)
            except FileNotFoundError:
                pass

        clear_status()

        def publish(device, managed, *, gui_session=False, native_identity=False,
                    physical_usb: tuple[str, int] | None = None, physical_model=None,
                    force_mode: ForceMode):
            metadata = dict(pid=os.getpid(), started=process_start(os.getpid()),
                            device=str(device), managed=managed, gui_session=gui_session,
                            native_identity=native_identity, physical_usb=physical_usb,
                            physical_model=physical_model, force_mode=force_mode.value,
                            alpha_trial=force_mode is ForceMode.ALPHA_TRIAL)
            data = json.dumps(metadata).encode("utf-8")
            if len(data) > _READY_LIMIT:
                raise ValueError("The SIMAGIC readiness record is too large")
            name = f"ready-{token_hex(16)}"
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _SAFE_OPEN, 0o600,
                         dir_fd=directory_fd)
            try:
                with os.fdopen(fd, "wb") as temporary:
                    temporary.write(data)
                os.replace(name, _READY_STATUS, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
            finally:
                try:
                    os.unlink(name, dir_fd=directory_fd)
                except FileNotFoundError:
                    pass

        try:
            yield publish
        finally:
            clear_status()
