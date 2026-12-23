"""Exercise the enrolled GTS lighting protocol with a synthetic HID device."""

from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from struct import pack, pack_into
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from alpha_profile import DESCRIPTOR_SHA256, HID_USB_ALPHA, WheelProfile
from bridge_state import reserve_wheel_access
import gts_lighting as lighting
from gts_rpm_matrix import RpmPalette, render_matrix
import wheelbase_settings as wheelbase


PROFILE = WheelProfile(
    model="Alpha Ultimate", event_path=Path("/dev/input/event52"), raw_path=Path("/dev/hidraw123"),
    usb_path=Path("/sys/devices/example"), usb_inode=123, descriptor_sha256=DESCRIPTOR_SHA256,
    usb_revision="0210", output_matches=True,
)
RAW_FD = 812


class LightingTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        config = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, {"XDG_CONFIG_HOME": config, "XDG_RUNTIME_DIR": config}))
        self.selected = stack.enter_context(patch.object(wheelbase, "select_wheel", return_value=PROFILE))
        stack.enter_context(patch.object(wheelbase, "_same_node", return_value=True))
        stack.enter_context(patch.object(wheelbase, "ioctl", side_effect=self.base_ioctl))
        stack.enter_context(patch.object(lighting, "ioctl", side_effect=self.lighting_ioctl))
        self.simpro = stack.enter_context(patch.object(lighting, "_check_simpro_closed"))
        self.sleep = stack.enter_context(patch.object(lighting, "sleep"))
        self.real_open, self.real_close, self.real_fstat = os.open, os.close, os.fstat
        stack.enter_context(patch.object(os, "open", side_effect=self.open_file))
        stack.enter_context(patch.object(os, "close", side_effect=self.close_file))
        stack.enter_context(patch.object(os, "fstat", side_effect=self.stat_file))

        self.opens = []
        self.node_inode = 27
        self.status = bytearray(64)
        self.status[:2] = b"\x81\x06"
        self.status[6] = 0x03
        pack_into("<H", self.status, 58, 18195)
        self.profile = bytearray((index * 17 + 173) % 256 for index in range(241))
        self.profile[0], self.profile[54] = 0x90, 0x53
        self.profile[41:51] = bytes((84, 86, 89, 91, 92, 93, 94, 96, 96, 96))
        self.profile[231] = self.profile[234] = 0
        self.get_count = 241
        self.gets = 0
        self.writes = []
        self.emulate_write = True
        self.unstable = False
        self.corrupt_readback = False
        self.incomplete_write = None

        self.enrollment = lighting.enrollment_path()
        self.backups = self.enrollment.with_name("gts-lighting-backups")
        self.enrollment.parent.mkdir()
        self.enrollment.write_text(lighting.profile_signature(self.profile) + "\n", encoding="ascii")
        self.enrollment.chmod(0o600)

    def open_file(self, path, flags, *args, **kwargs):
        if path == PROFILE.raw_path:
            self.opens.append(flags & os.O_ACCMODE)
            return RAW_FD
        return self.real_open(path, flags, *args, **kwargs)

    def close_file(self, fd):
        if fd != RAW_FD:
            self.real_close(fd)

    def stat_file(self, fd):
        if fd == RAW_FD:
            return SimpleNamespace(st_dev=1, st_ino=self.node_inode, st_rdev=2)
        return self.real_fstat(fd)

    def base_ioctl(self, fd, request, data, mutate=None):
        self.assertEqual(fd, RAW_FD)
        if request == 0x80084803:
            return pack("=Ihh", *HID_USB_ALPHA)
        self.assertEqual(request, 0xC0404807)
        self.assertTrue(mutate)
        data[:] = self.status
        return len(data)

    def lighting_ioctl(self, fd, request, data, mutate):
        self.assertEqual(fd, RAW_FD)
        self.assertTrue(mutate)
        if request == 0xC0F14807:
            self.assertEqual(data, b"\x90" + bytes(240))
            data[:] = self.profile
            self.gets += 1
            if self.unstable and self.gets % 2 == 0:
                data[80] ^= 1
            if self.corrupt_readback and self.writes:
                data[240] ^= 1
            return self.get_count
        self.assertEqual(request, 0xC03E4806)
        self.assertEqual(len(data), 62)
        self.writes.append(bytes(data))
        if len(self.writes) == self.incomplete_write:
            return 61
        if self.emulate_write and data[1] == 3:
            self.profile[1:] = b"".join(packet[2:] for packet in self.writes[-4:])
        return len(data)

    def palette_capture(self, *, version=1):
        stages = tuple(self.profile[41:50])
        self.palette = RpmPalette(
            (10, 9, 8, 7, 6, 5, 4, 3, 3),
            (4, 4, 4, 3, 3, 3, 1, 1, 1),
            (5, 4, 4, 3, 3, 3, 1, 1, 1), True, 96,
        )
        self.profile[81:171] = render_matrix(self.palette, stages)
        sign = lighting.profile_signature if version == 1 else lighting._extended_signature
        self.enrollment.write_text(sign(self.profile) + "\n", encoding="ascii")
        active = bytes(self.profile)
        inactive = active[:81] + render_matrix(replace(self.palette, enabled=False), stages) + active[171:]
        return active, inactive

    def enroll_test_buttons(self):
        for name, offset in lighting._BUTTON_OFFSETS.items():
            if name != "B4":
                self.profile[offset] = 0x80
        self.enrollment.write_text(lighting.profile_signature(self.profile) + "\n", encoding="ascii")

    def test_button_assignments_decode_the_seven_captured_slots(self):
        self.profile[51:58] = bytes.fromhex("32 12 65 53 41 20 50")
        self.enrollment.write_text(lighting.profile_signature(self.profile) + "\n", encoding="ascii")
        snapshot = lighting.read_lighting()
        settings = dict(zip(lighting.BUTTON_CHOICES, snapshot.buttons))
        self.assertEqual({name: (setting.color, setting.effect) for name, setting in settings.items()}, {
            "B1": ("Yellow", "Traction Control"),
            "B2": ("Red", "Traction Control"),
            "B3": ("Cyan", "Flag"),
            "B4": ("Blue", "Pit Limiter"),
            "B5": ("Green", "ABS"),
            "B6": ("Orange", "Static"),
            "B7": ("Blue", "Static"),
        })

    def test_additional_buttons_migrate_legacy_and_extended_enrollments_on_edit(self):
        for version in (1, 2):
            with self.subTest(version=version):
                self.profile[54] = 0x53
                self.enroll_test_buttons()
                if version == 2:
                    self.enrollment.write_text(lighting._extended_signature(self.profile) + "\n", encoding="ascii")
                before = bytes(self.profile)
                original = self.enrollment.read_bytes()
                snapshot = lighting.read_lighting()
                self.assertEqual(len(snapshot.buttons), 7)
                self.assertEqual(self.enrollment.read_bytes(), original)
                static = lighting.ButtonLighting("White", "Static")
                lighting.apply_lighting(snapshot, buttons={"B1": static})
                self.assertEqual(self.enrollment.read_bytes(), original)

                edits = {
                    name: lighting.ButtonLighting("Cyan", effect)
                    for name, effect in zip(lighting.BUTTON_CHOICES, (*lighting.EFFECT_CHOICES, "Flag"))
                }
                after = lighting.apply_lighting(snapshot, buttons=edits)
                self.assertEqual(after.buttons, tuple(edits.values()))
                self.assertEqual(lighting.read_lighting(), after)
                self.assertRegex(self.enrollment.read_bytes(), rb"^v4 [0-9a-f]{64}\n$")
                expected = bytearray(before)
                for name, effect in zip(lighting.BUTTON_CHOICES, (0, 1, 2, 3, 4, 5, 5)):
                    expected[lighting._BUTTON_OFFSETS[name]] = 0x60 | effect
                self.assertEqual(self.profile, expected)
                self.profile[lighting._BUTTON_OFFSETS["B1"]] = 0x66
                with self.assertRaisesRegex(ValueError, "B1 lighting effect assignment"):
                    lighting.read_lighting()
                self.profile[:] = expected
                self.profile[240] ^= 1
                with self.assertRaisesRegex(ValueError, "does not match the local enrollment"):
                    lighting.read_lighting()
                self.profile[:] = expected
                self.assertEqual(lighting.apply_color(after, "Red").color, "Red")

    def test_additional_button_migration_rejects_untrusted_report(self):
        self.enroll_test_buttons()
        original = self.enrollment.read_bytes()
        snapshot = lighting.read_lighting()
        self.profile[lighting._BUTTON_OFFSETS["B1"]] = 0x81
        with self.assertRaisesRegex(ValueError, "does not match the local enrollment"):
            lighting.read_lighting()
        with self.assertRaisesRegex(ValueError, "profile changed"):
            lighting.apply_lighting(snapshot, buttons={"B1": lighting.ButtonLighting("Green", "Static")})
        self.assertEqual(self.enrollment.read_bytes(), original)
        self.assertEqual(self.writes, [])

    def test_additional_button_edit_preserves_palette_journal(self):
        self.enroll_test_buttons()
        active, inactive = self.palette_capture()
        snapshot = lighting.enroll_rpm_palette(active, inactive)
        normal = (7,) + snapshot.rpm_colors[1:]
        setting = lighting.ButtonLighting("Green", "ABS")

        def interrupted(fd, profile, expected):
            self.assertTrue(self.enrollment.read_bytes().startswith(b"v4 {"))
            journal = lighting._enrolled_signature()
            self.assertEqual(journal.match(active).palette.normal, snapshot.rpm_colors)
            self.assertEqual(journal.match(expected).palette.normal, normal)
            self.profile[:] = expected
            raise OSError("Interrupted write")

        with patch.object(lighting, "_send_profile", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "Interrupted write"):
                lighting.apply_lighting(snapshot, buttons={"B1": setting}, rpm_colors=normal)
        updated = lighting.read_lighting()
        self.assertEqual(updated.buttons[lighting.BUTTON_CHOICES.index("B1")], setting)
        self.assertEqual(updated.rpm_colors, normal)
        self.assertEqual(updated.rpm_redline_colors, snapshot.rpm_redline_colors)
        self.profile[:] = active
        self.assertEqual(lighting.read_lighting(), snapshot)

    def test_rpm_palette_can_be_enrolled_after_an_additional_button_edit(self):
        self.enroll_test_buttons()
        self.palette_capture()
        setting = lighting.ButtonLighting("Red", "Pit Limiter")
        edited = lighting.apply_lighting(lighting.read_lighting(), buttons={"B1": setting})
        active = bytes(self.profile)
        disabled = render_matrix(replace(self.palette, enabled=False), edited.rpm_thresholds)
        inactive = active[:81] + disabled + active[171:]
        self.writes.clear()
        snapshot = lighting.enroll_rpm_palette(active, inactive)
        self.assertEqual(snapshot.buttons, edited.buttons)
        self.assertEqual(snapshot.rpm_colors, self.palette.normal)
        self.assertEqual(lighting.read_lighting(), snapshot)
        self.assertTrue(self.enrollment.read_bytes().startswith(b"v4 {"))
        self.assertEqual(self.writes, [])

    def test_enrolls_both_palettes_from_a_v1_or_v2_profile_without_device_write(self):
        for version in (1, 2):
            with self.subTest(version=version):
                active, inactive = self.palette_capture(version=version)
                snapshot = lighting.enroll_rpm_palette(active, inactive)
                self.assertEqual(snapshot.rpm_colors, self.palette.normal)
                self.assertEqual(snapshot.rpm_redline_colors, self.palette.redline)
                self.assertEqual((snapshot.rpm_redline_enabled, snapshot.rpm_redline), (True, 96))
                self.assertEqual(lighting.read_lighting(), snapshot)
                self.assertTrue(self.enrollment.read_bytes().startswith(b"v3 "))
                self.assertEqual(self.enrollment.stat().st_mode & 0o777, 0o600)
                with self.assertRaisesRegex(ValueError, "already enrolled"):
                    lighting.enroll_rpm_palette(active, inactive)
        self.assertEqual(self.writes, [])

    def test_enrollment_rejects_bad_pairs_and_authenticates_the_live_matrix(self):
        active, inactive = self.palette_capture(version=2)
        original = self.enrollment.read_bytes()
        corrupt_pair = inactive[:-1] + bytes((inactive[-1] ^ 1,))
        with self.assertRaisesRegex(ValueError, "outside the RPM matrix"):
            lighting.enroll_rpm_palette(active, corrupt_pair)
        with self.assertRaisesRegex(ValueError, "redline-off report"):
            lighting.enroll_rpm_palette(inactive, active)
        self.profile[41] = 81  # A permitted v2 edit, but it differs from the capture.
        with self.assertRaisesRegex(ValueError, "active capture does not match"):
            lighting.enroll_rpm_palette(active, inactive)
        self.profile[:] = active
        self.simpro.side_effect = ValueError("Close SimPro")
        with self.assertRaisesRegex(ValueError, "Close SimPro"):
            lighting.enroll_rpm_palette(active, inactive)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.enrollment.read_bytes(), original)

    def test_palette_edits_preserve_other_settings_and_stage_ties(self):
        active, inactive = self.palette_capture()
        snapshot = lighting.enroll_rpm_palette(active, inactive)
        normal = (7,) + snapshot.rpm_colors[1:]
        redline = (8,) + snapshot.rpm_redline_colors[1:]
        edited_stages = (81,) + snapshot.rpm_thresholds[1:-2] + (97, 97)
        for changes, message in (
            ({"rpm_redline_threshold": 94}, "at or above"),
            ({"rpm_thresholds": snapshot.rpm_thresholds[:-1] + (97,), "rpm_redline_threshold": 97}, "order and ties"),
            ({"rpm_redline_colors": (0,) * 9}, "nine supported"),
            ({"rpm_redline_enabled": 1}, "enabled"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                lighting.apply_lighting(snapshot, **changes)
        self.assertEqual(self.writes, [])

        snapshot = lighting.apply_lighting(
            snapshot, rpm_colors=normal, rpm_redline_colors=redline, rpm_thresholds=edited_stages,
            rpm_redline_threshold=98, effect="DRS", brightness=40,
        )
        expected = bytearray(active)
        expected[41:51] = bytes(edited_stages + (98,))
        expected[54] = 0x54
        expected[81:171] = render_matrix(replace(self.palette, normal=normal, redline=redline, threshold=98), edited_stages)
        expected[231] = expected[234] = 40
        self.assertEqual(self.profile, expected)
        self.assertEqual(lighting.read_lighting(), snapshot)
        self.assertEqual((snapshot.rpm_colors, snapshot.rpm_redline_colors, snapshot.rpm_redline), (normal, redline, 98))

        self.profile[240] ^= 1
        with self.assertRaisesRegex(ValueError, "does not match"):
            lighting.read_lighting()

    def test_journal_precedes_device_and_refuses_a_partially_written_matrix(self):
        active, inactive = self.palette_capture()
        snapshot = lighting.enroll_rpm_palette(active, inactive)
        original = self.enrollment.read_bytes()

        def interrupted(fd, profile, expected):
            journal_data = self.enrollment.read_bytes()
            self.assertNotEqual(journal_data, original)
            journal = lighting._enrolled_signature()
            self.assertEqual(len(journal.states), 2)
            self.assertEqual(journal.match(active).palette, self.palette)
            self.assertFalse(journal.match(expected).palette.enabled)
            self.interrupted_target = expected
            self.profile[61:121] = expected[61:121]  # Only profile part 1 reached the wheel.
            raise OSError("Interrupted write")

        with patch.object(lighting, "_send_profile", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "Interrupted write"):
                lighting.apply_lighting(snapshot, rpm_redline_enabled=False)
        with self.assertRaisesRegex(ValueError, "does not match"):
            lighting.read_lighting()
        self.profile[:] = active
        self.assertEqual(lighting.read_lighting(), snapshot)
        self.profile[:] = self.interrupted_target
        self.assertFalse(lighting.read_lighting().rpm_redline_enabled)

    def test_button_and_brightness_edits_preserve_a_changed_live_rpm_palette(self):
        self.enroll_test_buttons()
        active, inactive = self.palette_capture()
        enrolled = lighting.enroll_rpm_palette(active, inactive)
        new_palette = replace(self.palette, normal=(7,) + self.palette.normal[1:])
        self.profile[81:171] = render_matrix(new_palette, enrolled.rpm_thresholds)
        baseline = bytes(self.profile)
        snapshot = lighting.read_lighting()
        self.assertTrue(snapshot.rpm_enrollment_mismatch)
        self.assertIsNone(snapshot.rpm_colors)
        with self.assertRaisesRegex(ValueError, "RPM thresholds"):
            lighting.apply_lighting(snapshot, rpm_thresholds=enrolled.rpm_thresholds)
        with self.assertRaisesRegex(ValueError, "RPM colors"):
            lighting.apply_lighting(snapshot, rpm_colors=new_palette.normal)
        self.assertEqual(self.writes, [])

        updated = lighting.apply_lighting(
            snapshot, buttons={"B1": lighting.ButtonLighting("Green", "ABS")}, brightness=40,
        )
        expected = bytearray(baseline)
        expected[51], expected[231], expected[234] = 0x41, 40, 40
        self.assertEqual(self.profile, expected)
        self.assertTrue(updated.rpm_enrollment_mismatch)
        self.assertEqual(lighting.read_lighting(), updated)
        with self.assertRaisesRegex(ValueError, "does not match"):
            lighting._snapshot(RAW_FD, updated._profile, bytes(expected), lighting._enrolled_signature())

    def test_different_preset_with_verified_gts_layout_preserves_unedited_bytes(self):
        self.enroll_test_buttons()
        active, inactive = self.palette_capture()
        lighting.enroll_rpm_palette(active, inactive)
        digest = sha256(b"".join(active[region] for region in lighting._GTS_LAYOUT_REGIONS)).hexdigest()
        original_enrollment = self.enrollment.read_bytes()
        self.profile[74] ^= 1
        self.profile[180] ^= 1
        before = bytes(self.profile)
        with patch.object(lighting, "_GTS_LAYOUT_FINGERPRINT", digest):
            snapshot = lighting.read_lighting()
            self.assertTrue(snapshot.compatible_preset)
            self.assertFalse(snapshot.rpm_enrollment_mismatch)
            self.assertEqual(snapshot.rpm_colors, self.palette.normal)

            button = lighting.ButtonLighting("Blue", "ABS")
            snapshot = lighting.apply_lighting(snapshot, buttons={"B1": button}, brightness=40)
            expected = bytearray(before)
            expected[51], expected[231], expected[234] = 0x51, 40, 40
            self.assertEqual(self.profile, expected)
            self.assertEqual(self.enrollment.read_bytes(), original_enrollment)

            snapshot = lighting.apply_lighting(snapshot, rpm_redline_threshold=98)
            edited_palette = replace(self.palette, threshold=98)
            expected[50] = 98
            expected[81:171] = render_matrix(edited_palette, snapshot.rpm_thresholds)
            self.assertEqual(self.profile, expected)
            self.assertEqual(lighting.read_lighting(), snapshot)

            self.profile[240] ^= 1
            with self.assertRaisesRegex(ValueError, "does not match"):
                lighting.read_lighting()

    def test_compatible_preset_requires_all_button_values_and_matching_brightness(self):
        self.enroll_test_buttons()
        active, inactive = self.palette_capture()
        lighting.enroll_rpm_palette(active, inactive)
        digest = sha256(b"".join(active[region] for region in lighting._GTS_LAYOUT_REGIONS)).hexdigest()
        with patch.object(lighting, "_GTS_LAYOUT_FINGERPRINT", digest):
            self.profile[74] ^= 1
            self.profile[234] += 1
            with self.assertRaisesRegex(ValueError, "Unsupported GTS brightness"):
                lighting.read_lighting()
            self.profile[234] = self.profile[231]
            self.profile[51] = 0
            with self.assertRaisesRegex(ValueError, "Unsupported GTS B1"):
                lighting.read_lighting()
        self.assertEqual(self.writes, [])

    def test_masked_palette_edits_persist_without_writing_identical_hardware(self):
        active, inactive = self.palette_capture()
        snapshot = lighting.enroll_rpm_palette(active, inactive)
        normal = self.palette.normal[:-1] + (7,)
        changed = lighting.apply_lighting(snapshot, rpm_colors=normal)
        self.assertEqual(changed.rpm_colors, normal)
        self.assertEqual(lighting.read_lighting(), changed)
        self.assertEqual(self.writes, [])
        self.assertFalse(self.backups.exists())
        lighting.apply_lighting(changed, rpm_redline_enabled=False)
        self.assertEqual(self.profile[161:164], bytes((0x75,)) * 3)

    def test_disabled_palette_edits_persist_without_writing_identical_hardware(self):
        active, inactive = self.palette_capture()
        snapshot = lighting.enroll_rpm_palette(active, inactive)
        disabled = lighting.apply_lighting(snapshot, rpm_redline_enabled=False)
        self.writes.clear()
        redline = (9,) + self.palette.redline[1:]
        changed = lighting.apply_lighting(disabled, rpm_redline_colors=redline)
        self.assertEqual(changed.rpm_redline_colors, redline)
        self.assertEqual(lighting.read_lighting(), changed)
        self.assertEqual(self.writes, [])
        with self.assertRaisesRegex(ValueError, "profile changed"):
            lighting.apply_lighting(disabled, rpm_redline_enabled=True)
        lighting.apply_lighting(changed, rpm_redline_enabled=True)
        self.assertEqual(self.profile[81:84], bytes((0x9D,)) * 3)

    def test_corrupt_or_oversized_palette_journals_fail_closed(self):
        active, inactive = self.palette_capture()
        lighting.enroll_rpm_palette(active, inactive)
        valid = self.enrollment.read_bytes()
        duplicate = json.loads(valid[3:])
        duplicate["states"] *= 2
        for data in (valid.rstrip(), b"v3 " + json.dumps(duplicate).encode("ascii") + b"\n",
                     b"v3 " + bytes(4096)):
            with self.subTest(size=len(data)):
                self.enrollment.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "invalid"):
                    lighting.read_lighting()
        self.assertEqual(self.writes, [])

    def test_signature_normalizes_only_the_color_nibble(self):
        original = lighting.profile_signature(self.profile)
        self.profile[54] = 0x13
        self.assertEqual(lighting.profile_signature(self.profile), original)
        self.profile[240] ^= 1
        self.assertNotEqual(lighting.profile_signature(self.profile), original)
        self.profile[54] = 0x14
        with self.assertRaisesRegex(ValueError, "trigger"):
            lighting.profile_signature(self.profile)

    def test_each_palette_choice_sends_and_reads_the_complete_profile(self):
        snapshot = lighting.read_lighting()
        self.assertEqual(snapshot.color, "Blue")
        self.assertEqual(self.opens, [os.O_RDONLY])
        self.assertEqual(self.gets, 2)
        self.assertEqual(self.writes, [])
        self.simpro.assert_not_called()

        palette = (
            ("Red", 0x13), ("Orange", 0x23), ("Yellow", 0x33),
            ("Green", 0x43), ("Blue", 0x53), ("Cyan", 0x63),
            ("Purple", 0x73), ("White", 0x83), ("Off", 0x93),
        )
        for color, value in palette:
            with self.subTest(color=color):
                before = bytes(self.profile)
                expected = before[:54] + bytes((value,)) + before[55:]
                self.writes.clear()
                self.sleep.reset_mock()
                snapshot = lighting.apply_color(snapshot, color)
                self.assertEqual(snapshot.color, color)
                self.assertEqual(self.profile, expected)
                self.assertEqual(self.writes, [
                    bytes((0x91, index)) + expected[1 + index * 60:61 + index * 60]
                    for index in range(4)
                ] * 3)
                self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [0.023] * 11 + [0.05])
                self.assertEqual(lighting.read_lighting(), snapshot)
        self.assertEqual(self.opens, [os.O_RDONLY] + [os.O_RDWR, os.O_RDONLY] * len(palette))

    def test_same_color_and_invalid_color_do_not_write(self):
        snapshot = lighting.read_lighting()
        self.assertEqual(lighting.apply_color(snapshot, "Blue"), snapshot)
        with self.assertRaisesRegex(ValueError, "Select a supported GTS B4 effect color"):
            lighting.apply_color(snapshot, "Pink")
        self.assertEqual(self.opens, [os.O_RDONLY, os.O_RDONLY])
        self.assertEqual(self.writes, [])
        self.assertFalse(self.backups.exists())

    def test_full_private_backup_exists_before_sending_each_changed_report(self):
        snapshot = lighting.read_lighting()
        old_backups = set()
        for color in ("Red", "White"):
            before = bytes(self.profile)
            send_profile = lighting._send_profile

            def check_backup_then_send(*args):
                backups = set(self.backups.glob("*.bin")) - old_backups
                self.assertEqual(len(backups), 1)
                backup = backups.pop()
                self.assertEqual(backup.read_bytes(), before)
                self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
                self.assertEqual(self.backups.stat().st_mode & 0o777, 0o700)
                old_backups.add(backup)
                send_profile(*args)

            with patch.object(lighting, "_send_profile", side_effect=check_backup_then_send):
                snapshot = lighting.apply_color(snapshot, color)
        self.assertEqual(set(self.backups.iterdir()), old_backups)

    def test_backup_failure_cancels_write_and_enrollment_migration(self):
        snapshot = lighting.read_lighting()
        original = self.enrollment.read_bytes()
        with patch.object(os, "fsync", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "Could not save .* backup.*apply was canceled.*disk full"):
                lighting.apply_lighting(snapshot, brightness=10)
        self.assertEqual(self.enrollment.read_bytes(), original)
        self.assertEqual(self.writes, [])
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_backup_directory_must_be_private(self):
        snapshot = lighting.read_lighting()
        self.backups.mkdir(mode=0o755)
        with self.assertRaisesRegex(OSError, "GTS lighting backup directory must be private"):
            lighting.apply_color(snapshot, "Red")
        self.assertEqual(list(self.backups.iterdir()), [])
        self.assertEqual(self.writes, [])

    def test_report_changed_while_saving_backup_cancels_write(self):
        snapshot = lighting.read_lighting()
        before = bytes(self.profile)
        save_backup = lighting.save_gts_report_backup

        def save_backup_then_change_report(*args):
            backup = save_backup(*args)
            self.profile[54] = 0x23
            return backup

        with patch.object(lighting, "save_gts_report_backup", side_effect=save_backup_then_change_report):
            with self.assertRaisesRegex(OSError, "profile changed while saving the backup"):
                lighting.apply_color(snapshot, "Red")
        self.assertEqual(self.writes, [])
        backup, = self.backups.iterdir()
        self.assertEqual(backup.read_bytes(), before)

    def test_nondefault_base_smoothness_allows_lighting_on_verified_usb_revision(self):
        self.status[6] = 2
        snapshot = lighting.read_lighting()
        self.assertEqual(lighting.apply_color(snapshot, "Red").color, "Red")
        self.assertEqual(len(self.writes), 12)
        self.assertEqual(self.status[6], 2)

        self.selected.return_value = replace(PROFILE, usb_revision="0211")
        with self.assertRaisesRegex(ValueError, "verified Alpha Ultimate firmware"):
            lighting.read_lighting()

    def test_requires_enrolled_private_fingerprint_and_known_color(self):
        self.enrollment.chmod(0o640)
        with self.assertRaisesRegex(ValueError, "private regular file"):
            lighting.read_lighting()
        self.enrollment.chmod(0o600)
        self.profile[54] = 0xA3
        with self.assertRaisesRegex(ValueError, "Unsupported GTS B4 effect color"):
            lighting.read_lighting()
        self.profile[95] ^= 1
        with self.assertRaisesRegex(ValueError, "does not match"):
            lighting.read_lighting()
        self.enrollment.write_text("malformed\n", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "invalid fingerprint"):
            lighting.read_lighting()
        self.enrollment.unlink()
        with self.assertRaisesRegex(ValueError, "requires a local profile enrollment"):
            lighting.read_lighting()
        self.assertEqual(self.writes, [])

    def test_short_or_unstable_profile_never_writes(self):
        snapshot = lighting.read_lighting()
        self.get_count = 240
        with self.assertRaisesRegex(OSError, "Incomplete or unexpected"):
            lighting.apply_color(snapshot, "Red")
        self.get_count = 241
        self.unstable = True
        with self.assertRaisesRegex(OSError, "profile is changing"):
            lighting.apply_color(snapshot, "Red")
        self.assertEqual(self.writes, [])

    def test_firmware_device_report_and_enrollment_are_rechecked(self):
        snapshot = lighting.read_lighting()
        pack_into("<H", self.status, 58, 18196)
        with self.assertRaisesRegex(ValueError, "verified Alpha Ultimate firmware"):
            lighting.apply_color(snapshot, "Red")
        pack_into("<H", self.status, 58, 18195)
        self.selected.return_value = replace(PROFILE, usb_inode=456)
        with self.assertRaisesRegex(ValueError, "selected wheel or GTS lighting profile changed"):
            lighting.apply_color(snapshot, "Red")
        self.selected.return_value = PROFILE
        self.node_inode += 1
        with self.assertRaisesRegex(ValueError, "selected wheel or GTS lighting profile changed"):
            lighting.apply_color(snapshot, "Red")
        self.node_inode -= 1
        self.profile[54] = 0x13
        with self.assertRaisesRegex(ValueError, "selected wheel or GTS lighting profile changed"):
            lighting.apply_color(snapshot, "Red")
        self.profile[54] = 0x53
        self.enrollment.write_text("0" * 64 + "\n", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "does not match"):
            lighting.apply_color(snapshot, "Red")
        self.assertEqual(self.writes, [])

    def test_bridge_lock_blocks_read_and_simpro_blocks_write(self):
        snapshot = lighting.read_lighting()
        with reserve_wheel_access():
            with self.assertRaisesRegex(OSError, "already owns the wheel"):
                lighting.read_lighting()
            with self.assertRaisesRegex(OSError, "already owns the wheel"):
                lighting.apply_color(snapshot, "Red")
        self.simpro.side_effect = ValueError("Close SimPro completely")
        with self.assertRaisesRegex(OSError, "Close SimPro completely"):
            lighting.apply_color(snapshot, "Red")
        self.assertEqual(self.writes, [])

    def test_short_write_stops_without_sending_later_parts_or_retrying(self):
        snapshot = lighting.read_lighting()
        before = bytes(self.profile)
        self.incomplete_write = 3
        with self.assertRaisesRegex(OSError, "Incomplete GTS lighting write.*Read GTS lighting again") as raised:
            lighting.apply_color(snapshot, "Red")
        self.assertEqual(len(self.writes), 3)
        backup, = self.backups.iterdir()
        self.assertIn(f"Before-change GTS lighting backup: {backup}", str(raised.exception))
        self.assertEqual(backup.read_bytes(), before)

    def test_readback_must_confirm_color_and_every_other_byte(self):
        snapshot = lighting.read_lighting()
        self.emulate_write = False
        with self.assertRaisesRegex(OSError, "did not confirm.*full lighting profile"):
            lighting.apply_color(snapshot, "Red")
        self.emulate_write = True
        self.corrupt_readback = True
        self.writes.clear()
        with self.assertRaisesRegex(OSError, "did not confirm.*full lighting profile"):
            lighting.apply_color(snapshot, "Red")
        self.assertEqual(len(self.writes), 12)

    def test_valid_legacy_profile_is_upgraded_only_before_an_expanded_edit(self):
        snapshot = lighting.read_lighting()
        self.assertEqual((snapshot.color, snapshot.effect, snapshot.brightness), ("Blue", "Pit Limiter", 0))
        self.assertEqual(snapshot.rpm_thresholds, (84, 86, 89, 91, 92, 93, 94, 96, 96))
        self.assertEqual(snapshot.rpm_redline, 96)
        legacy = self.enrollment.read_bytes()
        snapshot = lighting.apply_color(snapshot, "Yellow")
        self.assertEqual(self.enrollment.read_bytes(), legacy)
        self.writes.clear()
        before = bytes(self.profile)
        changed = (81,) + snapshot.rpm_thresholds[1:]
        snapshot = lighting.apply_lighting(snapshot, effect="DRS", brightness=10, rpm_thresholds=changed)
        upgraded = self.enrollment.read_bytes()
        self.assertRegex(upgraded, rb"^v2 [0-9a-f]{64}\n$")
        self.assertEqual(self.enrollment.stat().st_mode & 0o777, 0o600)
        self.assertEqual((snapshot.color, snapshot.effect, snapshot.brightness), ("Yellow", "DRS", 10))
        self.assertEqual(snapshot.rpm_thresholds, changed)
        expected = bytearray(before)
        expected[41], expected[54] = 81, 0x34
        expected[231] = expected[234] = 10
        self.assertEqual(self.profile, expected)
        self.assertEqual(self.writes, [
            bytes((0x91, index)) + expected[1 + index * 60:61 + index * 60]
            for index in range(4)
        ] * 3)
        snapshot = lighting.read_lighting()
        for effect, value in zip(lighting.EFFECT_CHOICES, range(6)):
            snapshot = lighting.apply_lighting(snapshot, effect=effect, color="Blue")
            self.assertEqual(self.profile[54], 0x50 | value)
            self.assertEqual(lighting.read_lighting(), snapshot)
        self.assertEqual(self.enrollment.read_bytes(), upgraded)

    def test_invalid_or_stale_changes_do_not_migrate_legacy_enrollment(self):
        snapshot = lighting.read_lighting()
        legacy = self.enrollment.read_bytes()
        for changes, error in (
            ({"brightness": 101}, "brightness"),
            ({"brightness": True}, "brightness"),
            ({"effect": "Unverified"}, "assignment"),
            ({"rpm_thresholds": (86,) + snapshot.rpm_thresholds[1:]}, "order and ties"),
            ({"rpm_thresholds": (87,) + snapshot.rpm_thresholds[1:]}, "order and ties"),
            ({"rpm_thresholds": snapshot.rpm_thresholds[:-1] + (97,)}, "order and ties"),
            ({"rpm_thresholds": snapshot.rpm_thresholds[:-1]}, "nine GTS RPM stage"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, error):
                lighting.apply_lighting(snapshot, **changes)
        self.profile[240] ^= 1
        with self.assertRaisesRegex(ValueError, "profile changed"):
            lighting.apply_lighting(snapshot, brightness=10)
        with self.assertRaisesRegex(ValueError, "does not match"):
            lighting.read_lighting()
        self.profile[240] ^= 1
        self.simpro.side_effect = ValueError("Close SimPro")
        with self.assertRaisesRegex(OSError, "Close SimPro"):
            lighting.apply_lighting(snapshot, brightness=10)
        self.assertEqual(self.enrollment.read_bytes(), legacy)
        self.assertEqual(self.writes, [])

    def test_thresholds_may_move_a_tie_below_redline_together(self):
        self.profile[41] = self.profile[42]
        self.enrollment.write_text(lighting.profile_signature(self.profile) + "\n", encoding="ascii")
        snapshot = lighting.read_lighting()
        new_stages = (85, 85) + snapshot.rpm_thresholds[2:]
        self.assertEqual(lighting.apply_lighting(snapshot, rpm_thresholds=new_stages).rpm_thresholds, new_stages)
        self.assertEqual(lighting.read_lighting().rpm_thresholds, new_stages)

    def test_upgraded_profile_guards_unedited_bytes_and_rejects_invalid_fields(self):
        snapshot = lighting.apply_lighting(lighting.read_lighting(), brightness=10)
        enrolled = bytes(self.profile)
        for changes, error in (
            ({234: 20}, "Unsupported GTS brightness"),
            ({231: 101, 234: 101}, "Unsupported GTS brightness"),
            ({54: 0x56}, "Unsupported GTS B4 lighting effect assignment"),
            ({50: 97}, "does not match"),
            ({41: 86}, "does not match"),
            ({240: enrolled[240] ^ 1}, "does not match"),
            ({90: enrolled[90] ^ 1}, "does not match"),
        ):
            with self.subTest(changes=changes):
                self.profile[:] = enrolled
                for offset, value in changes.items():
                    self.profile[offset] = value
                with self.assertRaisesRegex(ValueError, error):
                    lighting.read_lighting()
        self.profile[:] = enrolled
        self.assertEqual(lighting.read_lighting(), snapshot)

    def test_partial_expanded_write_requires_fresh_read(self):
        snapshot = lighting.read_lighting()
        self.incomplete_write = 5
        with self.assertRaisesRegex(OSError, "Incomplete GTS lighting write.*Read GTS lighting again"):
            lighting.apply_lighting(snapshot, brightness=10)
        self.assertEqual(len(self.writes), 5)
        with self.assertRaisesRegex(ValueError, "profile changed"):
            lighting.apply_lighting(snapshot, brightness=20)
        self.assertEqual(lighting.read_lighting().brightness, 10)


class SimProListenerTest(unittest.TestCase):
    def test_only_tcp_listeners_that_include_loopback_block_known_ports(self):
        header = "  sl  local_address rem_address st\n"
        for address, port, state, blocked in (
            ("0100007F", 4010, "0A", True),
            ("00000000", 56789, "0A", True),
            ("00000000000000000000000001000000", 4010, "0A", True),
            ("0000000000000000FFFF00000100007F", 56789, "0A", True),
            ("00000000000000000000000000000000", 4010, "0A", True),
            ("0100A8C0", 4010, "0A", False),
            ("0100007F", 4011, "0A", False),
            ("0100007F", 4010, "06", False),
        ):
            row = f"0: {address}:{port:04X} {address}:0000 {state}\n"
            table = "tcp" if len(address) == 8 else "tcp6"

            def connections(path, **_):
                return StringIO(header + (row if path.name == table else ""))

            with self.subTest(address=address, port=port, state=state), patch.object(Path, "open", connections):
                if blocked:
                    with self.assertRaisesRegex(ValueError, "Close SimPro completely"):
                        lighting._check_simpro_closed()
                else:
                    lighting._check_simpro_closed()


if __name__ == "__main__":
    unittest.main()
