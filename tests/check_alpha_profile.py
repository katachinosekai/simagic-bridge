#!/usr/bin/env python3
"""Check Alpha identity and HID profile discovery without sending USB reports."""

from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import alpha_profile as profile


# Report descriptor from the verified Alpha Ultimate profile. This contains
# HID report definitions only. USB identity comes from separate attributes.
ULTIMATE_DESCRIPTOR = bytes.fromhex(
    "050115000904a101050185010901150027ffff000075109501a1000930810226ff0f750c"
    "093181020932810209338102093481020935810209368102c0150025033500460e016514"
    "750495010939810205091500250155006500190129747501957481020600ff0901750895"
    "0c81020902750895149102850209037508953f91020600ff0901a102150026ff00750885"
    "80953f0901b1028581953f0901b1028582953f0901b102859095f00901b1028591953d09"
    "01b102c0c0"
)
INPUT_CHANGE = ULTIMATE_DESCRIPTOR.replace(bytes.fromhex("950c8102"), bytes.fromhex("950d8102"), 1)
OUTPUT_1 = bytes.fromhex("0902750895149102")
OUTPUT_2 = bytes.fromhex("850209037508953f9102")


class DescriptorChecks(unittest.TestCase):
    def test_verified_layout_and_unrelated_input_change(self):
        self.assertEqual(sha256(ULTIMATE_DESCRIPTOR).hexdigest(), profile.DESCRIPTOR_SHA256)
        self.assertTrue(profile.output_layout_matches(ULTIMATE_DESCRIPTOR))
        self.assertNotEqual(INPUT_CHANGE, ULTIMATE_DESCRIPTOR)
        self.assertTrue(profile.output_layout_matches(INPUT_CHANGE))

    def test_complete_output_layout_must_match(self):
        changes = {
            "report 1 absent": (OUTPUT_1, b""),
            "report 2 absent": (OUTPUT_2, b""),
            "added report": (OUTPUT_2, OUTPUT_2 + bytes.fromhex("850309039102")),
            "report 1 id": (OUTPUT_1, bytes.fromhex("8504") + OUTPUT_1),
            "report 1 width": (OUTPUT_1, bytes.fromhex("0902750795149102")),
            "report 1 count": (OUTPUT_1, bytes.fromhex("0902750895159102")),
            "report 2 flags": (OUTPUT_2, bytes.fromhex("850209037508953f9100")),
            "report 2 usage": (OUTPUT_2, bytes.fromhex("850209047508953f9102")),
            "usage page": (bytes.fromhex("0600ff090175"), bytes.fromhex("0601ff090175")),
            "logical min and max": (OUTPUT_1, bytes.fromhex("15012502") + OUTPUT_1),
            "collection usage": (bytes.fromhex("0904a101"), bytes.fromhex("0905a101")),
            "collection nesting": (OUTPUT_1, bytes.fromhex("0902a002") + OUTPUT_1 + b"\xc0"),
        }
        for description, (before, after) in changes.items():
            with self.subTest(description=description):
                self.assertIn(before, ULTIMATE_DESCRIPTOR)
                self.assertFalse(profile.output_layout_matches(ULTIMATE_DESCRIPTOR.replace(before, after, 1)))

    def test_incomplete_or_unsupported_descriptors(self):
        for layout in (b"", ULTIMATE_DESCRIPTOR[:-1], ULTIMATE_DESCRIPTOR + b"\x93\x02",
                       ULTIMATE_DESCRIPTOR + b"\xc0", ULTIMATE_DESCRIPTOR + b"\xa4",
                       ULTIMATE_DESCRIPTOR + b"\xb4", ULTIMATE_DESCRIPTOR + b"\x0c",
                       ULTIMATE_DESCRIPTOR + b"\xfe\x00\x00", ULTIMATE_DESCRIPTOR + b"\x09\x01"):
            self.assertFalse(profile.output_layout_matches(layout))


