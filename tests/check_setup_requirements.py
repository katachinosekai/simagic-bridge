#!/usr/bin/env python3
"""Exercise the non-invasive setup checks with synthetic Linux device metadata."""

from contextlib import ExitStack
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

import alpha_profile as alpha
import setup_requirements as setup


class SetupChecks(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.usb = self.root / "sys/bus/usb/devices"
        self.input = self.root / "sys/class/input"
        self.dev = self.root / "dev"
        self.bwrap = self.root / "bwrap"
        self.uinput = self.dev / "uinput"
        for path in (self.usb, self.input, self.dev / "input"):
            path.mkdir(parents=True)
        self.bwrap.touch()
        self.nodes = {}
        self.node(self.uinput, 10, 223)
        self.denied = set()
        self.access = stack.enter_context(
            patch.object(setup.os, "access", side_effect=lambda path, mode: (path, mode) not in self.denied))
        self.imports = stack.enter_context(patch.object(setup, "import_module"))
        stack.enter_context(patch.object(setup, "BUBBLEWRAP", self.bwrap))
        stack.enter_context(patch.multiple(alpha, USB_DEVICES=self.usb, INPUT_CLASS=self.input, DEVICES=self.dev))
        self.check_event_node = stack.enter_context(patch.object(alpha, "_check_event_node"))
        real_stat = Path.stat
        real_lstat = Path.lstat

        def device_stat(path, **kwargs):
            if path in self.nodes:
                return self.nodes[path]
            return real_stat(path, **kwargs)

        stack.enter_context(patch.object(Path, "stat", device_stat))
        stack.enter_context(patch.object(
            Path, "lstat", lambda path: self.nodes[path] if path in self.nodes else real_lstat(path)))

    def node(self, path, major, minor):
        self.nodes[path] = SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(major, minor))

    def wheel(self, index, model="Alpha Mini"):
        usb = self.usb / f"2-{index}"
        hid = usb / f"0003:0483:0522.{index:04x}"
        raw = hid / f"hidraw/hidraw{index}"
        event = hid / f"input/input{index}/event{index}"
        raw.mkdir(parents=True)
        event.mkdir(parents=True)
        (event.parent / "capabilities").mkdir()
        for file, data in (
            (usb / "idVendor", "0483"),
            (usb / "idProduct", "0522"),
            (usb / "product", f"SIMAGIC {model}"),
            (event.parent / "name", f"SIMAGIC SIMAGIC {model}"),
            (event.parent / "capabilities/abs", "3 3007f"),
            (event / "dev", f"13:{index + 64}"),
            (raw / "dev", f"240:{index}"),
        ):
            file.write_text(data + "\n")
        (self.input / event.name).symlink_to(event)
        event_path, raw_path = self.dev / "input" / event.name, self.dev / raw.name
        self.node(event_path, 13, index + 64)
        self.node(raw_path, 240, index)
        return event_path, raw_path

    def test_ready_checks_metadata_and_access_without_opening_any_device(self):
        event, raw = self.wheel(1)
        with patch.object(os, "open", side_effect=AssertionError("setup must not open devices")):
            self.assertEqual(setup.check_requirements(), setup.SetupStatus())
        self.check_event_node.assert_not_called()
        self.access.assert_has_calls([
            call(self.bwrap, os.X_OK), call(event, os.R_OK), call(raw, os.R_OK | os.W_OK),
            call(self.uinput, os.R_OK | os.W_OK),
        ])

    def test_missing_imports_and_executable_are_detected_independently_of_permissions(self):
        def missing_modules(name):
            if name == "PySide6.QtWidgets":
                raise ImportError("QtWidgets unavailable")
            if name == "evdev._input":
                raise OSError("input extension cannot be loaded")

        self.imports.side_effect = missing_modules
        self.bwrap.unlink()
        event, _ = self.wheel(1)
        self.denied.add((event, os.R_OK))
        status = setup.check_requirements()
        self.assertEqual(status, setup.SetupStatus(("pyside6", "evdev", "bubblewrap"), ("wheel",)))
        self.imports.assert_has_calls([call("PySide6.QtWidgets"), call("evdev"), call("evdev._input")])

    def test_write_access_is_required_for_hidraw_and_uinput(self):
        _, raw = self.wheel(1)
        self.denied.update((node, os.R_OK | os.W_OK) for node in (raw, self.uinput))
        self.assertEqual(setup.check_requirements(), setup.SetupStatus(permissions=("wheel", "uinput")))

    def test_connection_ignores_other_devices_and_tracks_supported_device_access(self):
        self.assertEqual(setup.wheel_connection(), setup.WheelConnection(()))
        self.wheel(1, "Alpha EVO")
        self.assertEqual(setup.wheel_connection(), setup.WheelConnection(()))
        _, raw = self.wheel(2, "Alpha")
        with patch.object(os, "open", side_effect=AssertionError("monitor must not open devices")):
            present = setup.wheel_connection()
            self.assertEqual(len(present.devices), 1)
            self.assertEqual(present.permissions, ())
            self.denied.add((raw, os.R_OK | os.W_OK))
            limited = setup.wheel_connection()
            self.assertEqual(limited.devices, present.devices)
            self.assertEqual(limited.permissions, ("wheel",))
        self.imports.assert_not_called()

    def test_bubblewrap_must_be_executable(self):
        self.wheel(1)
        self.denied.add((self.bwrap, os.X_OK))
        self.assertEqual(setup.check_requirements(), setup.SetupStatus(missing=("bubblewrap",)))

    def test_unsupported_or_ambiguous_wheels_do_not_prompt_for_permissions(self):
        self.wheel(1, "Alpha EVO")
        unsupported = setup.check_requirements()
        self.assertEqual(unsupported.permissions, ())
        self.assertIn("Connect an original SIMAGIC Alpha", unsupported.notices[0])
        self.wheel(2, "Alpha")
        self.wheel(3, "Alpha Ultimate")
        self.access.reset_mock()
        ambiguous = setup.check_requirements()
        self.assertEqual(ambiguous.permissions, ())
        self.assertIn("Multiple supported SIMAGIC wheelbases", ambiguous.notices[0])
        self.assertEqual(self.access.call_args_list, [
            call(self.bwrap, os.X_OK), call(self.uinput, os.R_OK | os.W_OK),
        ])

    def test_absent_or_replaced_nodes_are_reported_separately_from_permissions(self):
        event, raw = self.wheel(1)
        self.node(event, 13, 90)
        del self.nodes[raw]
        del self.nodes[self.uinput]
        status = setup.check_requirements()
        self.assertEqual(status.missing, ())
        self.assertEqual(status.permissions, ())
        self.assertIn("steering input device node could not be verified", status.notices[0])
        self.assertIn("hidraw device node", status.notices[1])
        self.assertIn("/dev/uinput is unavailable", status.notices[2])
        self.access.assert_called_once_with(self.bwrap, os.X_OK)


if __name__ == "__main__":
    unittest.main()
