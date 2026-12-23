"""Exercise the captured GTS RPM reports and the guarded writer lifecycle."""

from contextlib import ExitStack, nullcontext
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from alpha_profile import DESCRIPTOR_SHA256, WheelProfile
from bridge_state import reserve_wheel_access, runtime_dir
import gts_rpm as rpm
from gts_rpm_matrix import RpmPalette, render_matrix


PROFILE = WheelProfile("Alpha Ultimate", Path("/dev/input/event52"), Path("/dev/hidraw123"),
                       Path("/sys/devices/example"), 123, DESCRIPTOR_SHA256, "0210", True)
THRESHOLDS = bytes((84, 86, 89, 91, 92, 93, 94, 96, 96, 96))
IDLE = bytes.fromhex("9104000000a010000064") + bytes(52)


class ReportTest(unittest.TestCase):
    def test_captured_rpm_fields_and_neutral_report(self):
        for speed, wire_speed, stage, percent in (
            (850, "0352", "a0", "0a"),
            (2000, "07d0", "a0", "19"),
            (4000, "0fa0", "a0", "32"),
            (6000, "1770", "a0", "4b"),
            (7400, "1ce8", "50", "5c"),
            (7900, "1edc", "00", "62"),
        ):
            with self.subTest(rpm=speed):
                expected = bytes.fromhex(f"910400{wire_speed}{stage}1000006400000000{percent}01")
                self.assertEqual(rpm._rpm_report((speed, 8000), THRESHOLDS), expected + bytes(46))
        for sample in (None, (0, 8000), (4000, 0), (-100, 8000)):
            self.assertEqual(rpm._rpm_report(sample, THRESHOLDS), IDLE)

    def test_ac_button_events_preserve_rpm_stage_and_ignore_unverified_flags(self):
        original = rpm._rpm_report((7400, 8000), THRESHOLDS)
        for events, bits in (
            (frozenset({"ABS"}), 1),
            (frozenset({"Traction Control"}), 2),
            (frozenset({"ABS", "Traction Control", "Pit Limiter", "DRS", "Flag"}), 3),
            (frozenset(), 0),
        ):
            with self.subTest(events=events):
                active = rpm._rpm_report((7400, 8000, events), THRESHOLDS)
                self.assertEqual(active, original[:5] + bytes([0x50 | bits]) + original[6:])

    def test_button_events_work_without_a_car_redline(self):
        event = rpm._rpm_report((7400, None, frozenset({"ABS"})), THRESHOLDS)
        self.assertEqual(event, IDLE[:5] + b"\xa1" + IDLE[6:15] + b"\x01" + IDLE[16:])
        self.assertEqual(rpm._rpm_report((7400, None, frozenset()), THRESHOLDS), IDLE)


class WriterTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        runtime = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime)}))
        usb = runtime / "device"
        usb.mkdir()
        self.profile = replace(PROFILE, usb_path=usb, usb_inode=usb.stat().st_ino)
        baseline = bytearray(241)
        baseline[0], baseline[54] = 0x90, 0x53
        baseline[41:51] = THRESHOLDS
        self.baseline = bytes(baseline)
        self.signature = rpm.lighting.profile_signature(self.baseline)
        self.selected = stack.enter_context(patch.object(rpm, "_current_profile", return_value=self.profile))
        stack.enter_context(patch.object(rpm, "_device", return_value=nullcontext(21)))
        self.identity = stack.enter_context(patch.object(rpm, "_same_node", return_value=True))
        stack.enter_context(patch.object(rpm, "_require_same_device"))
        self.firmware = stack.enter_context(patch.object(rpm.lighting, "_verify_firmware"))
        self.simpro = stack.enter_context(patch.object(rpm.lighting, "_check_simpro_closed"))
        stack.enter_context(patch.object(rpm.lighting, "_snapshot", wraps=rpm.lighting._snapshot))
        stack.enter_context(patch.object(rpm.lighting, "_node_identity", return_value=(1, 2, 3)))
        self.enrollment = stack.enter_context(
            patch.object(rpm.lighting, "_enrolled_signature", return_value=self.signature),
        )
        self.get_stable_profile = stack.enter_context(
            patch.object(rpm.lighting, "_get_stable_profile", return_value=self.baseline),
        )
        self.get_profile = stack.enter_context(patch.object(rpm.lighting, "_get_profile",
                                                            return_value=self.baseline))
        stack.enter_context(patch.object(rpm, "ioctl", side_effect=self.ioctl))
        stack.enter_context(patch.object(rpm, "monotonic", side_effect=lambda: self.clock))
        self.sleep = stack.enter_context(patch.object(rpm, "sleep", side_effect=self.advance))
        self.clock = 0
        self.stop = Event()
        self.writes = []

    def advance(self, duration):
        self.clock += duration

    def ioctl(self, fd, command, report, mutate):
        self.assertEqual((fd, command, mutate), (21, 0xC03E4806, True))
        self.assertEqual((report[:2], len(report)), (b"\x91\x04", 62))
        self.writes.append((self.clock, bytes(report)))
        return len(report)

    def run_samples(self, samples):
        rpm.run_rpm_lights(self.profile, samples, self.stop)

    def test_active_stale_and_exit_are_rate_limited(self):
        def samples():
            yield None
            yield (7400, 8000)
            self.advance(0.010)
            yield (1000, 8000)
            self.advance(0.020)
            yield (7900, 8000)
            self.advance(0.200)
            yield None
            self.advance(0.210)
            yield None
            self.advance(0.100)
            yield None
            yield (850, 8000)
            self.stop.set()
            yield (7900, 8000)

        with reserve_wheel_access():
            self.run_samples(samples())
        self.assertEqual([report for _, report in self.writes], [
            rpm._rpm_report((7400, 8000), THRESHOLDS),
            rpm._rpm_report((7900, 8000), THRESHOLDS),
            IDLE,
            rpm._rpm_report((850, 8000), THRESHOLDS),
            IDLE,
        ])
        self.assertAlmostEqual(self.writes[2][0] - self.writes[1][0], 0.410)
        self.assertAlmostEqual(self.writes[-1][0] - self.writes[-2][0], 0.025)
        self.sleep.assert_called_once()
        self.assertEqual(self.get_profile.call_count, 3)
        self.assertEqual(self.simpro.call_count, 6)

    def test_missing_telemetry_does_not_write(self):
        self.run_samples([None, (0, 8000), None])
        self.assertEqual(self.writes, [])

    def test_edited_profile_supplies_stored_stage_thresholds_to_rpm_writer(self):
        self.enrollment.return_value = rpm.lighting._extended_signature(self.baseline)
        edited = bytearray(self.baseline)
        edited[41], edited[54] = 81, 0x54
        edited[231] = edited[234] = 10
        self.get_stable_profile.return_value = self.get_profile.return_value = bytes(edited)
        self.run_samples([(6560, 8000)])
        self.assertEqual(self.writes[0][1][5], 0x90)
        self.assertEqual(self.writes[1][1], IDLE)

    def test_rpm_output_uses_the_enrolled_v3_redline_and_rejects_an_unmatched_matrix(self):
        edited = bytearray(self.baseline)
        edited[50] = 99
        stages = tuple(edited[41:50])
        palette = RpmPalette(tuple(range(10, 1, -1)), (4,) * 9, (1,) * 9, True, 99)
        edited[81:171] = render_matrix(palette, stages)
        state = rpm.lighting._PaletteState(stages, palette)
        self.enrollment.return_value = rpm.lighting._PaletteEnrollment(
            rpm.lighting._palette_signature(edited), (state,),
        )
        self.get_stable_profile.return_value = self.get_profile.return_value = bytes(edited)
        self.run_samples([(7840, 8000)])
        self.assertEqual([report[5] for _, report in self.writes], [0x10, 0xa0])
        self.writes.clear()
        edited[81] ^= 1
        self.get_stable_profile.return_value = bytes(edited)
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.run_samples([(7840, 8000)])
        self.assertEqual(self.writes, [])

    def test_refuses_firmware_or_open_simpro_before_any_write(self):
        self.firmware.side_effect = ValueError("Unsupported firmware")
        with self.assertRaisesRegex(ValueError, "Unsupported firmware"):
            self.run_samples([(7900, 8000)])
        self.firmware.side_effect = None
        self.simpro.side_effect = ValueError("Close SimPro")
        with self.assertRaisesRegex(ValueError, "Close SimPro"):
            self.run_samples([(7900, 8000)])
        self.assertEqual(self.writes, [])

    def test_simpro_opening_mid_session_prevents_further_writes(self):
        def samples():
            yield (7900, 8000)
            self.advance(0.030)
            self.simpro.side_effect = ValueError("Close SimPro")
            yield (7900, 8000)

        with self.assertRaisesRegex(ValueError, "Close SimPro"):
            self.run_samples(samples())
        self.assertEqual(len(self.writes), 1)

    def test_changed_profile_stops_output_and_skips_final_write(self):
        def samples():
            yield (7900, 8000)
            self.advance(0.300)
            self.get_profile.return_value = self.baseline[:54] + b"\x63" + self.baseline[55:]
            yield (7900, 8000)

        with self.assertRaisesRegex(ValueError, "lighting profile changed"):
            self.run_samples(samples())
        self.assertEqual(len(self.writes), 1)

    def test_replaced_device_prevents_further_writes(self):
        def samples():
            yield (7900, 8000)
            self.advance(0.030)
            self.identity.return_value = False
            yield (7900, 8000)

        with self.assertRaisesRegex(ValueError, "selected wheelbase changed"):
            self.run_samples(samples())
        self.assertEqual(len(self.writes), 1)

    def test_short_write_tries_neutral_and_propagates_error(self):
        def short_write(*args):
            size = self.ioctl(*args)
            return size - 1 if len(self.writes) == 1 else size

        with patch.object(rpm, "ioctl", side_effect=short_write):
            with self.assertRaisesRegex(OSError, "Incomplete GTS RPM lighting report"):
                self.run_samples([(7900, 8000)])
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(self.writes[-1][1], IDLE)

    def test_rpm_writer_lock_rejects_competing_launchers_and_symlinks(self):
        with rpm._reserve_rpm_output():
            with self.assertRaisesRegex(OSError, "already owns the GTS RPM lights"):
                self.run_samples([(7900, 8000)])
        lock = runtime_dir() / "gts-rpm.lock"
        lock.unlink()
        lock.symlink_to(self.profile.usb_path)
        with self.assertRaises(OSError):
            self.run_samples([(7900, 8000)])
        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
