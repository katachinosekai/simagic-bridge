"""Force-feedback output for the verified SIMAGIC Alpha command format."""

import logging
import os
import stat
import struct
import time
from collections import Counter
from dataclasses import dataclass
from fcntl import ioctl

from evdev import ecodes as e

from alpha_profile import select_wheel
from local_gain import local_gain_enabled


# The tested hidraw effect transport uses report ID 1 with a 20-byte payload.
# The descriptor also advertises a separate, longer report with ID 2.
REPORT_ID = 1
REPORT_BYTES = 21
PULSE_MS = 50
RENEW_SECONDS = 0.025
STALE_SECONDS = 0.130
STALE_LOG_SECONDS = 5
WRITE_SECONDS = 0.008
LIMIT = 150                 # Default bench amplitude, in the 10,000-unit scale.
BENCH_LEVELS = (LIMIT, 300)
LIVE_STEERING_LIMIT = 240
LIVE_DAMPER_LIMIT = 60
STEERING_ONLY_LIMIT = LIVE_STEERING_LIMIT + LIVE_DAMPER_LIMIT
NATIVE_LIMIT = 10000
TRIAL_GAIN = 13107
BLOCKS = {e.FF_CONSTANT: 0x01, e.FF_DAMPER: 0x05}
HID_USB_ALPHA = (0x03, 0x0483, 0x0522)
HIDIOCGRAWINFO = 0x80084803  # _IOR('H', 0x03, struct hidraw_devinfo) on this PC.
HIDIOCGFEATURE_64 = 0xC0404807


def report(*payload):
    value = bytes((REPORT_ID, *payload))
    if len(value) > REPORT_BYTES:
        raise ValueError("Payload exceeds the Alpha Ultimate output report")
    return value.ljust(REPORT_BYTES, b"\0")


def effect_report(block):
    return report(0x01, block, 0x01, PULSE_MS, 0, 0, 0, 0, 0, 0xff, 0xff, 0x04, 0x3f)


def operation_report(block, playing):
    return report(0x0a, block, 0x01 if playing else 0x03, 1 if playing else 0)


def gain_report(gain):
    return report(0x40, gain >> 8)


def signed_scale(value, gain, limit=LIMIT):
    value = int(value * (10000 / (32767 if value >= 0 else 32768)) * gain)
    return max(-limit, min(value, limit))


def constant_report(value, gain, limit=LIMIT):
    magnitude = signed_scale(value, gain, limit)
    return report(0x05, BLOCKS[e.FF_CONSTANT], *struct.pack("<h", magnitude))


def damper_report(values, gain, *, native=False):
    center, right, left, right_sat, left_sat, deadband = values
    if native:
        return report(0x03, BLOCKS[e.FF_DAMPER], 0, *struct.pack(
            "<3h3H",
            signed_scale(center, 1, NATIVE_LIMIT),
            signed_scale(right, 1, NATIVE_LIMIT),
            signed_scale(left, 1, NATIVE_LIMIT),
            right_sat * NATIVE_LIMIT // 65535,
            left_sat * NATIVE_LIMIT // 65535,
            deadband * NATIVE_LIMIT // 65535,
        ))
    params = (
        signed_scale(center, 1, 10000),
        signed_scale(right, gain, LIVE_DAMPER_LIMIT),
        signed_scale(left, gain, LIVE_DAMPER_LIMIT),
        min(int(right_sat * 10000 / 65535 * gain), LIVE_DAMPER_LIMIT),
        min(int(left_sat * 10000 / 65535 * gain), LIVE_DAMPER_LIMIT),
        int(deadband * 10000 / 65535),
    )
    return report(0x03, BLOCKS[e.FF_DAMPER], 0, *struct.pack("<6h", *params))


def output_profile(event_path, *, alpha_trial, local_gain=False, native=False):
    profile = select_wheel(event_path)
    eligible = profile.trial_allowed if alpha_trial or native else profile.verified
    if local_gain:
        eligible = profile.trial_allowed and local_gain_enabled(profile.diagnostics())
    if not eligible or profile.raw_path is None:
        raise ValueError("This Alpha wheel profile is ineligible for motor output in this mode. "
                         "Run the compatibility check for details.")
    return profile


