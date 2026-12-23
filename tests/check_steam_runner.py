"""Exercise the Steam wrapper with stand-ins for the bridge and game."""

from contextlib import suppress
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from local_gain import set_local_gain


APP_DIR = Path(__file__).resolve().parents[1] / "app"

HELPERS = '''
import json
import os
from pathlib import Path
import signal
import sys
import time

root = Path(os.environ["RUNNER_TEST_ROOT"])

def record(name, value):
    temporary = root / (name + ".tmp")
    temporary.write_text(json.dumps(value))
    temporary.rename(root / name)
'''

BRIDGE = HELPERS + '''
def option(name):
    return sys.argv[sys.argv.index(name) + 1]

ready_fd = int(option("--ready-fd"))
lifetime_fd = int(option("--lifetime-fd"))
mode = os.environ.get("RUNNER_BRIDGE_MODE")
record("bridge", sys.argv[1:])
if mode == "fail":
    sys.exit(4)
if mode in ("partial", "manual-won"):
    os.write(ready_fd, b"READ")
    os.close(ready_fd)
elif mode != "hold":
    record("ready", True)
    os.write(ready_fd, b"READY\\n")
    os.close(ready_fd)
signal.alarm(15)
if mode == "die-during-game":
    while not (root / "game").exists():
        time.sleep(0.02)
    sys.exit(4)
if mode == "stuck":
    signal.signal(signal.SIGTERM, lambda signum, _frame: record("bridge-terminated", signum))
record("bridge-stopped", os.read(lifetime_fd, 1) == b"")
if os.environ.get("RUNNER_CHECK_RPM_CLEANUP"):
    record("bridge-saw-rpm-cleanup", (root / "rpm-stopped").exists()
           and (root / "rpm-samples-closed").exists())
if mode == "stuck":
    while True:
        signal.pause()
'''

BRIDGE_TEST_PATHS = HELPERS + '''
INPUT_DEVICES = root / "dev/input"
INPUT_CLASS = root / "sys/class/input"
VIRTUAL_INPUT = root / "sys/devices/virtual/input"
'''

PROFILE = HELPERS + '''
from types import SimpleNamespace

WheelProfile = SimpleNamespace

def canonical_model(name):
    return name.removeprefix("SIMAGIC ")

def select_wheel():
    usb = root / "selected-usb"
    verified = os.environ.get("RUNNER_UNVERIFIED") != "1"
    layout_matches = os.environ.get("RUNNER_TRIAL_ALLOWED", "1" if verified else "0") == "1"
    report = dict(model="Alpha Mini", usb_id="0483:0522", usb_revision="0210",
                  descriptor_sha256=os.environ.get("RUNNER_DESCRIPTOR", "a" * 64),
                  verified=verified, trial_allowed=layout_matches, output_matches=layout_matches)
    return SimpleNamespace(event_path=Path("/dev/input/event44"), usb_path=usb,
                           usb_inode=usb.stat().st_ino, model=report["model"],
                           verified=report["verified"], trial_allowed=report["trial_allowed"],
                           diagnostics=lambda: report)
'''

VISIBILITY = HELPERS + '''
def hidden_game_command(command, profile):
    if os.environ.get("RUNNER_HIDE_FAIL"):
        raise ValueError("physical wheel not found")
    record("hide-physical", command)
    record("masked-usb", [str(profile.usb_path), profile.usb_inode])
    if os.environ.get("RUNNER_HIDE_HELPER"):
        return [sys.executable, "-c",
                "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))",
                *command]
    return command
'''

