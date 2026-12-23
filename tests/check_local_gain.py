#!/usr/bin/env python3
"""Check that local gain requires an explicit opt-in for each wheel profile."""

import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from local_gain import local_gain_eligible, local_gain_enabled, set_local_gain


class LocalGainTests(unittest.TestCase):
    def setUp(self):
        config = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": config}))
        self.directory = Path(config) / "assetto-corsa-ffb" / "alpha-local-gain"
        self.report = {
            "model": "Alpha Mini",
            "usb_id": "0483:0522",
            "usb_revision": "0100",
            "descriptor_sha256": "a" * 64,
            "verified": False,
            "trial_allowed": True,
            "output_matches": True,
        }

    def test_defaults_off_and_persists_opt_in_and_opt_out(self):
        self.assertTrue(local_gain_eligible(self.report))
        self.assertFalse(local_gain_enabled(self.report))
        set_local_gain(self.report, False)
        self.assertFalse(self.directory.exists())

        report = dict(self.report, usb_path="/some/private/sysfs/path", serial="private-serial")
        set_local_gain(report, True)
        self.assertTrue(local_gain_enabled(self.report))
        marker, = self.directory.iterdir()
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
        self.assertNotIn(b"private", marker.read_bytes())

        set_local_gain(self.report, False)
        self.assertFalse(local_gain_enabled(self.report))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_each_profile_has_an_independent_toggle(self):
        variants = (
            dict(self.report, model="Alpha"),
            dict(self.report, model="Alpha Ultimate"),
            dict(self.report, descriptor_sha256="b" * 64),
            dict(self.report, usb_revision="0200"),
            dict(self.report, usb_revision=None),
        )
        set_local_gain(self.report, True)
        for variant in variants:
            with self.subTest(variant=variant):
                self.assertTrue(local_gain_eligible(variant))
                self.assertFalse(local_gain_enabled(variant))
                set_local_gain(variant, True)
        set_local_gain(self.report, False)
        for variant in variants:
            with self.subTest(variant=variant):
                self.assertTrue(local_gain_enabled(variant))

    def test_ineligible_reports_cannot_enable_gain(self):
        variants = (
            dict(self.report, model="Alpha EVO"),
            dict(self.report, usb_id="0483:0523"),
            dict(self.report, verified=True),
            dict(self.report, verified=0),
            dict(self.report, trial_allowed=1),
            dict(self.report, output_matches=False),
            dict(self.report, descriptor_sha256=None),
            dict(self.report, descriptor_sha256="a" * 63),
            dict(self.report, descriptor_sha256="ａ" * 64),
            dict(self.report, usb_revision="XYZ0"),
            {key: value for key, value in self.report.items() if key != "usb_revision"},
        )
        for variant in variants:
            with self.subTest(variant=variant):
                self.assertFalse(local_gain_eligible(variant))
                self.assertFalse(local_gain_enabled(variant))
                with self.assertRaises(ValueError):
                    set_local_gain(variant, True)
        self.assertFalse(self.directory.exists())

    def test_corrupt_or_nonprivate_settings_fail_closed(self):
        set_local_gain(self.report, True)
        marker, = self.directory.iterdir()
        marker.write_bytes(marker.read_bytes() + b"garbage")
        self.assertFalse(local_gain_enabled(self.report))

        set_local_gain(self.report, True)
        marker.chmod(0o644)
        self.assertFalse(local_gain_enabled(self.report))

        set_local_gain(self.report, True)
        self.directory.chmod(0o755)
        self.assertFalse(local_gain_enabled(self.report))

    def test_marker_symlinks_are_ignored(self):
        set_local_gain(self.report, True)
        marker, = self.directory.iterdir()
        moved = marker.with_name("moved")
        marker.rename(moved)
        marker.symlink_to(moved)
        self.assertFalse(local_gain_enabled(self.report))
        set_local_gain(self.report, True)
        self.assertTrue(local_gain_enabled(self.report))
        self.assertFalse(marker.is_symlink())

    def test_failed_write_removes_temporary_file(self):
        with patch.object(Path, "replace", side_effect=OSError("write failed")):
            with self.assertRaises(OSError):
                set_local_gain(self.report, True)
        self.assertFalse(local_gain_enabled(self.report))
        self.assertEqual(list(self.directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
