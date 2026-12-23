"""Exercise the Steam lifecycle interface with a synthetic wheel."""

import errno
from fcntl import LOCK_EX, LOCK_NB, flock
import json
import os
from pathlib import Path
import re
import select
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from evdev import ecodes as e, ff

from bridge_state import (
    ForceMode, bridge_lock_held, process_start, ready_reusable_bridge, reserve_bridge,
    reserve_bridge_lock, runtime_dir,
)
from check_motor import SimulatedHid
from motor import Motor
import wheel_probe


PROBE = Path(__file__).resolve().parents[1] / "app" / "wheel_probe.py"


class ManagedProbeTest(unittest.TestCase):
    def test_managed_probe_rejects_a_write_end_for_lifetime_monitoring(self):
        ready_read, ready_write = os.pipe()
        lease_read, lease_write = os.pipe()
        try:
            child = subprocess.run(
                [sys.executable, str(PROBE), "--synthetic", "--timeout", "0",
                 "--ready-fd", str(ready_write), "--lifetime-fd", str(lease_write)],
                pass_fds=(ready_write, lease_write), capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(child.returncode, 2)
            self.assertIn("readable lifetime pipe", child.stderr)
        finally:
            for fd in (ready_read, ready_write, lease_read, lease_write):
                os.close(fd)

    def test_lost_supervisor_or_wheel_during_usb_write_prevents_new_pulse(self):
        for disconnect_wheel in (False, True):
            with self.subTest(disconnect_wheel=disconnect_wheel):
                fds = [*os.pipe(), *os.pipe(), *os.pipe()]
                source = Mock(fd=fds[0])
                virtual = Mock(fd=fds[2])
                virtual.read.return_value = ()
                hid = SimulatedHid()
                motor = Motor(hid)
                values = ff.EffectType(ff_constant_effect=ff.Constant(32767, ff.Envelope()))
                motor.upload(ff.Effect(e.FF_CONSTANT, 0, 0x4000, ff.Trigger(), ff.Replay(), values))
                motor.play(0, 1)
                write = hid.write

                def unplug(packet):
                    write(packet)
                    if packet[1] == 5:
                        index = 1 if disconnect_wheel else 5
                        os.close(fds[index])
                        fds[index] = None

                try:
                    os.write(fds[3], b"event")
                    with patch.object(hid, "write", side_effect=unplug):
                        if disconnect_wheel:
                            with self.assertRaises(OSError) as error:
                                wheel_probe.relay(source, virtual, {}, 1, motor,
                                                  on_ready=Mock(), lifetime_fd=fds[4])
                            self.assertEqual(error.exception.errno, errno.ENODEV)
                        else:
                            with self.assertRaises(KeyboardInterrupt):
                                wheel_probe.relay(source, virtual, {}, 1, motor,
                                                  on_ready=Mock(), lifetime_fd=fds[4])
                    self.assertEqual([packet[1] for packet in hid.reports], [1, 5])
                finally:
                    motor.close()
                    for fd in fds:
                        if fd is not None:
                            os.close(fd)

    def test_virtual_wheel_is_ready_until_the_supervisor_closes_its_pipe(self):
        ready_read, ready_write = os.pipe()
        lease_read, lease_write = os.pipe()
        with tempfile.TemporaryFile(mode="w+t") as logs:
            child = None
            try:
                child = subprocess.Popen(
                    [sys.executable, str(PROBE), "--synthetic", "--timeout", "0",
                     "--ready-fd", str(ready_write), "--lifetime-fd", str(lease_read)],
                    pass_fds=(ready_write, lease_read), stderr=logs,
                )
                os.close(ready_write)
                ready_write = None
                os.close(lease_read)
                lease_read = None
                readable, _, _ = select.select([ready_read], [], [], 5)
                self.assertTrue(readable, "Probe did not signal readiness")
                self.assertEqual(os.read(ready_read, 64), b"READY\n")
                self.assertEqual(os.read(ready_read, 64), b"")
                self.assertIsNone(child.poll())
                logs.seek(0)
                started = re.search(r"device=(/dev/input/event\d+)", logs.read())
                self.assertIsNotNone(started)
                self.assertTrue(Path(started[1]).exists())
                os.close(lease_write)
                lease_write = None
                self.assertEqual(child.wait(timeout=5), 0)
                logs.seek(0)
                self.assertTrue(logs.read().rstrip().endswith("STOP"))
                self.assertFalse(Path(started[1]).exists())
            finally:
                for fd in (ready_read, ready_write, lease_read, lease_write):
                    if fd is not None:
                        os.close(fd)
                if child is not None and child.poll() is None:
                    child.terminate()
                    child.wait(timeout=5)

    def test_unmanaged_wheel_cannot_run_without_a_timeout(self):
        proc = subprocess.run([sys.executable, str(PROBE), "--synthetic", "--timeout", "0"],
                              capture_output=True, text=True, timeout=5)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("outside a managed launch", proc.stderr)

    def test_gui_wheel_logs_ready_and_stops_when_stdin_pipe_closes(self):
        child = subprocess.Popen(
            [sys.executable, str(PROBE), "--synthetic", "--gui-session", "--timeout", "0"],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            readable, _, _ = select.select([child.stderr], [], [], 5)
            self.assertTrue(readable, "Probe did not log readiness")
            ready = child.stderr.readline()
            started = re.search(rb" READY name=.* device=(/dev/input/event\d+) ", ready)
            self.assertIsNotNone(started, ready)
            device = Path(os.fsdecode(started[1]))
            self.assertIsNone(child.poll())
            self.assertTrue(device.exists())
            child.stdin.close()
            self.assertEqual(child.wait(timeout=5), 0)
            self.assertTrue(child.stderr.read().rstrip().endswith(b" STOP"))
            self.assertFalse(device.exists())
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdin.close()
            child.stderr.close()

    def test_gui_wheel_rejects_non_pipe_stdin(self):
        proc = subprocess.run(
            [sys.executable, str(PROBE), "--synthetic", "--gui-session", "--timeout", "0"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("requires a readable stdin pipe", proc.stderr)

    def test_gui_wheel_rejects_incompatible_modes(self):
        for flags, message in (
            (["--synthetic", "--ready-fd", "5"], "uses stdin in place of"),
            (["--live"], "requires --live and --grab, or --synthetic"),
            (["--synthetic", "--native-identity"], "requires a supervised live launch"),
        ):
            with self.subTest(flags=flags):
                proc = subprocess.run(
                    [sys.executable, str(PROBE), "--gui-session", *flags],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertIn(message, proc.stderr)

    def test_second_bridge_fails_grab_before_opening_motor_output(self):
        with tempfile.TemporaryDirectory() as runtime, PROBE.open("rb") as event:
            with (patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}),
                  patch.object(sys, "argv", ["wheel_probe.py", "--live", "--grab",
                                            "--device", str(PROBE)]),
                  patch.object(wheel_probe, "select_wheel") as discover,
                  patch.object(wheel_probe, "WheelSource") as source,
                  patch.object(wheel_probe, "HidOutput") as motor,
                  self.assertLogs(level="ERROR") as logs):
                discover.return_value.event_path = PROBE
                discover.return_value.usb_path = Path("/sys/devices/fake-wheel")
                discover.return_value.usb_inode = 123
                source.return_value.fd = event.fileno()
                source.return_value.grab.side_effect = OSError("Device or resource busy")
                self.assertEqual(wheel_probe.main(), 1)
        motor.assert_not_called()
        source.return_value.close.assert_called_once()
        self.assertTrue(any("Device or resource busy" in line for line in logs.output))

    def test_probe_publishes_effective_force_mode(self):
        for flags, local_gain, mode in (
            ([], False, ForceMode.BALANCED),
            (["--dkms-force"], False, ForceMode.NATIVE),
            (["--dkms-force", "--trial"], False, ForceMode.DKMS_TRIAL),
            (["--steering-only"], False, ForceMode.STEERING_ONLY),
            (["--alpha-trial"], False, ForceMode.ALPHA_TRIAL),
            (["--alpha-local"], False, ForceMode.ALPHA_TRIAL),
            (["--alpha-local"], True, ForceMode.ALPHA_LOCAL),
        ):
            with (self.subTest(flags=flags, local_gain=local_gain),
                  patch.object(sys, "argv", ["wheel_probe.py", "--live", "--grab", "--gui-session", *flags]),
                  patch.object(wheel_probe.os, "fstat", return_value=SimpleNamespace(
                      st_mode=stat.S_IFIFO, st_rdev=PROBE.stat().st_rdev)),
                  patch.object(wheel_probe, "fcntl", return_value=os.O_RDONLY),
                  patch.object(wheel_probe, "poll") as supervisor_poll,
                  patch.object(wheel_probe, "select_wheel") as discover,
                  patch.object(wheel_probe, "WheelSource") as source,
                  patch.object(wheel_probe, "UInput"),
                  patch.object(wheel_probe, "HidOutput") as output,
                  patch.object(wheel_probe, "Motor"),
                  patch.object(wheel_probe, "reserve_bridge") as reserve,
                  patch.object(wheel_probe, "local_gain_enabled", return_value=local_gain),
                  patch.object(wheel_probe, "relay", side_effect=lambda *args, on_ready, **kwargs: on_ready()),
                  self.assertLogs(level="INFO")):
                discover.return_value.event_path = PROBE
                discover.return_value.usb_path = Path("/sys/devices/fake-wheel")
                discover.return_value.usb_inode = 123
                source.return_value.capabilities.return_value = {}
                supervisor_poll.return_value.poll.return_value = []
                output.return_value.base_strength.return_value = 100
                self.assertEqual(wheel_probe.main(), 0)
                publish = reserve.return_value.__enter__.return_value
                self.assertIs(publish.call_args.kwargs["force_mode"], mode)


class BridgeRegistryTest(unittest.TestCase):
    def setUp(self):
        self.device = Path("/dev/input/event123")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        usb = Path(directory.name)
        self.profile = SimpleNamespace(usb_path=usb, usb_inode=usb.stat().st_ino,
                                       model="Alpha Mini", verified=False)
        self.physical = dict(physical_usb=(str(self.profile.usb_path), self.profile.usb_inode),
                             physical_model=self.profile.model)

    def assert_session(self, session, device, owner, force_mode=ForceMode.NATIVE):
        self.assertIsNotNone(session)
        self.assertEqual(session.device, device)
        self.assertEqual(session.owner, owner)
        self.assertEqual(session.force_mode, force_mode)
        self.assertEqual(session.pid, os.getpid())
        self.assertEqual(session.started, process_start(os.getpid()))

    def test_registry_reuses_ready_manual_wheel_without_accepting_managed_or_stale_state(self):
        device = self.device

        def reusable():
            return ready_reusable_bridge(self.profile)

        with (tempfile.TemporaryDirectory() as runtime,
              patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}),
              patch("bridge_state.virtual_device_identity", return_value=(self.device, 1))):
            with reserve_bridge() as publish:
                self.assertIsNone(reusable())
                publish(device, managed=True, force_mode=ForceMode.NATIVE, **self.physical)
                self.assertIsNone(reusable())
                publish(device, managed=False, force_mode=ForceMode.NATIVE, **self.physical)
                self.assert_session(reusable(), device, "terminal")
                publish(device, managed=False, gui_session=True, force_mode=ForceMode.NATIVE, **self.physical)
                self.assert_session(reusable(), device, "GUI")
                with self.assertRaisesRegex(OSError, "already owns the wheel"):
                    with reserve_bridge():
                        self.fail("A second process could reserve the wheel")
                self.assert_session(reusable(), device, "GUI")
                with patch("bridge_state.process_start", return_value="stale"):
                    self.assertIsNone(reusable())
            self.assertIsNone(reusable())
            self.assertFalse((runtime_dir() / "ready.json").exists())

    def test_registry_requires_same_connection_and_model(self):
        with (tempfile.TemporaryDirectory() as runtime,
              patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}),
              patch("bridge_state.virtual_device_identity", return_value=(self.device, 1)),
              reserve_bridge() as publish):
            publish(self.device, managed=False, force_mode=ForceMode.ALPHA_TRIAL, **self.physical)
            self.assert_session(ready_reusable_bridge(self.profile), self.device, "terminal",
                                ForceMode.ALPHA_TRIAL)
            for mismatch in ({"usb_path": Path("/sys/devices/usb1/1-3")},
                             {"usb_inode": 456}, {"model": "Alpha"}):
                with self.subTest(mismatch=mismatch):
                    selected = SimpleNamespace(**(vars(self.profile) | mismatch))
                    self.assertIsNone(ready_reusable_bridge(selected))

    def test_legacy_record_reuses_verified_ultimate_in_normal_mode_only(self):
        with (tempfile.TemporaryDirectory() as runtime,
              patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}),
              patch("bridge_state.virtual_device_identity", return_value=(self.device, 1)),
              reserve_bridge() as publish):
            pid = os.getpid()
            (runtime_dir() / "ready.json").write_text(json.dumps(dict(
                pid=pid, started=process_start(pid), device=str(self.device), managed=False)))
            self.assertIsNone(ready_reusable_bridge(self.profile))
            self.profile.model = "Alpha Ultimate"
            self.assertIsNone(ready_reusable_bridge(self.profile))
            self.profile.verified = True
            self.assert_session(ready_reusable_bridge(self.profile), self.device, "terminal", None)
            publish(self.device, managed=False, force_mode=ForceMode.NATIVE)
            self.assertIsNone(ready_reusable_bridge(self.profile))

    def test_legacy_lock_is_migrated_in_place_after_reservation(self):
        with (tempfile.TemporaryDirectory() as runtime,
              patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime})):
            runtime_dir().mkdir(mode=0o700)
            lock = runtime_dir() / "bridge.lock"
            lock.touch(mode=0o644)
            lock.chmod(0o644)
            original = lock.stat()
            self.assertFalse(bridge_lock_held())
            with lock.open("rb") as old_bridge:
                flock(old_bridge, LOCK_EX | LOCK_NB)
                self.assertTrue(bridge_lock_held())
                with self.assertRaises(BlockingIOError):
                    with reserve_bridge_lock():
                        self.fail("The updater acquired the running bridge's lock")
                self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o644)
            with reserve_bridge_lock():
                self.assertTrue(bridge_lock_held())
                self.assertEqual(lock.stat().st_ino, original.st_ino)
                self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)
            self.assertFalse(bridge_lock_held())

    def test_lock_requires_an_owner_only_runtime_directory_and_private_file(self):
        with (tempfile.TemporaryDirectory() as runtime,
              patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime})):
            runtime_dir().mkdir(mode=0o700)
            runtime_dir().chmod(0o755)
            with self.assertRaisesRegex(OSError, "runtime directory must be private"):
                with reserve_bridge_lock():
                    self.fail("The shared directory was accepted")
            runtime_dir().chmod(0o700)
            lock = runtime_dir() / "bridge.lock"
            lock.touch()
            lock.chmod(0o666)
            with self.assertRaisesRegex(OSError, "lock must be a private regular file"):
                bridge_lock_held()
            with self.assertRaisesRegex(OSError, "lock must be a private regular file"):
                with reserve_bridge_lock():
                    self.fail("The shared lock was accepted")

    def test_ready_metadata_requires_valid_file_and_fields_and_an_active_lock(self):
        with (tempfile.TemporaryDirectory() as runtime,
              patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}),
              patch("bridge_state.virtual_device_identity", return_value=(self.device, 1))):
            status = runtime_dir() / "ready.json"
            with reserve_bridge() as publish:
                publish(self.device, managed=False, force_mode=ForceMode.NATIVE, **self.physical)
                metadata = json.loads(status.read_text())
                self.assertEqual(stat.S_IMODE(status.stat().st_mode), 0o600)
                status.chmod(0o666)
                self.assertIsNone(ready_reusable_bridge(self.profile))
                status.chmod(0o600)
                for change in ({"gui_session": 1}, {"force_mode": "unsupported"}, {"alpha_trial": True}):
                    with self.subTest(change=change):
                        status.write_text(json.dumps(metadata | change))
                        self.assertIsNone(ready_reusable_bridge(self.profile))
                status.write_text(json.dumps(metadata | {"padding": "x" * (32 * 1024)}))
                self.assertIsNone(ready_reusable_bridge(self.profile))
            status.write_text(json.dumps(metadata))
            status.chmod(0o600)
            self.assertIsNone(ready_reusable_bridge(self.profile))

    def test_registry_reuses_native_gui_wheel_only_from_virtual_input_sysfs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            devices = root / "dev/input"
            device = self.device
            devices.mkdir(parents=True)
            (devices / device.name).touch()
            input_class = root / "class/input"
            node = input_class / device.name / "device"
            node.parent.mkdir(parents=True)
            virtual_inputs = root / "devices/virtual/input"
            virtual_wheel = virtual_inputs / "input321"
            physical_wheel = root / "devices/physical/input/input321"
            for wheel in (virtual_wheel, physical_wheel):
                (wheel / "id").mkdir(parents=True)
                (wheel / "name").write_text("SIMAGIC Alpha Mini\n")
                (wheel / "id/vendor").write_text("0483\n")
                (wheel / "id/product").write_text("0522\n")
            node.symlink_to(physical_wheel)
            with (patch.dict(os.environ, {"XDG_RUNTIME_DIR": directory}),
                  patch("bridge_state.INPUT_DEVICES", devices),
                  patch("bridge_state.INPUT_CLASS", input_class),
                  patch("bridge_state.VIRTUAL_INPUT", virtual_inputs),
                  reserve_bridge() as publish):
                publish(device, managed=False, gui_session=True, native_identity=True,
                        force_mode=ForceMode.NATIVE, **self.physical)
                self.assertIsNone(ready_reusable_bridge(self.profile))
                node.unlink()
                node.symlink_to(virtual_wheel)
                self.assert_session(ready_reusable_bridge(self.profile), device, "GUI")
                (virtual_wheel / "name").write_text("SIMAGIC Alpha Ultimate\n")
                self.assertIsNone(ready_reusable_bridge(self.profile))
                (virtual_wheel / "name").write_text("SIMAGIC Alpha Mini\n")
                (virtual_wheel / "id/product").write_text("0000\n")
                self.assertIsNone(ready_reusable_bridge(self.profile))


if __name__ == "__main__":
    unittest.main()