MANUAL = HELPERS + '''
def stop(signum, _frame):
    record("manual-stopped", signum)
    sys.exit(0)

from alpha_profile import select_wheel
from bridge_state import ForceMode, reserve_bridge, runtime_dir

def publish_legacy_record():
    status = runtime_dir() / "ready.json"
    metadata = json.loads(status.read_text())
    del metadata["force_mode"]
    temporary = status.with_suffix(".tmp")
    temporary.write_text(json.dumps(metadata))
    temporary.replace(status)

signal.signal(signal.SIGTERM, stop)
signal.alarm(15)
profile = select_wheel()
with reserve_bridge() as publish:
    if os.environ.get("RUNNER_MANUAL_DELAYED") == "1":
        record("manual-reserved", True)
        while not (root / "bridge").exists():
            time.sleep(0.02)
        time.sleep(0.15)
    record("ready", True)
    device = "/dev/input/event900"
    mode = os.environ.get("RUNNER_REUSE_FORCE", "native")
    publish(device, managed=False, gui_session=os.environ.get("RUNNER_REUSE_OWNER") == "GUI",
            physical_usb=(str(profile.usb_path), profile.usb_inode), physical_model=profile.model,
            force_mode=ForceMode.NATIVE if mode == "unknown" else ForceMode(mode))
    if mode == "unknown":
        publish_legacy_record()
    record("manual-ready", device)
    while True:
        signal.pause()
'''

GAME = HELPERS + '''
def stop(signum, _frame):
    record("game-stopped", signum)
    sys.exit(0)

signal.signal(signal.SIGTERM, stop)
record("game", {"argv": sys.argv[1:], "ready": (root / "ready").exists(),
                "pid": os.getpid()})
if os.environ.get("RUNNER_GAME_MODE") == "linger":
    signal.alarm(15)
    while True:
        signal.pause()
if os.environ.get("RUNNER_GAME_MODE") == "hold-result":
    signal.alarm(15)
    while not (root / "finish-game").exists():
        time.sleep(0.02)
if os.environ.get("RUNNER_GAME_MODE") == "signal":
    os.kill(os.getpid(), signal.SIGUSR1)
sys.exit(17)
'''


RPM_TELEMETRY = HELPERS + '''
def rpm_samples(source, stop, *, max_rpm=None, port=None, include_buttons=False):
    assert include_buttons
    try:
        if os.environ.get("RUNNER_RPM_FAIL"):
            raise OSError("telemetry port unavailable")
        yield [source, max_rpm, port]
    finally:
        record("rpm-samples-closed", True)
'''

GTS_RPM = HELPERS + '''
def run_rpm_lights(profile, samples, stop):
    record("rpm-started", [str(profile.event_path), next(samples)])
    if os.environ.get("RUNNER_RPM_STUCK"):
        time.sleep(10)
    record("rpm-stopped", stop.wait(5))
'''


class SteamRunnerTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.runner = self.root / "simagic-ffb-run"
        shutil.copy2(APP_DIR / self.runner.name, self.runner)
        shutil.copy2(APP_DIR / "local_gain.py", self.root / "local_gain.py")
        (self.root / "wheel_probe.py").write_text(BRIDGE)
        registry = self.root / "bridge_state.py"
        registry.write_text((APP_DIR / registry.name).read_text() + BRIDGE_TEST_PATHS)
        virtual_wheel = self.root / "sys/devices/virtual/input/input900"
        virtual_wheel.mkdir(parents=True)
        (virtual_wheel / "name").write_text("Assetto Corsa FFB Probe Wheel\n")
        self.virtual_link = self.root / "sys/class/input/event900/device"
        self.virtual_link.parent.mkdir(parents=True)
        self.virtual_link.symlink_to(virtual_wheel)
        devices = self.root / "dev/input"
        devices.mkdir(parents=True)
        (devices / "event900").touch()
        (self.root / "alpha_profile.py").write_text(PROFILE)
        (self.root / "wheel_visibility.py").write_text(VISIBILITY)
        (self.root / "gts_rpm.py").write_text(GTS_RPM)
        (self.root / "rpm_telemetry.py").write_text(RPM_TELEMETRY)
        self.usb = self.root / "selected-usb"
        self.usb.mkdir()
        self.game = self.root / "fake game.py"
        self.game.write_text(GAME)
        self.env = dict(os.environ, XDG_STATE_HOME=str(self.root / "state"),
                        XDG_CONFIG_HOME=str(self.root / "config"),
                        XDG_RUNTIME_DIR=str(self.root / "runtime"),
                        PYTHONPATH=str(self.root), RUNNER_TEST_ROOT=str(self.root))
        self.log = self.root / "state/assetto-corsa-ffb/steam.log"

    def command(self, *args):
        return [self.runner, *args, "--", sys.executable, self.game,
                "two words", "", "$(literal)", "--balanced"]

    def run_wrapper(self, *args):
        return subprocess.run(self.command(*args), env=self.env, capture_output=True, timeout=12)

    def wait_for(self, name):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                return json.loads((self.root / name).read_text())
            except FileNotFoundError:
                time.sleep(0.02)
        self.fail(f"timed out waiting for {name}")

    def start_manual_bridge(self, *, delayed=False):
        env = dict(self.env, RUNNER_MANUAL_DELAYED=str(int(delayed)))
        manual = subprocess.Popen([sys.executable, "-c", MANUAL], env=env, cwd=self.root)

        def stop_manual():
            if manual.poll() is None:
                manual.terminate()
                manual.wait(timeout=3)

        self.addCleanup(stop_manual)
        self.wait_for("manual-reserved" if delayed else "manual-ready")
        return manual

    def test_default_launch_uses_native_identity_and_preserves_argv_and_status(self):
        result = self.run_wrapper()
        self.assertEqual(result.returncode, 17, result.stderr)
        game = self.wait_for("game")
        self.assertEqual(game["argv"], ["two words", "", "$(literal)", "--balanced"])
        self.assertTrue(game["ready"])
        self.assertTrue(self.wait_for("bridge-stopped"))
        self.assertFalse((self.root / "rpm-started").exists())
        bridge = self.wait_for("bridge")
        self.assertIn("--live", bridge)
        self.assertIn("--grab", bridge)
        self.assertIn("--dkms-force", bridge)
        self.assertNotIn("--trial", bridge)
        self.assertIn("--native-identity", bridge)
        self.assertEqual(bridge[bridge.index("--device") + 1], "/dev/input/event44")
        usb = bridge.index("--expected-usb")
        self.assertEqual(bridge[usb + 1:usb + 3], [str(self.usb), str(self.usb.stat().st_ino)])
        self.assertEqual(self.wait_for("hide-physical"),
                         [str(arg) for arg in self.command()[2:]])
        self.assertEqual(self.wait_for("masked-usb"), [str(self.usb), self.usb.stat().st_ino])
        self.assertEqual(bridge[bridge.index("--timeout") + 1], "0")
        self.assertEqual(Path(bridge[bridge.index("--log-file") + 1]),
                         self.root / "state/assetto-corsa-ffb/steam.log")

    def test_rpm_worker_closes_before_bridge_lifetime_ends(self):
        self.env.update(RUNNER_GAME_MODE="hold-result", RUNNER_CHECK_RPM_CLEANUP="1")
        with subprocess.Popen(self.command("--gts-rpm", "ac", "--gts-max-rpm", "7800"), env=self.env) as runner:
            try:
                self.assertEqual(self.wait_for("rpm-started"), ["/dev/input/event44", ["ac", 7800, None]])
                self.assertTrue(self.wait_for("game")["ready"])
            finally:
                (self.root / "finish-game").touch()
            self.assertEqual(runner.wait(timeout=5), 17)
        self.assertTrue(self.wait_for("rpm-stopped"))
        self.assertTrue(self.wait_for("bridge-saw-rpm-cleanup"))

    def test_rpm_worker_stops_on_bridge_loss_while_game_runs(self):
        self.env.update(RUNNER_BRIDGE_MODE="die-during-game", RUNNER_GAME_MODE="hold-result")
        with subprocess.Popen(self.command("--gts-rpm", "ac"), env=self.env) as runner:
            try:
                self.assertEqual(self.wait_for("rpm-started"), ["/dev/input/event44", ["ac", None, None]])
                self.assertTrue(self.wait_for("rpm-stopped"))
                self.assertIsNone(runner.poll())
            finally:
                (self.root / "finish-game").touch()
            self.assertEqual(runner.wait(timeout=5), 17)

    def test_rpm_cleanup_cannot_hold_up_bridge_shutdown(self):
        self.env.update(RUNNER_GAME_MODE="hold-result", RUNNER_RPM_STUCK="1")
        with subprocess.Popen(self.command("--gts-rpm", "ac"), env=self.env) as runner:
            try:
                self.wait_for("rpm-started")
            finally:
                (self.root / "finish-game").touch()
            self.assertEqual(runner.wait(timeout=5), 17)
        self.assertTrue(self.wait_for("bridge-stopped"))
        self.assertIn("GTS RPM lights cleanup timed out", self.log.read_text())

    def test_rpm_telemetry_failure_keeps_game_status_and_logs_error(self):
        self.env["RUNNER_RPM_FAIL"] = "1"
        result = self.run_wrapper("--gts-rpm", "ac")
        self.assertEqual(result.returncode, 17, result.stderr)
        message = "GTS RPM lights stopped: telemetry port unavailable"
        self.assertIn(message.encode(), result.stderr)
        self.assertIn(message, self.log.read_text())
        self.assertTrue(self.wait_for("rpm-samples-closed"))

    def test_rpm_options_validate_source_and_range(self):
        for options in (
            ("--gts-max-rpm", "8000"),
            ("--gts-rpm", "ac", "--gts-max-rpm", "0"),
            ("--gts-rpm", "ac", "--gts-max-rpm", "30001"),
            ("--gts-rpm", "dirt-rally-2"),
        ):
            with self.subTest(options=options):
                result = self.run_wrapper(*options)
                self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse((self.root / "bridge").exists())

    def test_balanced_mode(self):
        result = self.run_wrapper("--balanced")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertNotIn("--dkms-force", self.wait_for("bridge"))

    def test_trial_mode(self):
        result = self.run_wrapper("--trial")
        self.assertEqual(result.returncode, 17, result.stderr)
        bridge = self.wait_for("bridge")
        self.assertIn("--dkms-force", bridge)
        self.assertIn("--trial", bridge)

    def test_alpha_trial_launches_only_trial_force_mode(self):
        self.env.update(RUNNER_TRIAL_ALLOWED="1", RUNNER_UNVERIFIED="1")
        result = self.run_wrapper("--alpha-trial")
        self.assertEqual(result.returncode, 17, result.stderr)
        bridge = self.wait_for("bridge")
        self.assertIn("--alpha-trial", bridge)
        self.assertNotIn("--dkms-force", bridge)
        self.assertNotIn("--trial", bridge)

    def test_alpha_trial_rejects_existing_normal_bridge(self):
        self.env.update(RUNNER_TRIAL_ALLOWED="1", RUNNER_UNVERIFIED="1")
        manual = self.start_manual_bridge()
        result = self.run_wrapper("--alpha-trial")
        self.assert_mode_mismatch(result, "native force feedback", "Alpha compatibility trial (bounded output)")
        self.assertFalse((self.root / "bridge").exists())
        self.assertIsNone(manual.poll())

    def test_alpha_trial_reuses_matching_trial_bridge(self):
        self.env.update(RUNNER_TRIAL_ALLOWED="1", RUNNER_REUSE_FORCE="alpha-trial")
        self.start_manual_bridge()
        result = self.run_wrapper("--alpha-trial")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn(b"reusing terminal bridge", result.stderr)
        self.assertFalse((self.root / "bridge").exists())

    def assert_mode_mismatch(self, result, current, requested):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"bridge uses {current}".encode(), result.stderr)
        self.assertIn(f"requested force mode is {requested}".encode(), result.stderr)
        self.assertIn(b"Stop the existing bridge and relaunch the game", result.stderr)
        self.assertFalse((self.root / "game").exists())

    def test_trial_rejects_existing_full_gui_bridge(self):
        self.env["RUNNER_REUSE_OWNER"] = "GUI"
        gui = self.start_manual_bridge()
        self.assert_mode_mismatch(self.run_wrapper("--trial"), "native force feedback", "DKMS trial (20% firmware gain)")
        self.assertFalse((self.root / "bridge").exists())
        self.assertIsNone(gui.poll())

    def test_trial_requires_known_force_mode(self):
        self.env["RUNNER_REUSE_FORCE"] = "unknown"
        manual = self.start_manual_bridge()
        self.assert_mode_mismatch(self.run_wrapper("--trial"), "unknown force settings", "DKMS trial (20% firmware gain)")
        self.assertEqual(self.run_wrapper().returncode, 17)
        self.assertFalse((self.root / "bridge").exists())
        self.assertIsNone(manual.poll())

    def test_trial_reuses_existing_dkms_trial_bridge(self):
        self.env["RUNNER_REUSE_FORCE"] = "dkms-trial"
        manual = self.start_manual_bridge()
        result = self.run_wrapper("--trial")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn(b"reusing terminal bridge", result.stderr)
        self.assertFalse((self.root / "bridge").exists())
        self.assertIsNone(manual.poll())

    def test_balanced_rejects_steering_only_bridge(self):
        self.env["RUNNER_REUSE_FORCE"] = "steering-only"
        self.start_manual_bridge()
        self.assert_mode_mismatch(self.run_wrapper("--balanced"), "steering-only diagnostics", "balanced force feedback")

    def test_alpha_local_uses_saved_setting_at_each_launch(self):
        self.env.update(RUNNER_TRIAL_ALLOWED="1", RUNNER_UNVERIFIED="1")
        report = dict(model="Alpha Mini", usb_id="0483:0522", usb_revision="0210",
                      descriptor_sha256="a" * 64, verified=False,
                      trial_allowed=True, output_matches=True)

        def launch_expect(expected_flag):
            result = self.run_wrapper("--alpha-local")
            self.assertEqual(result.returncode, 17, result.stderr)
            bridge = self.wait_for("bridge")
            self.assertIn(expected_flag, bridge)
            self.assertNotIn("--dkms-force", bridge)
            self.assertTrue(self.wait_for("hide-physical"))

        with patch.dict(os.environ, {"XDG_CONFIG_HOME": self.env["XDG_CONFIG_HOME"]}):
            launch_expect("--alpha-trial")
            set_local_gain(report, True)
            launch_expect("--alpha-local")
            self.env["RUNNER_DESCRIPTOR"] = "b" * 64
            launch_expect("--alpha-trial")
            del self.env["RUNNER_DESCRIPTOR"]
            set_local_gain(report, False)
            launch_expect("--alpha-trial")

    def test_alpha_local_reuse_checks_saved_setting(self):
        self.env.update(RUNNER_TRIAL_ALLOWED="1", RUNNER_UNVERIFIED="1", RUNNER_REUSE_FORCE="alpha-local")
        manual = self.start_manual_bridge()
        self.assert_mode_mismatch(self.run_wrapper("--alpha-local"), "Alpha local mode (game-controlled gain)",
                                  "Alpha compatibility trial (bounded output)")
        report = dict(model="Alpha Mini", usb_id="0483:0522", usb_revision="0210",
                      descriptor_sha256="a" * 64, verified=False,
                      trial_allowed=True, output_matches=True)
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": self.env["XDG_CONFIG_HOME"]}):
            set_local_gain(report, True)
        result = self.run_wrapper("--alpha-local")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn(b"reusing terminal bridge", result.stderr)
        self.assertFalse((self.root / "bridge").exists())
        self.assertIsNone(manual.poll())

    def test_compatible_alpha_uses_native_mapping_by_default(self):
        self.env.update(RUNNER_TRIAL_ALLOWED="1", RUNNER_UNVERIFIED="1")
        result = self.run_wrapper()
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn("--dkms-force", self.wait_for("bridge"))
        self.assertTrue(self.wait_for("bridge-stopped"))

    def test_modes_reject_unapproved_profiles_before_starting_game_or_bridge(self):
        self.env["RUNNER_UNVERIFIED"] = "1"
        for args in ((), ("--alpha-trial",), ("--alpha-local",)):
            with self.subTest(args=args):
                result = self.run_wrapper(*args)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(b"--compatibility-report", result.stderr)
                self.assertFalse((self.root / "game").exists())
                self.assertFalse((self.root / "bridge").exists())

    def test_native_identity_launch_masks_physical_nodes(self):
        result = self.run_wrapper("--native-identity")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn("--native-identity", self.wait_for("bridge"))
        self.assertEqual(self.wait_for("hide-physical"),
                         [str(arg) for arg in self.command()[2:]])
        self.assertTrue(self.wait_for("bridge-stopped"))

    def test_virtual_identity_launch_keeps_physical_wheel_visible(self):
        result = self.run_wrapper("--virtual-identity")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertNotIn("--native-identity", self.wait_for("bridge"))
        self.assertFalse((self.root / "hide-physical").exists())

    def test_hide_physical_launch_uses_legacy_identity(self):
        result = self.run_wrapper("--hide-physical")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertNotIn("--native-identity", self.wait_for("bridge"))
        self.assertTrue(self.wait_for("hide-physical"))

    def test_hide_physical_reuses_terminal_identity(self):
        manual = self.start_manual_bridge()
        result = self.run_wrapper("--hide-physical")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertTrue(self.wait_for("hide-physical"))
        self.assertIsNone(manual.poll())
        self.assertFalse((self.root / "bridge").exists())

    def test_explicit_native_identity_reuses_ready_terminal_bridge(self):
        manual = self.start_manual_bridge()
        result = self.run_wrapper("--native-identity")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn(b"reusing terminal bridge (/dev/input/event900)", result.stderr)
        self.assertTrue(self.wait_for("hide-physical"))
        self.assertTrue(self.wait_for("game")["ready"])
        self.assertIsNone(manual.poll())
        self.assertFalse((self.root / "bridge").exists())

    def test_hide_failure_does_not_start_game_and_stops_owned_bridge(self):
        self.env["RUNNER_HIDE_FAIL"] = "1"
        result = self.run_wrapper()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(b"physical wheel not found", result.stderr)
        self.assertFalse((self.root / "game").exists())
        self.assertTrue(self.wait_for("bridge-stopped"))

    def test_reject_both_modes(self):
        for args in (("--balanced", "--trial"), ("--alpha-trial", "--trial"),
                     ("--alpha-trial", "--balanced"), ("--alpha-trial", "--virtual-identity"),
                     ("--alpha-local", "--alpha-trial"), ("--alpha-local", "--virtual-identity")):
            with self.subTest(args=args):
                result = self.run_wrapper(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse((self.root / "bridge").exists())

    def test_ready_terminal_bridge_is_reused_and_left_running(self):
        self.env["RUNNER_REUSE_FORCE"] = "balanced"
        manual = self.start_manual_bridge()
        result = self.run_wrapper()
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn(b"reusing terminal bridge (/dev/input/event900)", result.stderr)
        self.assertTrue(self.wait_for("game")["ready"])
        self.assertTrue(self.wait_for("hide-physical"))
        self.assertIsNone(manual.poll())
        self.assertFalse((self.root / "manual-stopped").exists())
        self.assertFalse((self.root / "bridge").exists())
        self.assertFalse((self.root / "state").exists())

    def test_ready_gui_bridge_is_reused_and_left_running_with_physical_nodes_masked(self):
        self.env["RUNNER_REUSE_OWNER"] = "GUI"
        gui = self.start_manual_bridge()
        result = self.run_wrapper("--native-identity")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn(b"reusing GUI bridge (/dev/input/event900)", result.stderr)
        self.assertTrue(self.wait_for("hide-physical"))
        self.assertTrue(self.wait_for("game")["ready"])
        self.assertIsNone(gui.poll())
        self.assertFalse((self.root / "bridge").exists())

    def test_virtual_identity_reuses_terminal_bridge_without_masking(self):
        manual = self.start_manual_bridge()
        result = self.run_wrapper("--virtual-identity")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertTrue(self.wait_for("game")["ready"])
        self.assertFalse((self.root / "hide-physical").exists())
        self.assertFalse((self.root / "bridge").exists())
        self.assertIsNone(manual.poll())

    def test_interrupted_wrapper_does_not_signal_reused_bridge(self):
        manual = self.start_manual_bridge()
        self.env["RUNNER_GAME_MODE"] = "linger"
        with subprocess.Popen(self.command(), env=self.env) as runner:
            self.wait_for("game")
            runner.terminate()
            self.assertEqual(runner.wait(timeout=5), 128 + signal.SIGTERM)
        self.assertEqual(self.wait_for("game-stopped"), signal.SIGTERM)
        self.assertIsNone(manual.poll())
        self.assertFalse((self.root / "manual-stopped").exists())
        self.assertFalse((self.root / "bridge").exists())

    def assert_terminal_bridge_wins_startup_race(self, *options):
        self.env["RUNNER_BRIDGE_MODE"] = "manual-won"
        self.start_manual_bridge(delayed=True)
        result = self.run_wrapper(*options)
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn(b"reusing terminal bridge (/dev/input/event900)", result.stderr)
        self.assertIn("--native-identity", self.wait_for("bridge"))
        self.assertTrue(self.wait_for("bridge-stopped"))
        self.assertTrue(self.wait_for("game")["ready"])
        self.assertTrue(self.wait_for("hide-physical"))

    def test_terminal_bridge_wins_default_startup_race(self):
        self.assert_terminal_bridge_wins_startup_race()

    def test_terminal_bridge_wins_explicit_native_startup_race(self):
        self.assert_terminal_bridge_wins_startup_race("--native-identity")

    def test_trial_rejects_full_bridge_that_wins_startup_race(self):
        self.env.update(RUNNER_BRIDGE_MODE="manual-won", RUNNER_REUSE_OWNER="GUI")
        gui = self.start_manual_bridge(delayed=True)
        self.assert_mode_mismatch(self.run_wrapper("--trial"), "native force feedback", "DKMS trial (20% firmware gain)")
        self.assertTrue(self.wait_for("bridge-stopped"))
        self.assertIsNone(gui.poll())

    def test_trial_reuses_matching_bridge_that_wins_startup_race(self):
        self.env.update(RUNNER_BRIDGE_MODE="manual-won", RUNNER_REUSE_FORCE="dkms-trial")
        manual = self.start_manual_bridge(delayed=True)
        result = self.run_wrapper("--trial")
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn(b"reusing terminal bridge", result.stderr)
        self.assertTrue(self.wait_for("bridge-stopped"))
        self.assertIsNone(manual.poll())

    def assert_bridge_loss_keeps_game_running(self, description, trigger):
        self.env["RUNNER_GAME_MODE"] = "hold-result"
        with subprocess.Popen(self.command(), env=self.env, stderr=subprocess.PIPE) as runner:
            pid = self.wait_for("game")["pid"]
            try:
                trigger()
                deadline = time.monotonic() + 3
                while not self.log.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertIn(description, self.log.read_text())
                time.sleep(0.25)
                self.assertIsNone(runner.poll())
                os.kill(pid, 0)
            finally:
                (self.root / "finish-game").touch()
            _, stderr = runner.communicate(timeout=5)
        self.assertEqual(runner.returncode, 17, stderr)
        self.assertEqual(stderr.count(b"SIMAGIC bridge lost"), 1)
        self.assertEqual(self.log.read_text().count("SIMAGIC bridge lost"), 1)
        self.assertIn(b"Relaunch the game", stderr)
        self.assertIn("Relaunch the game", self.log.read_text())

    def test_owned_bridge_loss_is_logged_and_retains_game_status(self):
        self.env["RUNNER_BRIDGE_MODE"] = "die-during-game"
        self.assert_bridge_loss_keeps_game_running("Steam-owned bridge exited with status 4", lambda: None)

    def test_reused_bridge_loss_is_logged_and_retains_game_status(self):
        manual = self.start_manual_bridge()
        self.assert_bridge_loss_keeps_game_running("reused terminal bridge is no longer ready", manual.terminate)

    def test_reused_bridge_wheel_replacement_is_reported_while_owner_stays_alive(self):
        manual = self.start_manual_bridge()

        def replace_device():
            replacement = self.virtual_link.resolve().with_name("input901")
            shutil.copytree(self.virtual_link.resolve(), replacement)
            new_link = self.virtual_link.with_name("replacement")
            new_link.symlink_to(replacement)
            new_link.replace(self.virtual_link)

        self.assert_bridge_loss_keeps_game_running("reused terminal bridge is no longer ready", replace_device)
        self.assertIsNone(manual.poll())

    def test_bridge_exits_before_readiness(self):
        self.env["RUNNER_BRIDGE_MODE"] = "fail"
        result = self.run_wrapper()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(b"before becoming ready", result.stderr)
        self.assertFalse((self.root / "game").exists())

    def test_partial_readiness_stops_bridge(self):
        self.env["RUNNER_BRIDGE_MODE"] = "partial"
        result = self.run_wrapper()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse((self.root / "game").exists())
        self.assertTrue(self.wait_for("bridge-stopped"))

    def test_readiness_times_out(self):
        self.env["RUNNER_BRIDGE_MODE"] = "hold"
        result = self.run_wrapper()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(b"timed out", result.stderr)
        self.assertFalse((self.root / "game").exists())
        self.assertTrue(self.wait_for("bridge-stopped"))

    def test_missing_game_stops_ready_bridge(self):
        result = subprocess.run([self.runner, "--", self.root / "nonexistent"],
                                env=self.env, capture_output=True, timeout=12)
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assertTrue(self.wait_for("bridge-stopped"))

    def test_unresponsive_bridge_is_terminated_without_masking_game_result(self):
        self.env["RUNNER_BRIDGE_MODE"] = "stuck"
        result = self.run_wrapper()
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertTrue(self.wait_for("bridge-stopped"))
        self.assertEqual(self.wait_for("bridge-terminated"), signal.SIGTERM)

    def test_game_signal_exit_status(self):
        self.env["RUNNER_GAME_MODE"] = "signal"
        result = self.run_wrapper()
        self.assertEqual(result.returncode, 128 + signal.SIGUSR1, result.stderr)
        self.assertTrue(self.wait_for("bridge-stopped"))

    def test_stop_during_startup(self):
        self.env["RUNNER_BRIDGE_MODE"] = "hold"
        with subprocess.Popen(self.command(), env=self.env) as runner:
            self.wait_for("bridge")
            runner.terminate()
            self.assertEqual(runner.wait(timeout=5), 128 + signal.SIGTERM)
        self.assertFalse((self.root / "game").exists())
        self.assertTrue(self.wait_for("bridge-stopped"))

    def test_stop_while_game_is_running(self):
        self.env["RUNNER_GAME_MODE"] = "linger"
        with subprocess.Popen(self.command(), env=self.env) as runner:
            self.wait_for("game")
            runner.terminate()
            self.assertEqual(runner.wait(timeout=5), 128 + signal.SIGTERM)
        self.assertEqual(self.wait_for("game-stopped"), signal.SIGTERM)
        self.assertTrue(self.wait_for("bridge-stopped"))

    def test_stop_reaches_game_behind_device_mask_helper(self):
        self.env["RUNNER_GAME_MODE"] = "linger"
        self.env["RUNNER_HIDE_HELPER"] = "1"
        with subprocess.Popen(self.command(), env=self.env) as runner:
            pid = self.wait_for("game")["pid"]
            try:
                runner.terminate()
                self.assertEqual(runner.wait(timeout=5), 128 + signal.SIGTERM)
                self.assertEqual(self.wait_for("game-stopped"), signal.SIGTERM)
            finally:
                if not (self.root / "game-stopped").exists():
                    with suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGTERM)
        self.assertTrue(self.wait_for("bridge-stopped"))

    def test_wrapper_death_closes_lifetime_pipe_while_game_runs(self):
        self.env["RUNNER_GAME_MODE"] = "linger"
        with subprocess.Popen(self.command(), env=self.env) as runner:
            pid = self.wait_for("game")["pid"]
            try:
                runner.kill()
                self.assertEqual(runner.wait(timeout=5), -signal.SIGKILL)
                self.assertTrue(self.wait_for("bridge-stopped"))
                os.kill(pid, 0)
                self.assertFalse((self.root / "game-stopped").exists())
            finally:
                os.kill(pid, signal.SIGTERM)
                self.wait_for("game-stopped")


if __name__ == "__main__":
    unittest.main()