class DiscoveryChecks(unittest.TestCase):
    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.root = Path(self.context.enter_context(tempfile.TemporaryDirectory()))
        self.usb_devices = self.root / "sys/bus/usb/devices"
        self.input_class = self.root / "sys/class/input"
        self.devices = self.root / "dev"
        for path in (self.usb_devices, self.input_class, self.devices / "input/by-id"):
            path.mkdir(parents=True)
        self.context.enter_context(patch.multiple(profile, USB_DEVICES=self.usb_devices,
                                                  INPUT_CLASS=self.input_class, DEVICES=self.devices))
        self.check_input = self.context.enter_context(patch.object(profile, "_check_event_node"))
        self.context.enter_context(patch.object(profile, "_node_matches", return_value=True))

    def wheel(self, number, model, descriptor=ULTIMATE_DESCRIPTOR, *, revision="0210", product_id="0522"):
        usb = self.root / f"sys/devices/2-{number}"
        usb.mkdir(parents=True)
        (self.usb_devices / usb.name).symlink_to(usb)
        attrs = {"idVendor": "0483", "idProduct": product_id, "bcdDevice": revision,
                 "product": f"SIMAGIC {model}", "serial": "private-USB-serial"}
        for name, value in attrs.items():
            (usb / name).write_text(value + "\n")
        hid = usb / f"2-{number}:1.0/0003:0483:0522.00{number:02d}"
        raw = hid / f"hidraw/hidraw{number}"
        raw.mkdir(parents=True)
        (self.devices / raw.name).touch()
        if descriptor is not None:
            (hid / "report_descriptor").write_bytes(descriptor)
        event = self.event(hid, number, model, "3007f")
        return usb, hid, event

    def event(self, hid, number, model, abs_bits):
        input_dir = hid / f"input/input{number}"
        event = input_dir / f"event{number}"
        event.mkdir(parents=True)
        (input_dir / "name").write_text(f"SIMAGIC SIMAGIC {model}\n")
        (input_dir / "capabilities").mkdir()
        (input_dir / "capabilities/abs").write_text(abs_bits + "\n")
        (self.input_class / event.name).symlink_to(event)
        dev_path = self.devices / "input" / event.name
        dev_path.touch()
        return dev_path

    def test_verified_ultimate_and_private_safe_diagnostics(self):
        usb, hid, event = self.wheel(1, "Alpha Ultimate")
        self.event(hid, 2, "Alpha Ultimate", "2")
        alias = self.devices / "input/by-id/label-event-joystick"
        alias.symlink_to(event)
        match = profile.select_wheel(alias)
        self.assertEqual(match.event_path, event)
        self.assertEqual(match.raw_path, self.devices / "hidraw1")
        self.assertEqual(match.usb_path, usb)
        self.assertEqual(match.usb_inode, usb.stat().st_ino)
        self.check_input.assert_called_once_with(event, (self.input_class / "event1").resolve(), "Alpha Ultimate")
        self.assertEqual(match.diagnostics(), {
            "model": "Alpha Ultimate", "product": "SIMAGIC Alpha Ultimate",
            "usb_id": "0483:0522", "usb_revision": "0210", "descriptor_sha256": profile.DESCRIPTOR_SHA256,
            "verified": True, "output_matches": True, "trial_allowed": True, "eligibility": "verified",
        })
        self.assertNotIn(str(self.root), json.dumps(match.diagnostics()))
        self.assertNotIn("private-USB-serial", json.dumps(match.diagnostics()))

    def test_explicit_selection_and_distinct_test_only_models(self):
        _, _, alpha = self.wheel(1, "Alpha")
        _, _, mini = self.wheel(2, "Alpha Mini", INPUT_CHANGE)
        _, _, ultimate = self.wheel(3, "Alpha Ultimate", INPUT_CHANGE)
        with self.assertRaisesRegex(ValueError, "Expected one connected"):
            profile.select_wheel()
        for event, name in ((alpha, "Alpha"), (mini, "Alpha Mini"), (ultimate, "Alpha Ultimate")):
            with self.subTest(name=name):
                match = profile.select_wheel(event)
                self.assertEqual(match.model, name)
                self.assertFalse(match.verified)
                self.assertTrue(match.output_matches)
                self.assertTrue(match.trial_allowed)
                self.assertEqual(match.diagnostics()["eligibility"], "compatible")

    def test_no_trial_for_mismatched_output_or_missing_descriptor(self):
        changes = ULTIMATE_DESCRIPTOR.replace(OUTPUT_1, b"", 1)
        for number, descriptor in ((1, changes), (2, None)):
            with self.subTest(descriptor=descriptor is not None):
                _, _, event = self.wheel(number, "Alpha Mini", descriptor, revision="private-USB-serial")
                match = profile.select_wheel(event)
                self.assertIsNone(match.usb_revision)
                self.assertEqual(match.descriptor_sha256, sha256(changes).hexdigest() if descriptor else None)
                self.assertFalse(match.verified)
                self.assertFalse(match.output_matches)
                self.assertFalse(match.trial_allowed)
                self.assertEqual(match.diagnostics()["eligibility"], "unsupported")

    def test_ambiguous_or_missing_raw_handle_stays_read_only(self):
        _, hid, event = self.wheel(1, "Alpha Ultimate")
        (hid / "hidraw/hidraw9").mkdir()
        match = profile.select_wheel(event)
        self.assertIsNone(match.raw_path)
        self.assertTrue(match.verified)
        self.assertFalse(match.trial_allowed)
        self.assertEqual(match.diagnostics()["eligibility"], "unsupported")
        (hid / "hidraw/hidraw9").rmdir()
        (self.devices / "hidraw1").unlink()
        self.assertIsNone(profile.select_wheel(event).raw_path)

    def test_ambiguous_primary_input_rejects_automatic_and_explicit(self):
        _, hid, event = self.wheel(1, "Alpha Mini")
        self.event(hid, 2, "Alpha Mini", "1")
        for requested in (None, event):
            with self.assertRaisesRegex(ValueError, "Expected one primary"):
                profile.select_wheel(requested)

    def test_unsupported_usb_ids_and_products(self):
        _, _, evo = self.wheel(1, "Alpha EVO")
        _, _, m10 = self.wheel(2, "M10")
        _, _, other_id = self.wheel(3, "Alpha Ultimate", product_id="a355")
        for requested in (evo, m10, other_id):
            with self.assertRaisesRegex(ValueError, "does not belong to a supported"):
                profile.select_wheel(requested)
        with self.assertRaisesRegex(ValueError, "Expected one connected"):
            profile.select_wheel()


if __name__ == "__main__":
    unittest.main()
