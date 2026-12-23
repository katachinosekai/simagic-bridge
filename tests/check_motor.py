"""Verify packet framing, finite playback and shutdown with simulated USB output."""

import errno
import os
import struct
import unittest
from unittest.mock import Mock, patch

from evdev import AbsInfo, ecodes as e, ff

from motor import (
    BLOCKS, LIMIT, LIVE_DAMPER_LIMIT, LIVE_STEERING_LIMIT, NATIVE_LIMIT, PULSE_MS, STALE_SECONDS,
    HidOutput, Motor, bench_pulse, damper_report,
)
from wheel_probe import bench_center, run_bench, run_gain_bench


class SimulatedHid:
    def __init__(self):
        self.reports = []
        self.closed = False
        self.fail_command = None

    def write(self, packet):
        if packet[2] == self.fail_command:
            raise OSError("USB disconnected")
        assert not self.closed
        assert len(packet) == 21
        assert packet[0] == 1
        self.reports.append(packet)

    def close(self):
        self.closed = True


class TestMotor(unittest.TestCase):
    def setUp(self):
        self.hid = SimulatedHid()
        self.time = 2.0
        self.motor = Motor(self.hid, lambda: self.time)

    def upload_constant(self, level=32767, direction=0x4000):
        values = ff.EffectType(ff_constant_effect=ff.Constant(level, ff.Envelope()))
        effect = ff.Effect(e.FF_CONSTANT, 0, direction, ff.Trigger(), ff.Replay(), values)
        self.motor.upload(effect)
        return effect

    def upload_damper(self):
        axes = (ff.Condition * 2)()
        axes[0] = ff.Condition(0xffff, 0xffff, 32767, -32768, 0, 0)
        vals = ff.EffectType(ff_condition_effect=axes)
        effect = ff.Effect(e.FF_DAMPER, 1, 0, ff.Trigger(), ff.Replay(), vals)
        self.motor.upload(effect)
        return effect

    def test_arming_probe_emits_single_bounded_pulse(self):
        bench_pulse(self.motor)
        self.assertEqual([list(p[1:4]) for p in self.hid.reports],
                         [[1, 1, 1], [5, 1, LIMIT], [10, 1, 1]])
        self.assertEqual(self.hid.reports[0][4:6], struct.pack("<H", PULSE_MS))
        self.assertEqual(self.hid.reports[-1][4], 1)

    def test_second_diagnostic_level_cannot_change_live_limit(self):
        with self.assertRaises(ValueError):
            bench_pulse(self.motor, 301)
        self.assertEqual(self.hid.reports, [])
        bench_pulse(self.motor, 300)
        self.assertEqual(struct.unpack_from("<h", self.hid.reports[1], 3)[0], 300)
        self.assertEqual(self.hid.reports[0][4:6], struct.pack("<H", PULSE_MS))
        self.upload_constant()
        self.motor.play(0, 1)
        self.motor.pump()
        self.assertEqual(struct.unpack_from("<h", self.hid.reports[-2], 3)[0], LIVE_STEERING_LIMIT)

    def test_preloaded_effect_starts_on_late_play_with_a_finite_pulse(self):
        self.upload_constant()
        self.time += 1
        self.motor.pump()
        self.assertEqual(self.hid.reports, [])
        self.motor.play(0, 6000)
        self.motor.pump()
        self.assertEqual(self.hid.reports[0][4:6], struct.pack("<H", PULSE_MS))
        self.assertEqual(struct.unpack_from("<h", self.hid.reports[1], 3)[0], LIVE_STEERING_LIMIT)
        self.assertEqual(self.hid.reports[2][3:5], b"\x01\x01")
        self.time += 0.140
        self.motor.pump()
        self.assertEqual(self.hid.reports[-1][1:5], b"\x0a\x01\x03\x00")

    def test_timeout_stops_once_and_fresh_frames_resume_requested_play(self):
        effect = self.upload_constant()
        self.motor.play(0, 1)
        self.motor.pump()
        self.time += 0.140
        self.motor.pump()
        self.assertEqual(self.hid.reports[-1][1:5], b"\x0a\x01\x03\x00")
        count = len(self.hid.reports)
        self.motor.pump()
        self.assertEqual(len(self.hid.reports), count)
        self.motor.upload(effect)
        self.motor.pump()
        self.assertEqual(self.hid.reports[-1][1:5], b"\x0a\x01\x01\x01")

    def test_play_refreshes_only_its_effect_and_watchdog_reports_both_kinds(self):
        steering = self.upload_constant()
        self.upload_damper()
        self.motor.play(0, 1)
        self.motor.play(1, 1)
        self.motor.pump()

        self.time += 0.120
        self.motor.play(1, 1)
        self.time += 0.025
        with self.assertLogs(level="INFO") as logs:
            self.motor.pump()
        self.assertEqual([r[1:5] for r in self.hid.reports[-2:]],
                         [b"\x0a\x01\x03\x00", b"\x0a\x05\x01\x01"])
        self.assertIn("FF_CONSTANT effect_id=0 input_age_ms=145", logs.output[0])
        self.assertEqual(self.motor.stale_stops_by_kind, {e.FF_CONSTANT: 1})

        self.motor.upload(steering)
        self.motor.pump()
        self.time += 0.115
        with self.assertLogs(level="INFO") as logs:
            self.motor.pump()
        self.assertEqual([r[1:5] for r in self.hid.reports[-2:]],
                         [b"\x0a\x01\x01\x01", b"\x0a\x05\x03\x00"])
        self.assertIn("FF_DAMPER effect_id=1 input_age_ms=140 constant_input_age_ms=115", logs.output[0])
        self.assertEqual(self.motor.stale_stops_by_kind, {e.FF_CONSTANT: 1, e.FF_DAMPER: 1})

        self.time += 0.030
        with self.assertNoLogs(level="INFO"):
            self.motor.pump()
        with self.assertLogs(level="INFO") as logs:
            self.motor.close()
        self.assertIn("stale_stops=3", logs.output[1])
        self.assertIn("constant_stale_stops=2 damper_stale_stops=1", logs.output[1])

    def test_live_updates_renew_finite_pulses_and_apply_gain(self):
        self.upload_constant(1000, direction=0xc000)
        self.motor.play(0, 1)
        self.motor.pump()
        self.assertEqual(struct.unpack_from("<h", self.hid.reports[1], 3)[0], -LIVE_STEERING_LIMIT)
        self.time += 0.065
        self.motor.set_gain(32767)
        self.upload_constant(500, direction=0xc000)
        self.motor.pump()
        self.assertEqual(len(self.hid.reports), 5)
        self.assertEqual(struct.unpack_from("<h", self.hid.reports[3], 3)[0], -76)
        self.motor.set_gain(0)
        self.motor.pump()
        self.assertEqual(struct.unpack_from("<h", self.hid.reports[-1], 3)[0], 0)

    def test_damper_limits_and_erase_stop(self):
        self.upload_damper()
        self.motor.play(1, 1)
        self.motor.pump()
        self.assertEqual(self.hid.reports[1][1:4], bytes((3, BLOCKS[e.FF_DAMPER], 0)))
        self.assertEqual(struct.unpack_from("<6h", self.hid.reports[1], 4)[1:5],
                         (LIVE_DAMPER_LIMIT, -LIVE_DAMPER_LIMIT, LIVE_DAMPER_LIMIT, LIVE_DAMPER_LIMIT))
        self.motor.erase(1)
        self.assertEqual(self.hid.reports[-1][1:5], b"\x0a\x05\x03\x00")

    def test_steering_only_uses_combined_budget_without_damper_output(self):
        self.motor = Motor(self.hid, lambda: self.time, steering_only=True)
        self.upload_constant()
        damper = ff.Effect(e.FF_DAMPER, 1, 0, ff.Trigger(), ff.Replay(), ff.EffectType())
        self.motor.upload(damper)
        self.motor.play(0, 1)
        self.motor.play(1, 1)
        self.motor.pump()
        self.assertEqual(len(self.hid.reports), 3)
        self.assertEqual(struct.unpack_from("<h", self.hid.reports[1], 3)[0], 300)
        self.assertEqual(self.hid.reports[2][1:5], b"\x0a\x01\x01\x01")

    def test_fast_updates_coalesce_and_pulse_renews_without_redefining(self):
        self.upload_constant(500)
        self.motor.play(0, 1)
        self.motor.pump()
        for step in range(1, 8):
            self.time = 2.0 + step / 1000
            self.upload_constant(500 + step)
            self.motor.pump()
        self.assertEqual(len(self.hid.reports), 3)
        self.time = 2.009
        self.motor.pump()
        self.assertEqual(len(self.hid.reports), 4)
        self.assertEqual(self.hid.reports[-1][1], 0x05)
        self.time = 2.026
        self.motor.pump()
        self.assertEqual(len(self.hid.reports), 5)
        self.assertEqual(self.hid.reports[-1][1:5], b"\x0a\x01\x01\x01")

    def test_identical_capped_usb_parameters_are_not_resent(self):
        self.upload_constant(2000)
        self.motor.play(0, 1)
        self.motor.pump()
        self.time += 0.009
        self.upload_constant(2500)
        self.motor.pump()
        self.assertEqual(len(self.hid.reports), 3)

    def test_shutdown_attempts_both_stops_if_first_fails(self):
        self.hid.fail_command = BLOCKS[e.FF_CONSTANT]
        with self.assertLogs(level="ERROR"):
            self.motor.close()
        self.assertTrue(self.hid.closed)
        self.assertEqual(self.hid.reports[-1][1:5], b"\x0a\x05\x03\x00")

    def test_initial_stop_error_fails_arming(self):
        self.hid.fail_command = BLOCKS[e.FF_CONSTANT]
        with self.assertLogs(level="ERROR"), self.assertRaises(OSError):
            self.motor.stop_all(required=True)
        self.assertEqual(self.hid.reports[-1][1:5], b"\x0a\x05\x03\x00")

    def test_delayed_parameters_do_not_start_a_stale_pulse(self):
        self.upload_constant()
        self.motor.play(0, 1)
        write = self.hid.write

        def delayed_write(packet):
            write(packet)
            if packet[1] == 5:
                self.time += STALE_SECONDS + 0.001

        with patch.object(self.hid, "write", side_effect=delayed_write):
            self.motor.pump()

        self.assertEqual([packet[1] for packet in self.hid.reports], [1, 5])
        self.assertEqual(self.motor.pulses[e.FF_CONSTANT], 0)

    def test_delayed_parameter_update_stops_running_effect_without_renewal(self):
        self.upload_constant(100)
        self.motor.play(0, 1)
        self.motor.pump()
        self.time += 0.03
        self.upload_constant(200)
        write = self.hid.write

        def delayed_write(packet):
            write(packet)
            if packet[1] == 5:
                self.time += STALE_SECONDS + 0.001

        with patch.object(self.hid, "write", side_effect=delayed_write):
            self.motor.pump()

        self.assertEqual(self.hid.reports[-1][1:5], b"\x0a\x01\x03\x00")
        self.assertEqual(self.motor.pulses[e.FF_CONSTANT], 1)
        self.assertEqual(self.motor.stale_stops, 1)

    def test_failed_hid_report_aborts_output_and_shutdown_attempts_both_stops(self):
        for failure in (20, BlockingIOError(errno.EAGAIN, os.strerror(errno.EAGAIN))):
            with self.subTest(failure=failure):
                hid = HidOutput.__new__(HidOutput)
                hid.fd = 123
                self.motor = Motor(hid, lambda: self.time)
                self.upload_constant()
                self.motor.play(0, 1)
                with (patch("motor.os.write", side_effect=(21, failure, 21, 21)) as write,
                      patch("motor.os.close") as close):
                    with self.assertRaises(OSError):
                        self.motor.pump()
                    self.motor.close()

                self.assertEqual([call.args[1][1:4] for call in write.call_args_list],
                                 [b"\x01\x01\x01", bytes((5, 1, LIVE_STEERING_LIMIT)),
                                  b"\x0a\x01\x03", b"\x0a\x05\x03"])
                close.assert_called_once_with(hid.fd)

    def test_failed_gain_change_requires_a_fresh_mute_on_shutdown(self):
        self.motor = Motor(self.hid, lambda: self.time, native=True)
        self.motor.send_native_gain(0)
        with patch.object(self.hid, "write", side_effect=OSError("Short USB report")):
            with self.assertRaises(OSError):
                self.motor.send_native_gain(65535)
        with patch("motor.time.sleep"):
            self.motor.close()
        self.assertEqual([p[1:3] for p in self.hid.reports[-4:]],
                         [b"\x40\x00", b"\x0a\x01", b"\x0a\x05", b"\x40\xff"])

    def test_native_gain_increase_stops_stale_effect_first(self):
        self.motor = Motor(self.hid, lambda: self.time, native=True)
        self.motor.set_gain(0)
        self.upload_constant()
        self.motor.play(0, 1)
        self.motor.pump()
        self.time += 0.12
        self.motor.pump()
        self.time += 0.02
        self.motor.set_gain(65535)
        self.motor.pump()

        self.assertEqual([p[1:4] for p in self.hid.reports[-2:]],
                         [b"\x0a\x01\x03", b"\x40\xff\x00"])

    def test_bench_rejects_steering_near_lock(self):
        source = Mock()
        source.axis_info.return_value = AbsInfo(61611, 0, 65535, 0, 0, 0)
        with self.assertRaisesRegex(ValueError, "Steering reads 94%"):
            bench_center(source)
        self.assertEqual(self.hid.reports, [])

    def test_bench_reports_encoder_motion_and_sends_explicit_stop(self):
        source = Mock()
        source.axis_info.side_effect = (
            AbsInfo(32766, 0, 65535, 0, 0, 0),
            AbsInfo(32765, 0, 65535, 0, 0, 0),
        )
        with (patch("wheel_probe.time.monotonic", side_effect=(0, 0.1, 0.2, 1)),
              patch("wheel_probe.time.sleep"), self.assertLogs(level="INFO") as logs):
            run_bench(source, 32767, self.motor)
        self.assertIn("Measured steering change: -2 to +0", logs.output[-2])
        self.assertIn("Last encoder movement before STOP: 200 ms", logs.output[-1])
        self.assertEqual([packet[3] for packet in self.hid.reports[-2:]], [3, 3])

    def test_bench_stops_early_when_wheel_travels_too_far(self):
        source = Mock()
        source.axis_info.return_value = AbsInfo(33279, 0, 65535, 0, 0, 0)
        with (patch("wheel_probe.time.monotonic", side_effect=(0, 0.1)),
              self.assertLogs(level="INFO") as logs):
            run_bench(source, 32767, self.motor)
        self.assertIn("sending explicit STOP at 100 ms", logs.output[-3])
        self.assertEqual([packet[3] for packet in self.hid.reports[-2:]], [3, 3])

    def test_native_full_scale_in_both_directions_uses_firmware_gain(self):
        self.motor = Motor(self.hid, lambda: self.time, native=True)
        self.motor.prepare()
        self.assertEqual([r[1:3] for r in self.hid.reports],
                         [b"\x40\x00", b"\x0a\x01", b"\x0a\x05", b"\x40\xff"])
        self.motor.set_gain(13107)
        self.upload_constant()
        self.motor.play(0, 1)
        self.motor.pump()
        self.assertEqual(self.hid.reports[-4][1:3], b"\x40\x33")
        self.assertEqual(self.hid.reports[-3][4:6], struct.pack("<H", PULSE_MS))
        self.assertEqual(struct.unpack_from("<h", self.hid.reports[-2], 3)[0], NATIVE_LIMIT)
        self.time += 0.01
        self.upload_constant(-32768)
        self.motor.pump()
        self.assertEqual(struct.unpack_from("<h", self.hid.reports[-1], 3)[0], -NATIVE_LIMIT)

    def test_native_damper_uses_dkms_unsigned_saturation_without_software_gain(self):
        for right, left, expected_right, expected_left in (
            (0, 65535, 0, 10000),
            (32767, 32768, 4999, 5000),
            (65535, 0, 10000, 0),
            (65535, 65535, 10000, 10000),
        ):
            with self.subTest(right=right, left=left):
                values = (0, 32767, -32768, right, left, 6553)
                packet = damper_report(values, .2, native=True)
                params = struct.pack("<3h3H", 0, 10000, -10000, expected_right, expected_left, 999)
                self.assertEqual(packet, b"\x01\x03\x05\x00" + params + bytes(5))

    def test_native_trial_keeps_firmware_gain_at_or_below_twenty_percent(self):
        self.motor = Motor(self.hid, lambda: self.time, native=True, trial=True)
        self.motor.prepare()
        self.assertEqual(self.hid.reports[-1][1:3], b"\x40\x33")
        self.motor.set_gain(65000)
        self.motor.pump()
        self.assertEqual(len(self.hid.reports), 4)
        self.motor.set_gain(0)
        self.motor.pump()
        self.assertEqual(self.hid.reports[-1][1:3], b"\x40\x00")

    def test_native_stale_and_shutdown_stop_before_resetting_gain(self):
        self.motor = Motor(self.hid, lambda: self.time, native=True)
        self.motor.prepare()
        self.upload_constant()
        self.motor.play(0, 1)
        self.motor.pump()
        self.time += 0.140
        self.motor.pump()
        self.assertEqual(self.hid.reports[-1][1:5], b"\x0a\x01\x03\x00")
        with patch("motor.time.sleep") as wait:
            self.motor.close()
        wait.assert_called_once_with(PULSE_MS / 1000)
        self.assertEqual([r[1:3] for r in self.hid.reports[-4:]],
                         [b"\x40\x00", b"\x0a\x01", b"\x0a\x05", b"\x40\xff"])
        self.assertTrue(self.hid.closed)

    def test_native_stop_failure_does_not_restore_gain(self):
        self.motor = Motor(self.hid, lambda: self.time, native=True)
        self.motor.prepare()
        self.hid.fail_command = BLOCKS[e.FF_CONSTANT]
        with self.assertLogs(level="ERROR"):
            self.motor.close()
        self.assertEqual([r[1:3] for r in self.hid.reports[-2:]], [b"\x40\x00", b"\x0a\x05"])
        self.assertTrue(self.hid.closed)

    def test_gain_bench_uses_identical_small_pulses_and_aborts_if_zero_moves(self):
        self.motor = Motor(self.hid, lambda: self.time, native=True)
        source = Mock()
        source.axis_info.return_value = AbsInfo(32767, 0, 65535, 0, 0, 0)
        with patch("wheel_probe.run_bench", side_effect=(0, 65)) as bench:
            run_gain_bench(source, self.motor, 300)
        self.assertEqual([call.args[-1] for call in bench.call_args_list], [300, 300])
        self.assertEqual([r[1:3] for r in self.hid.reports], [b"\x40\x00", b"\x40\xff"])
        with patch("wheel_probe.run_bench", return_value=3) as bench:
            with self.assertRaisesRegex(ValueError, "zero-gain pulse"):
                run_gain_bench(source, self.motor, 300)
        bench.assert_called_once()


if __name__ == "__main__":
    unittest.main()
