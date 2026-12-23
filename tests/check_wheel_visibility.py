"""Check mount construction with a fake USB and input topology."""

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import wheel_visibility as visibility


class WheelVisibilityTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.usb = self.root / "sys/bus/usb/devices"
        self.usb.mkdir(parents=True)
        self.dev = self.root / "dev"
        self.bwrap = self.root / "bwrap"
        self.bwrap.touch(mode=0o700)
        paths = patch.multiple(visibility, BUBBLEWRAP=self.bwrap, DEVICES=self.dev)
        paths.start()
        self.addCleanup(paths.stop)
        self.wheel = self.add_usb("1-1", "0483", "0522", "SIMAGIC Alpha Mini")
        self.interface = self.wheel / "1-1:1.0/0003:0483:0522.0018"
        self.profile = SimpleNamespace(
            usb_path=self.wheel, usb_inode=self.wheel.stat().st_ino,
            event_path=self.dev / "input/event7", raw_path=self.dev / "hidraw5")

    def add_usb(self, port, vendor, product, name):
        path = self.root / "sys/devices/usb1" / port
        path.mkdir(parents=True)
        for field, value in (("idVendor", vendor), ("idProduct", product), ("product", name)):
            (path / field).write_text(value + "\n")
        (self.usb / port).symlink_to(path, target_is_directory=True)
        return path

    def add_node(self, sysfs, name):
        sysfs.mkdir(parents=True, exist_ok=True)
        node = self.dev / name
        node.parent.mkdir(parents=True, exist_ok=True)
        node.symlink_to("/dev/null")
        info = node.stat()
        (sysfs / "uevent").write_text(
            f"MAJOR={os.major(info.st_rdev)}\nMINOR={os.minor(info.st_rdev)}\nDEVNAME={name}\n"
        )
        return node

    def add_wheel_nodes(self):
        return [
            self.add_node(self.wheel, "bus/usb/001/002"),
            self.add_node(self.interface / "hidraw/hidraw5", "hidraw5"),
            self.add_node(self.interface / "input/input7/event7", "input/event7"),
        ]

    def test_masks_only_physical_wheel_and_preserves_argv(self):
        nodes = self.add_wheel_nodes()
        nodes.append(self.add_node(self.interface / "input/input7/js3", "input/js3"))
        other = self.add_usb("1-2", "0483", "0522", "SIMAGIC Alpha Ultimate")
        self.add_node(other / "input/input8/event8", "input/event8")
        self.add_usb("1-3", "1234", "0522", "SIMAGIC Alpha Ultimate")
        self.add_usb("1-4", "0483", "1234", "SIMAGIC Alpha Ultimate")
        virtual = self.root / "sys/devices/virtual/input/input9/event9"
        self.add_node(virtual, "input/event9")
        command = ["game", "two words", "", "--", "$(literal)"]
        nested = self.wheel / "1-1.1"
        self.add_node(nested, "bus/usb/001/009")
        (nested / "idVendor").write_text("1234\n")
        (nested / "idProduct").write_text("5678\n")
        args = visibility.hidden_game_command(command, self.profile)
        mounts = [value for node in nodes for value in ("--ro-bind", "/dev/null", str(node))]
        self.assertEqual(
            args,
            [str(self.bwrap), "--bind", "/", "/", "--dev-bind", "/dev", "/dev",
             *mounts, "--", *command],
        )

    def test_accepts_a_wheel_without_legacy_joystick_node(self):
        self.add_wheel_nodes()
        self.assertEqual(visibility.hidden_game_command(["game"], self.profile).count("--ro-bind"), 3)

    def test_rejects_missing_wheel(self):
        self.wheel.rename(self.wheel.with_name("disconnected"))
        with self.assertRaisesRegex(ValueError, "Cannot discover the selected Alpha"):
            visibility.hidden_game_command(["game"], self.profile)

    def test_rejects_missing_node(self):
        self.add_node(self.wheel, "bus/usb/001/002")
        with self.assertRaisesRegex(ValueError, "missing Alpha input/event"):
            visibility.hidden_game_command(["game"], self.profile)

    def test_rejects_missing_selected_node_even_when_other_nodes_exist(self):
        self.add_wheel_nodes()
        self.profile.event_path = self.dev / "input/event8"
        self.add_node(self.add_usb("1-2", "0483", "0522", "SIMAGIC Alpha"),
                      "input/event8")
        with self.assertRaisesRegex(ValueError, "selected Alpha device nodes changed"):
            visibility.hidden_game_command(["game"], self.profile)

    def test_rejects_device_number_changes(self):
        self.add_wheel_nodes()
        uevent = self.interface / "input/input7/event7/uevent"
        uevent.write_text("MAJOR=13\nMINOR=7\nDEVNAME=input/event7\n")
        with self.assertRaisesRegex(ValueError, "device node changed during discovery"):
            visibility.hidden_game_command(["game"], self.profile)

    def test_rejects_wheel_reconnected_to_same_port_during_discovery(self):
        self.add_wheel_nodes()
        wheel_nodes = visibility._wheel_nodes

        def reconnect(wheel):
            nodes = wheel_nodes(wheel)
            (self.usb / "1-1").unlink()
            wheel.rename(wheel.with_name("disconnected"))
            self.add_usb("1-1", "0483", "0522", "SIMAGIC Alpha Mini")
            return nodes

        with patch.object(visibility, "_wheel_nodes", side_effect=reconnect):
            with self.assertRaisesRegex(ValueError, "changed during device discovery"):
                visibility.hidden_game_command(["game"], self.profile)

    def test_rejects_missing_bubblewrap(self):
        self.bwrap.unlink()
        with self.assertRaisesRegex(ValueError, "requires Bubblewrap"):
            visibility.hidden_game_command(["game"], self.profile)


if __name__ == "__main__":
    unittest.main()