class HidOutput:
    def __init__(self, event_path, *, expected_usb, alpha_trial=False, local_gain=False, native=False):
        profile = output_profile(event_path, alpha_trial=alpha_trial, local_gain=local_gain, native=native)
        if (str(profile.usb_path), profile.usb_inode) != expected_usb:
            raise ValueError("The selected USB wheel changed before opening motor output")
        path = profile.raw_path
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            identity = struct.unpack("=Ihh", ioctl(self.fd, HIDIOCGRAWINFO, bytes(8)))
            current = output_profile(event_path, alpha_trial=alpha_trial, local_gain=local_gain, native=native)
            node = os.fstat(self.fd)
            if (identity != HID_USB_ALPHA or current != profile or not stat.S_ISCHR(node.st_mode)
                    or node.st_rdev != path.stat().st_rdev):
                raise ValueError("Raw HID device no longer matches the selected Alpha wheel")
        except BaseException:
            os.close(self.fd)
            raise

    def write(self, data):
        if os.write(self.fd, data) != len(data):
            raise OSError("Incomplete Alpha Ultimate USB output report")

    def base_strength(self):
        status = bytearray(64)
        status[0] = 0x81
        if ioctl(self.fd, HIDIOCGFEATURE_64, status, True) != len(status) or status[0] != 0x81:
            raise OSError("Unexpected Alpha Ultimate strength status report")
        strength = struct.unpack_from("<h", status, 4)[0]
        if not -100 <= strength <= 100:
            raise ValueError("Alpha Ultimate reports an invalid configured force strength")
        return strength

    def close(self):
        os.close(self.fd)


@dataclass
class Effect:
    kind: int
    values: tuple
    last_input: float
    dirty: bool = True
    renewed: float | None = None
    written: float = 0
    last_parameters: bytes | None = None


