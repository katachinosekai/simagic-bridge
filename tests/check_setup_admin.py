"""Check setup action boundaries without elevation or system changes."""

from contextlib import redirect_stderr, redirect_stdout
import io
from itertools import chain, repeat
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import setup_admin as admin


class SetupAdminTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.rules = root / "etc" / "udev" / "rules.d"
        self.rules.mkdir(parents=True)
        self.dnf = root / "dnf"
        self.udevadm = root / "udevadm"
        for program in (self.dnf, self.udevadm):
            program.touch(mode=0o700)
        self.start_patch(patch.multiple(admin, DNF=self.dnf, UDEVADM=self.udevadm, _UDEVADM_FALLBACKS=(),
                                       RULES_DIRECTORY=self.rules))
        self.os_release = self.start_patch(patch.object(admin.platform, "freedesktop_os_release",
                                                        return_value={"ID": "nobara"}))
        self.child = self.start_patch(patch.object(admin.subprocess, "run"))
        self.stdout = self.start_patch(redirect_stdout(io.StringIO()))
        self.stderr = self.start_patch(redirect_stderr(io.StringIO()))

    def start_patch(self, patcher):
        result = patcher.__enter__()
        self.addCleanup(patcher.__exit__, None, None, None)
        return result

    def request(self, *arguments):
        # Mock the command's root check while letting the file checks use the test user.
        user = os.geteuid()
        with patch.object(admin.os, "geteuid", side_effect=chain((0,), repeat(user))):
            return admin.main(arguments)

    def test_preview_maps_only_requested_keys(self):
        self.assertEqual(admin.package_names(["bubblewrap", "pyside6"]), ("bubblewrap", "python3-pyside6"))
        self.os_release.return_value = {"ID": "fedora"}
        self.assertEqual(admin.package_names(["evdev"]), ("python3-evdev",))
        self.assertEqual(admin.package_names([]), ())
        for keys in (["--config"], ["evdev", "evdev"]):
            self.assertIsNone(admin.package_names(keys))
        self.child.assert_not_called()

    def test_unavailable_package_manager_blocks_installation(self):
        self.os_release.return_value = {"ID": "unknown", "ID_LIKE": "fedora"}
        self.assertEqual(self.request("packages", "evdev"), 1)
        self.os_release.return_value = {"ID": "fedora"}
        self.dnf.chmod(0o600)
        self.assertEqual(self.request("packages", "evdev"), 1)
        self.child.assert_not_called()

    def test_package_install_uses_fixed_argv_and_environment(self):
        self.assertEqual(self.request("packages", "pyside6", "evdev"), 0)
        self.child.assert_called_once_with(
            [str(self.dnf), "--assumeyes", "install", "python3-pyside6", "python3-evdev"],
            check=True, cwd="/", stdin=subprocess.DEVNULL,
            env={"HOME": "/root", "PATH": "/usr/sbin:/usr/bin", "LANG": "C.UTF-8"},
        )
        self.assertEqual(list(self.rules.iterdir()), [])

    def test_invalid_requests_and_unprivileged_calls_do_nothing(self):
        for arguments in ((), ("packages",), ("permissions", "wheel", "uinput", "wheel"),
                          ("permissions", "../99-custom.rules"), ("packages", "pyside6", "--config"),
                          ("install", "evdev"), ("packages", "wheel")):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.request(*arguments), 2)
        with patch.object(admin.os, "geteuid", return_value=1000):
            self.assertEqual(admin.main(["permissions", "wheel"]), 1)
        self.child.assert_not_called()
        self.assertEqual(list(self.rules.iterdir()), [])

    def test_each_permission_creates_only_its_own_rule(self):
        wheel, uinput = (self.rules / admin.RULES[key][0] for key in ("wheel", "uinput"))
        self.assertEqual(self.request("permissions", "wheel"), 0)
        self.assertFalse(uinput.exists())
        wheel_lines = wheel.read_text().splitlines()[1:]
        self.assertEqual(len(wheel_lines), 2)
        self.assertIn('SUBSYSTEM=="input", KERNEL=="event[0-9]*"', wheel_lines[0])
        self.assertIn('SUBSYSTEM=="hidraw", KERNEL=="hidraw[0-9]*"', wheel_lines[1])
        for line in wheel_lines:
            self.assertIn('ATTRS{idVendor}=="0483", ATTRS{idProduct}=="0522"', line)
            self.assertIn('ATTRS{product}==i"Alpha|Alpha Mini|Alpha Ultimate|', line)
            self.assertTrue(line.endswith('TAG+="uaccess"'))
        self.assertEqual(stat.S_IMODE(wheel.stat().st_mode), 0o644)
        self.assertEqual(self.child.call_args.args[0], [str(self.udevadm), "control", "--reload-rules"])
        self.assertIn("Reconnect", self.stdout.getvalue())

        original_inode = wheel.stat().st_ino
        self.assertEqual(self.request("permissions", "uinput"), 0)
        self.assertEqual(wheel.stat().st_ino, original_inode)
        self.assertEqual(uinput.read_text().splitlines()[1:],
                         ['SUBSYSTEM=="misc", KERNEL=="uinput", TAG+="uaccess"'])
        self.assertIn("Reboot", self.stdout.getvalue())
        self.assertEqual(set(self.rules.iterdir()), {wheel, uinput})

    def test_existing_different_rules_are_left_alone(self):
        wheel, uinput = (self.rules / admin.RULES[key][0] for key in ("wheel", "uinput"))
        uinput.write_text("# Existing policy\n")
        self.assertEqual(self.request("permissions", "wheel", "uinput"), 1)
        self.assertFalse(wheel.exists())
        self.assertEqual(uinput.read_text(), "# Existing policy\n")
        self.child.assert_not_called()

        wheel.symlink_to(uinput)
        self.assertEqual(self.request("permissions", "wheel"), 1)
        self.assertTrue(wheel.is_symlink())
        self.assertEqual(uinput.read_text(), "# Existing policy\n")
        self.child.assert_not_called()

    def test_local_install_creates_only_the_standard_local_directories(self):
        self.rules.rmdir()
        self.rules.parent.rmdir()
        self.os_release.return_value = {"ID": "cachyos"}
        self.assertEqual(self.request("permissions", "wheel", "uinput"), 0)
        self.assertEqual({rule.name for rule in self.rules.iterdir()}, {entry[0] for entry in admin.RULES.values()})
        self.assertFalse(self.rules.stat().st_mode & 0o022)
        self.assertFalse(self.rules.parent.stat().st_mode & 0o022)
        self.child.assert_called_once()

    def test_untrusted_rules_directory_stops_before_creating_files(self):
        self.rules.rmdir()
        writable = self.rules.parents[2] / "other"
        writable.mkdir()
        self.rules.symlink_to(writable, target_is_directory=True)
        self.assertEqual(self.request("permissions", "wheel"), 1)
        self.assertEqual(list(writable.iterdir()), [])
        self.rules.unlink()
        self.rules.mkdir()
        self.rules.parent.chmod(0o777)
        self.assertEqual(self.request("permissions", "uinput"), 1)
        self.assertEqual(list(self.rules.iterdir()), [])
        self.child.assert_not_called()

    def test_udevadm_uses_fixed_alternate_path_or_leaves_rules_unwritten(self):
        self.udevadm.unlink()
        self.assertEqual(self.request("permissions", "wheel"), 1)
        self.assertEqual(list(self.rules.iterdir()), [])
        self.child.assert_not_called()
        alternate = self.udevadm.with_name("udevadm-alternate")
        alternate.touch(mode=0o700)
        with patch.object(admin, "_UDEVADM_FALLBACKS", (alternate,)):
            self.assertEqual(self.request("permissions", "wheel"), 0)
        self.assertEqual(self.child.call_args.args[0], [str(alternate), "control", "--reload-rules"])

    def test_reload_retries_without_overwriting_the_installed_rule(self):
        wheel = self.rules / admin.RULES["wheel"][0]
        self.child.side_effect = subprocess.CalledProcessError(127, [str(self.udevadm)])
        self.assertEqual(self.request("permissions", "wheel"), 1)
        original_inode = wheel.stat().st_ino
        self.child.side_effect = None
        self.assertEqual(self.request("permissions", "wheel"), 0)
        self.assertEqual(wheel.stat().st_ino, original_inode)
        self.assertEqual(self.child.call_count, 2)


if __name__ == "__main__":
    unittest.main()
