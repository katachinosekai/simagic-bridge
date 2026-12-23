"""Send live RPM and button lighting to an enrolled GTS wheel over hidraw."""

from contextlib import contextmanager, suppress
from fcntl import ioctl
from threading import Event
from time import monotonic, sleep
from typing import Iterable

from alpha_profile import WheelProfile
from bridge_state import RuntimeLockBusy, reserve_runtime_lock
import gts_lighting as lighting
from wheelbase_settings import _current_profile, _device, _require_same_device, _same_node


_WRITE_INTERVAL = 0.025
_PROFILE_INTERVAL = 0.25
_STALE_INTERVAL = 0.4
_THRESHOLDS = slice(41, 51)
_IDLE_REPORT = bytes.fromhex("91 04 00 00 00 a0 10 00 00 64") + bytes(52)
_BUTTON_BITS = {"ABS": 0x01, "Traction Control": 0x02}


@contextmanager
def _reserve_rpm_output():
    # The bridge already holds bridge.lock against persistent settings changes.
    # A separate lock prevents two launchers sharing a bridge from writing RPM.
    try:
        with reserve_runtime_lock("gts-rpm.lock"):
            yield
    except RuntimeLockBusy as error:
        raise OSError("Another launcher already owns the GTS RPM lights") from error


def _rpm_report(sample, thresholds):
    if sample is None:
        return _IDLE_REPORT
    rpm, redline = sample[:2]
    events = sample[2] if len(sample) == 3 else ()
    # The event bits share byte 5 with the RPM stage in the high nibble.
    button_bits = sum(bit for name, bit in _BUTTON_BITS.items() if name in events)
    rpm_known = type(rpm) is int and rpm > 0 and type(redline) is int and redline > 0
    if not rpm_known and not button_bits:
        return _IDLE_REPORT
    report = bytearray(_IDLE_REPORT)
    if rpm_known:
        fraction = min(100, 100 * rpm // redline)
        stage = len(thresholds) - sum(threshold <= fraction for threshold in thresholds)
        report[3:5] = min(rpm, 0x7FFF).to_bytes(2, "big")
        report[5] = stage << 4
        report[14] = fraction
    report[5] |= button_bits
    # This live flag was set in every captured in-game telemetry report.
    report[15] = 0x01
    return bytes(report)


def _send(fd, report):
    data = bytearray(report)
    if ioctl(fd, lighting._SET_PART, data, True) != len(data):
        raise OSError("Incomplete GTS RPM lighting report")


def _check_profile(fd, baseline, signature):
    if (lighting._enrolled_signature() != signature
            or lighting._get_profile(fd) != baseline):
        raise ValueError("The enrolled GTS lighting profile changed during RPM output")


def _check_write(fd, profile):
    if profile.usb_path.stat().st_ino != profile.usb_inode or not _same_node(fd, profile.raw_path):
        raise ValueError("The selected wheelbase changed during GTS RPM output")
    lighting._check_simpro_closed()


def run_rpm_lights(
    profile: WheelProfile, samples: Iterable[tuple[int, int] | tuple[int, int | None, frozenset[str]] | None],
    stop: Event,
) -> None:
    """Consume RPM and optional button activity while the launcher owns the bridge."""
    if stop.is_set():
        return
    with _reserve_rpm_output():
        if _current_profile() != profile:
            raise ValueError("The selected wheelbase changed before GTS RPM output")
        signature = lighting._enrolled_signature()
        with _device(profile, write=True) as fd:
            lighting._verify_firmware(fd, profile)
            baseline = lighting._get_stable_profile(fd, profile)
            lighting._snapshot(fd, profile, baseline, signature)
            thresholds = baseline[_THRESHOLDS]
            if any(threshold > 100 for threshold in thresholds):
                raise ValueError("Unsupported GTS RPM lighting thresholds")
            lighting._check_simpro_closed()

            next_write = 0.0
            next_profile_check = 0.0
            last_sample_at = 0.0
            is_idle = True
            attempted = False
            try:
                for sample in samples:
                    if stop.is_set():
                        break
                    now = monotonic()
                    if sample is not None:
                        last_sample_at = now
                    elif now - last_sample_at < _STALE_INTERVAL:
                        continue
                    if now < next_write:
                        continue
                    report = _rpm_report(sample, thresholds)
                    if report == _IDLE_REPORT and is_idle:
                        continue
                    # Check live ownership on every write. Read the full HID
                    # profile periodically to keep control traffic low.
                    if now >= next_profile_check:
                        _require_same_device(fd, profile)
                        _check_profile(fd, baseline, signature)
                        next_profile_check = monotonic() + _PROFILE_INTERVAL
                    _check_write(fd, profile)
                    if stop.is_set():
                        break
                    attempted = True
                    try:
                        _send(fd, report)
                        is_idle = report == _IDLE_REPORT
                    finally:
                        next_write = monotonic() + _WRITE_INTERVAL
            finally:
                if attempted:
                    # Use the same device and enrollment guards during cleanup.
                    with suppress(OSError, ValueError):
                        remaining = next_write - monotonic()
                        if remaining > 0:
                            sleep(remaining)
                        _require_same_device(fd, profile)
                        _check_profile(fd, baseline, signature)
                        _check_write(fd, profile)
                        _send(fd, _IDLE_REPORT)