class Motor:
    """Bounded output with a finite firmware pulse and a stale-input stop."""

    def __init__(self, output, clock=time.monotonic, *, steering_only=False, native=False, trial=False,
                 alpha_trial=False):
        if alpha_trial and (native or trial or steering_only):
            raise ValueError("The Alpha compatibility trial requires bounded software force")
        self.output = output
        self.clock = clock
        self.steering_only = steering_only
        self.native = native
        self.alpha_trial = alpha_trial
        self.gain_limit = TRIAL_GAIN if trial else 65535
        self.gain_sent = None
        self.native_gain = 65535
        self.effects = {}
        self.playing = {}
        self.gain = 1.0
        self.ended = False
        self.packets_sent = 0
        self.peak_constant = 0
        self.uploads = Counter()
        self.pulses = Counter()
        self.stale_stops = 0
        self.stale_stops_by_kind = Counter()
        self.last_stale_log = {}
        self.unsupported_directions = 0
        self.started = time.perf_counter()
        self.cpu_started = time.process_time()
        self.longest_write = 0

    def write(self, data):
        start = time.perf_counter()
        self.output.write(data)
        self.longest_write = max(self.longest_write, time.perf_counter() - start)
        self.packets_sent += 1
        if data[1] == 0x05:
            magnitude = abs(struct.unpack_from("<h", data, 3)[0])
            self.peak_constant = max(self.peak_constant, magnitude)

    def send_native_gain(self, gain):
        bounded = min(gain, self.gain_limit)
        if bounded >> 8 != self.gain_sent:
            # A failed report leaves the firmware's gain uncertain.
            self.gain_sent = None
            self.write(gain_report(bounded))
            self.gain_sent = bounded >> 8

    def prepare(self):
        if self.native:
            self.send_native_gain(0)
        self.stop_all(required=True)
        if not self.alpha_trial:
            self.send_native_gain(65535)

    def stop(self, kind):
        effect_id = self.playing.pop(kind, None)
        if effect_id in self.effects:
            self.effects[effect_id].renewed = None
        self.write(operation_report(BLOCKS[kind], False))

    def stop_all(self, *, required=False):
        # Attempt each stop independently, even if the first write fails.
        failed = None
        for kind in BLOCKS:
            try:
                self.stop(kind)
            except OSError as error:
                failed = error
                logging.error("Could not send USB stop for block %#x: %s", BLOCKS[kind], error)
        if required and failed is not None:
            raise failed

    def close(self):
        if self.ended:
            return
        self.ended = True
        try:
            if not self.native:
                self.stop_all()
            else:
                self.stop_native()
        finally:
            self.output.close()
            logging.info("USB output closed: packets_sent=%d peak_constant=%d/%d",
                         self.packets_sent, self.peak_constant, 10000)
            logging.info("Effect totals: constant_uploads=%d damper_uploads=%d constant_pulses=%d "
                         "damper_pulses=%d stale_stops=%d unsupported_directions=%d "
                         "constant_stale_stops=%d damper_stale_stops=%d",
                         self.uploads[e.FF_CONSTANT], self.uploads[e.FF_DAMPER],
                         self.pulses[e.FF_CONSTANT], self.pulses[e.FF_DAMPER],
                         self.stale_stops, self.unsupported_directions,
                         self.stale_stops_by_kind[e.FF_CONSTANT], self.stale_stops_by_kind[e.FF_DAMPER])
            logging.info("Bridge timing: elapsed_s=%.2f cpu_s=%.2f longest_usb_write_ms=%.2f",
                         time.perf_counter() - self.started,
                         time.process_time() - self.cpu_started, self.longest_write * 1000)

    def stop_native(self):
        muted = False
        try:
            self.send_native_gain(0)
            muted = True
        except OSError as error:
            logging.error("Could not send USB zero gain: %s", error)
        try:
            self.stop_all(required=True)
        except OSError:
            return
        if muted:
            # Give the last finite pulse time to expire before restoring the
            # default firmware gain for another application.
            time.sleep(PULSE_MS / 1000)
            try:
                self.write(gain_report(65535))
            except OSError as error:
                logging.error("Could not reset default USB gain after STOP: %s", error)

    def upload(self, effect):
        if effect.type not in BLOCKS:
            return
        self.uploads[effect.type] += 1
        if self.steering_only and effect.type != e.FF_CONSTANT:
            return
        previous = self.effects.get(effect.id)
        if previous is not None and previous.kind != effect.type:
            self.erase(effect.id)
            previous = None
        if effect.type == e.FF_CONSTANT:
            magnitude = effect.u.ff_constant_effect.level
            if effect.direction == 0xc000:
                magnitude = -magnitude
            elif effect.direction != 0x4000:
                magnitude = 0  # Only the one-axis directions seen by the bridge.
                self.unsupported_directions += 1
            values = (magnitude,)
        else:
            d = effect.u.ff_condition_effect[0]
            values = (d.center, d.right_coeff, d.left_coeff, d.right_saturation,
                      d.left_saturation, d.deadband)
        if previous is None:
            self.effects[effect.id] = Effect(effect.type, values, self.clock())
        else:
            previous.dirty |= previous.values != values
            previous.last_input = self.clock()
            previous.values = values

    def erase(self, effect_id):
        effect = self.effects.pop(effect_id, None)
        if effect is not None and self.playing.get(effect.kind) == effect_id:
            self.stop(effect.kind)

    def play(self, effect_id, count):
        effect = self.effects.get(effect_id)
        if effect is None:
            return
        if count <= 0:
            if self.playing.get(effect.kind) == effect_id:
                self.stop(effect.kind)
            return
        active_id = self.playing.get(effect.kind)
        if active_id is not None and active_id != effect_id:
            self.stop(effect.kind)
        # An explicit play gives a preloaded effect a fresh watchdog window.
        effect.last_input = self.clock()
        effect.dirty = True
        self.playing[effect.kind] = effect_id

    def set_gain(self, value):
        value = min(65535, max(value, 0))
        if self.native:
            if self.native_gain != value:
                self.native_gain = value
                logging.info("Game requested firmware gain %.1f%%", value * 100 / 65535)
            return
        gain = value / 65535
        if gain == self.gain:
            return
        self.gain = gain
        logging.info("Game requested hardware gain %.1f%%", gain * 100)
        for effect in self.effects.values():
            effect.dirty = True

    def pump(self, *, check_active=None):
        if check_active is not None:
            check_active()
        playing = tuple(self.playing.items())
        if self.native and min(self.native_gain, self.gain_limit) >> 8 != self.gain_sent:
            # Stop expired effects before a gain change can amplify their last pulse.
            for kind, effect_id in playing:
                self._stop_if_stale(kind, effect_id, self.effects[effect_id], self.clock())
            if check_active is not None:
                check_active()
            self.send_native_gain(self.native_gain)
        for kind, effect_id in playing:
            effect = self.effects[effect_id]
            now = self.clock()
            if self._stop_if_stale(kind, effect_id, effect, now):
                continue

            starting = effect.renewed is None
            if starting:
                self.write(effect_report(BLOCKS[kind]))
            if starting or (effect.dirty and (not self.gain or now - effect.written >= WRITE_SECONDS)):
                parameters = self.parameters(effect)
                if starting or parameters != effect.last_parameters:
                    if check_active is not None:
                        check_active()
                    if self._stop_if_stale(kind, effect_id, effect, self.clock()):
                        continue
                    self.write(parameters)
                    effect.last_parameters = parameters
                    effect.written = self.clock()
                effect.dirty = False
            now = self.clock()
            if self._stop_if_stale(kind, effect_id, effect, now):
                continue
            if starting or now - effect.renewed >= RENEW_SECONDS:
                if check_active is not None:
                    check_active()
                # A slow USB report can consume the rest of the watchdog window.
                if self._stop_if_stale(kind, effect_id, effect, self.clock()):
                    continue
                self.write(operation_report(BLOCKS[kind], True))
                self.pulses[kind] += 1
                effect.renewed = self.clock()

    def _stop_if_stale(self, kind, effect_id, effect, now):
        age = now - effect.last_input
        if age < STALE_SECONDS:
            return False
        if effect.renewed is not None:
            self.write(operation_report(BLOCKS[kind], False))
            effect.renewed = None
            self._record_stale_stop(kind, effect_id, age, now)
        return True

    def _record_stale_stop(self, kind, effect_id, age, now):
        self.stale_stops += 1
        self.stale_stops_by_kind[kind] += 1
        if now - self.last_stale_log.get(kind, float("-inf")) < STALE_LOG_SECONDS:
            return
        self.last_stale_log[kind] = now
        steering = self.effects.get(self.playing.get(e.FF_CONSTANT))
        steering_age = "inactive" if steering is None else f"{(now - steering.last_input) * 1000:.0f}"
        logging.info("Watchdog stopped %s effect_id=%d input_age_ms=%.0f constant_input_age_ms=%s",
                     e.FF[kind], effect_id, age * 1000, steering_age)

    def parameters(self, effect):
        if effect.kind == e.FF_CONSTANT:
            if self.native:
                return constant_report(effect.values[0], 1, NATIVE_LIMIT)
            limit = STEERING_ONLY_LIMIT if self.steering_only else LIVE_STEERING_LIMIT
            return constant_report(effect.values[0], self.gain, limit)
        return damper_report(effect.values, self.gain, native=self.native)


def bench_pulse(motor, level=LIMIT):
    """One finite pulse without a refresh or an early USB stop."""
    if level not in BENCH_LEVELS:
        raise ValueError("Unsupported diagnostic pulse level")
    block = BLOCKS[e.FF_CONSTANT]
    motor.write(effect_report(block))
    motor.write(report(0x05, block, *struct.pack("<h", level)))
    motor.write(operation_report(block, True))
