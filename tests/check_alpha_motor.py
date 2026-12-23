"""Exercise the Alpha compatibility trial without sending hardware commands."""

import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evdev import ecodes as e, ff

from check_motor import SimulatedHid
from local_gain import set_local_gain
from motor import LIVE_STEERING_LIMIT, HidOutput, Motor, output_profile
from wheel_probe import compatibility_report
import wheel_probe


EVENT = Path("/dev/input/event123")
RAW = Path("/dev/hidraw123")
USB = ("/sys/devices/example", 123)
LOCAL_PROFILE = dict(model="Alpha Mini", usb_id="0483:0522", usb_revision="0210",
                     descriptor_sha256="a" * 64, verified=False, trial_allowed=True,
                     output_matches=True)


class AlphaTrialTest(unittest.TestCase):
    def test_trial_preserves_firmware_gain_and_bounds_game_commands(self):
        output = SimulatedHid()
        drive = Motor(output, alpha_trial=True)
        drive.prepare()
        effect = ff.Effect(
            e.FF_CONSTANT, 0, 0x4000, ff.Trigger(), ff.Replay(),
            ff.EffectType(ff_constant_effect=ff.Constant(32767, ff.Envelope())),
        )
        drive.upload(effect)
        drive.play(0, 1)
        drive.pump()
        drive.set_gain(0)
        drive.pump()
        drive.close()
        self.assertTrue(output.closed)
        self.assertFalse(any(report[1] == 0x40 for report in output.reports))
        self.assertEqual(
            [struct.unpack_from("<h", p, 3)[0] for p in output.reports if p[1] == 0x05],
            [LIVE_STEERING_LIMIT, 0],
        )
        self.assertEqual([p[1:4] for p in output.reports[-2:]],
                         [b"\x0a\x01\x03", b"\x0a\x05\x03"])

    def test_compatible_profile_can_use_native_or_legacy_trial_output(self):
        profile = SimpleNamespace(verified=False, trial_allowed=True, raw_path=RAW)
        with patch("motor.select_wheel", return_value=profile):
            self.assertIs(output_profile(EVENT, alpha_trial=True), profile)
            self.assertIs(output_profile(EVENT, alpha_trial=False, native=True), profile)
            with patch("motor.os.open") as open_raw, self.assertRaisesRegex(ValueError, "ineligible"):
                HidOutput(EVENT, expected_usb=USB)
            open_raw.assert_not_called()

    def test_incompatible_layout_cannot_open_even_during_trial(self):
        profile = SimpleNamespace(verified=False, trial_allowed=False, raw_path=RAW)
        with patch("motor.select_wheel", return_value=profile), patch("motor.os.open") as open_raw:
            for options in ({"alpha_trial": True}, {"native": True}):
                with self.assertRaisesRegex(ValueError, "ineligible"):
                    HidOutput(EVENT, expected_usb=USB, **options)
        open_raw.assert_not_called()

    def test_changed_usb_connection_cannot_open_raw_device(self):
        other = SimpleNamespace(verified=True, trial_allowed=True, raw_path=RAW,
                                usb_path=Path(USB[0]), usb_inode=124)
        with (patch("motor.select_wheel", return_value=other),
              patch("motor.os.open") as open_raw,
              self.assertRaisesRegex(ValueError, "changed")):
            HidOutput(EVENT, expected_usb=USB, alpha_trial=True)
        open_raw.assert_not_called()

    def test_raw_output_rechecks_saved_gain_and_profile_eligibility(self):
        profile = SimpleNamespace(verified=False, trial_allowed=True, raw_path=RAW,
                                  diagnostics=lambda: LOCAL_PROFILE)
        with (tempfile.TemporaryDirectory() as config,
              patch.dict(os.environ, {"XDG_CONFIG_HOME": config}),
              patch("motor.select_wheel", return_value=profile)):
            with self.assertRaisesRegex(ValueError, "ineligible"):
                output_profile(EVENT, alpha_trial=False, local_gain=True)
            set_local_gain(LOCAL_PROFILE, True)
            self.assertIs(output_profile(EVENT, alpha_trial=False, local_gain=True), profile)
            profile.trial_allowed = False
            with self.assertRaisesRegex(ValueError, "ineligible"):
                output_profile(EVENT, alpha_trial=False, local_gain=True)

    def test_probe_uses_current_setting_for_managed_local_mode(self):
        with (tempfile.TemporaryDirectory() as root,
              patch.dict(os.environ, {"XDG_CONFIG_HOME": root, "XDG_RUNTIME_DIR": root}),
              Path(__file__).open("rb") as event):
            profile = SimpleNamespace(event_path=Path(event.name).resolve(),
                                      usb_path=Path(USB[0]), usb_inode=USB[1],
                                      model=LOCAL_PROFILE["model"], diagnostics=lambda: LOCAL_PROFILE)
            for enabled in (False, True, False):
                with self.subTest(enabled=enabled):
                    set_local_gain(LOCAL_PROFILE, enabled)
                    ready_read, ready_write = os.pipe()
                    lifetime_read, lifetime_write = os.pipe()
                    try:
                        args = ["wheel_probe.py", "--alpha-local", "--live", "--grab",
                                "--ready-fd", str(ready_write), "--lifetime-fd", str(lifetime_read)]
                        with (patch.object(sys, "argv", args),
                              patch.object(wheel_probe, "select_wheel", return_value=profile),
                              patch.object(wheel_probe, "WheelSource") as source,
                              patch.object(wheel_probe, "HidOutput") as hid,
                              patch.object(wheel_probe, "Motor") as fake_motor,
                              patch.object(wheel_probe, "UInput"),
                              patch.object(wheel_probe, "relay")):
                            source.return_value.fd = event.fileno()
                            source.return_value.capabilities.return_value = {}
                            self.assertEqual(wheel_probe.main(), 0)
                            self.assertEqual(fake_motor.call_args.kwargs["native"], enabled)
                            self.assertEqual(hid.call_args.kwargs["local_gain"], enabled)
                            self.assertEqual(hid.call_args.kwargs["alpha_trial"], not enabled)
                            hid.return_value.base_strength.assert_not_called()
                    finally:
                        os.close(ready_read)
                        os.close(lifetime_write)

    def test_report_does_not_open_motor_output_or_share_exception_paths(self):
        for result in ({"model": "Alpha Mini", "verified": False}, None):
            with self.subTest(result=result), patch("sys.stdout", new_callable=io.StringIO) as stdout:
                with (patch("wheel_probe.select_wheel") as select,
                      patch("wheel_probe.HidOutput") as output):
                    if result is None:
                        select.side_effect = PermissionError("/private/placeholder")
                    else:
                        select.return_value.diagnostics.return_value = result
                    code = compatibility_report(EVENT)
                output.assert_not_called()
                reported = json.loads(stdout.getvalue())
                if result is not None:
                    self.assertEqual((code, reported), (0, result))
                else:
                    self.assertEqual(code, 1)
                    self.assertNotIn("/private", reported["error"])


if __name__ == "__main__":
    unittest.main()
