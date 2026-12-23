"""Check the GUI without a wheel using QT_QPA_PLATFORM=offscreen."""

import json
from pathlib import Path
import shlex
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import QApplication, QLabel, QTabWidget

from simagic_ffb_gui import BridgeWindow, IDENTIFICATION_ERROR, main, steam_command
from setup_requirements import WheelConnection


PROTON_ASSIGNMENTS = (
    "PROTON_LOG=1", "PROTON_USE_WINED3D=1", "PROTON_NO_FSYNC=1",
    "PROTON_NO_NTSYNC=1", "PROTON_USE_XALIA=0",
)


class BridgeWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = patch.dict("os.environ", {"XDG_CONFIG_HOME": directory.name})
        config.start()
        self.addCleanup(config.stop)
        self.probe = Path(directory.name) / "fake probe.py"
        self.report = {
            "model": "Alpha Mini", "usb_id": "0483:0522", "usb_revision": "0210",
            "descriptor_sha256": "a" * 64, "verified": False, "output_matches": True,
            "trial_allowed": True,
        }
        self.write_probe(self.report)
        self.runner = Path(directory.name) / "runner's path"
        self.window = BridgeWindow(self.probe, self.runner)
        self.window.show()
        self.addCleanup(self.close_window)

    def write_probe(self, report, *, exit_code=0):
        self.probe.write_text(
            "import sys\n"
            "if sys.argv[1:] == ['--compatibility-report']:\n"
            "    print('/dev/input/by-id/example-private-serial', file=sys.stderr)\n"
            f"    print({json.dumps(report)!r})\n"
            f"    sys.exit({exit_code})\n"
            "print(' '.join(sys.argv[1:]), flush=True)\n"
            "print('2026-12-09 12:00:00,000 READY name=Test Wheel', file=sys.stderr)\n"
            "assert sys.stdin.read() == ''\n"
            "print('STOP', end='')\n",
            encoding="utf-8",
        )

    def wait_for(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(predicate(), self.window.log.toPlainText())

    def check_wheel(self):
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())

    def close_window(self):
        self.window.close()
        self.wait_for(lambda: all(process.state() == QProcess.ProcessState.NotRunning
                                  for process in (self.window.bridge, self.window.wheel_check)))
        self.window.deleteLater()
        self.app.processEvents()

    def test_default_command_and_options_are_copyable(self):
        default_command = [str(self.runner), "--", "%command%"]
        self.assertEqual(shlex.split(self.window.command.text()), default_command)
        self.window.wheel.setCurrentIndex(1)
        self.window.force.setCurrentIndex(1)
        self.window.mangohud.click()
        self.window.gamemode.click()
        self.window.obs.click()
        for assignment in PROTON_ASSIGNMENTS:
            option = self.window.proton_options[assignment]
            self.assertFalse(option.isChecked())
            option.click()
        self.window.copy_button.click()
        command_tail = [str(self.runner), "--hide-physical", "--trial", "--",
                        "gamemoderun", "obs-gamecapture", "%command%"]
        expected = ["MANGOHUD=1", *PROTON_ASSIGNMENTS, *command_tail]
        copied = self.app.clipboard().text()
        self.assertEqual(shlex.split(copied), expected)
        self.assertEqual(copied.count("%command%"), 1)
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

        for index, assignment in enumerate(PROTON_ASSIGNMENTS):
            self.window.proton_options[assignment].click()
            expected = ["MANGOHUD=1", *PROTON_ASSIGNMENTS[index + 1:], *command_tail]
            self.assertEqual(shlex.split(self.window.command.text()), expected)
        self.assertEqual(self.window.copy_button.text(), "&Copy")

        self.window.proton_options["PROTON_LOG=1"].click()
        self.close_window()
        self.window = BridgeWindow(self.probe, self.runner)
        self.window.show()
        self.assertEqual(shlex.split(self.window.command.text()), default_command)

    def test_path_containing_steam_token_is_not_substituted(self):
        runner = Path("/path with %command%/run")
        command = steam_command(runner, "--virtual-identity", "--balanced",
                                mangohud=False, gamemode=False, obs=False,
                                proton_options=("PROTON_LOG=1",))
        self.assertEqual(command.count("%command%"), 1)
        self.assertEqual(shlex.split(command),
                         ["PROTON_LOG=1", str(runner), "--virtual-identity", "--balanced", "--", "%command%"])

    def test_rpm_launch_options_are_opt_in_with_optional_fallback_redline(self):
        game = self.window.gts_rpm_game
        redline = self.window.gts_max_rpm
        self.assertFalse(redline.isEnabled())
        rpm_label = next(label for label in self.window.findChildren(QLabel) if label.buddy() == game)
        self.assertIn("telemetry", self.window.rpm_help.accessibleDescription())
        self.assertIn("redline is unavailable", self.window.redline_help.accessibleDescription())
        self.assertFalse(game.toolTip())
        self.assertFalse(rpm_label.toolTip())
        self.assertFalse(redline.toolTip())
        self.assertFalse(self.window.redline_label.toolTip())
        self.window.gamemode.click()
        self.window.proton_options["PROTON_LOG=1"].click()
        prefix = ["PROTON_LOG=1", str(self.runner)]
        command = ["--", "gamemoderun", "%command%"]

        game.setCurrentIndex(game.findData("ac"))
        self.assertTrue(redline.isEnabled())
        self.assertEqual(shlex.split(self.window.command.text()), prefix + ["--gts-rpm", "ac"] + command)
        redline.setValue(7800)
        self.window.copy_button.click()
        self.assertEqual(shlex.split(self.app.clipboard().text()),
                         prefix + ["--gts-rpm", "ac", "--gts-max-rpm", "7800"] + command)

        game.setCurrentIndex(0)
        self.assertFalse(redline.isEnabled())
        self.assertEqual(shlex.split(self.window.command.text()), prefix + command)

    def test_gts_lighting_tab_starts_reading_on_selection(self):
        lighting = self.window.gts_lighting
        tabs = self.window.findChild(QTabWidget)
        with patch("gts_lighting.read_lighting", side_effect=ValueError("test wheel unavailable")) as read:
            read.assert_not_called()
            tabs.setCurrentWidget(lighting)
            self.wait_for(lambda: not lighting.busy)
        read.assert_called_once_with()
        self.assertIn("test wheel unavailable", lighting.status.text())

    def test_start_stop_and_close_use_the_local_pipe(self):
        for option in self.window.proton_options.values():
            option.click()
        self.window.start_button.click()
        self.wait_for(lambda: self.window.status.text() == "Ready")
        log = self.window.log.toPlainText().splitlines()
        self.assertEqual(log[-2], "--gui-session --live --grab --timeout 0 --dkms-force --native-identity")
        self.assertFalse(self.window.wheel.isEnabled())
        self.window.stop_button.click()
        self.wait_for(lambda: self.window.status.text() == "Stopped")
        self.assertTrue(self.window.log.toPlainText().endswith("STOP"))
        self.assertTrue(self.window.wheel.isEnabled())

        self.window.wheel.setCurrentIndex(2)
        self.window.force.setCurrentIndex(2)
        self.window.start_button.click()
        self.wait_for(lambda: self.window.status.text() == "Ready")
        log = self.window.log.toPlainText().splitlines()
        self.assertEqual(log[-2], "--gui-session --live --grab --timeout 0 --dkms-force")
        self.window.close()
        self.wait_for(lambda: not self.window.isVisible())
        self.assertEqual(self.window.status.text(), "Stopped")
        self.assertEqual(self.window.log.toPlainText().splitlines().count("STOP"), 2)

    def test_bridge_error_preserves_output_and_allows_retry(self):
        self.probe.write_text("raise SystemExit('wheel unavailable')\n", encoding="utf-8")
        self.window.start_button.click()
        self.wait_for(lambda: self.window.status.text() == "Bridge failed")
        self.assertIn("wheel unavailable", self.window.log.toPlainText())
        self.assertTrue(self.window.start_button.isEnabled())
        self.assertFalse(self.window.stop_button.isEnabled())

    def test_wheel_check_has_no_bridge_start_and_copies_public_fields(self):
        self.write_probe(dict(self.report, serial="example-private-serial", devnode="/dev/hidraw0"))
        self.assertFalse(self.window.copy_report_button.isEnabled())
        self.window.check_button.click()
        self.assertFalse(self.window.start_button.isEnabled())
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Alpha Mini. Compatible output layout. Full force feedback available.")
        self.window.copy_report_button.click()
        self.assertEqual(json.loads(self.app.clipboard().text()), self.report)
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)
        self.assertEqual(self.window.log.toPlainText(), "")

    def test_startup_checks_once_without_a_wheel_and_allows_retry(self):
        self.write_probe({"error": IDENTIFICATION_ERROR}, exit_code=1)
        with patch("wheelbase_settings.read_settings") as read, \
                patch("simagic_ffb_gui.QApplication") as app, \
                patch("simagic_ffb_gui.BridgeWindow", return_value=self.window), \
                patch.object(self.window, "check_wheel", wraps=self.window.check_wheel) as check:
            app.return_value.exec.side_effect = lambda: self.wait_for(
                lambda: self.window.wheel_status.text() == "Wheel could not be identified")
            main(["--probe", str(self.probe), "--runner", str(self.runner)])
            check.assert_called_once_with(load_settings=True)
            read.assert_not_called()

        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)
        self.assertTrue(self.window.check_button.isEnabled())
        self.write_probe(self.report)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.compatibility_report == self.report)
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

    def test_startup_reads_verified_wheel_settings_once(self):
        report = dict(self.report, model="Alpha Ultimate", verified=True)
        self.write_probe(report)
        settings = SimpleNamespace(model=report["model"], firmware="v195", values={"max_angle": 900})
        page = self.window.wheelbase_settings
        with patch("wheelbase_settings.read_settings", return_value=settings) as read, \
                patch("wheelbase_settings.apply_settings") as apply, \
                patch("simagic_ffb_gui.QApplication") as app, \
                patch("simagic_ffb_gui.BridgeWindow", return_value=self.window):
            app.return_value.exec.side_effect = lambda: self.wait_for(lambda: page.firmware.text() == "v195")
            main(["--probe", str(self.probe), "--runner", str(self.runner)])
            self.assertEqual(page.inputs["max_angle"].value(), 900)
            self.check_wheel()
            read.assert_called_once_with()
            apply.assert_not_called()
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

    def test_compatible_alpha_defaults_to_full_force_in_gui_and_steam(self):
        self.check_wheel()
        self.assertIsNone(self.window.force.currentData())
        self.assertEqual(self.window.force.count(), 2)
        self.assertEqual(shlex.split(self.window.command.text()),
                         [str(self.runner), "--", "%command%"])
        self.window.start_button.click()
        self.wait_for(lambda: self.window.status.text() == "Ready")
        self.assertIn("--gui-session --live --grab --timeout 0 --dkms-force --native-identity",
                      self.window.log.toPlainText())
        self.window.stop_button.click()
        self.wait_for(lambda: self.window.status.text() == "Stopped")

    def test_wheel_check_preserves_the_optional_gain_limit(self):
        self.window.force.setCurrentIndex(self.window.force.findData("--trial"))
        self.check_wheel()
        self.assertEqual(self.window.force.currentData(), "--trial")
        self.assertEqual(shlex.split(self.window.command.text()),
                         [str(self.runner), "--trial", "--", "%command%"])

    def test_force_mapping_information_tracks_the_selection(self):
        for mapping, description in ((None, "full-range"), ("--trial", "20%")):
            with self.subTest(mapping=mapping):
                self.window.force.setCurrentIndex(self.window.force.findData(mapping))
                info = self.window.force_help
                self.assertFalse(self.window.force.toolTip())
                self.assertIn(description, info.toolTip())
                self.assertIn("default", info.accessibleDescription())
                with patch("setting_help.QToolTip.showText") as show:
                    info.click()
                self.assertIn(description, show.call_args.args[1])
        self.assertEqual(self.window.force.findData("--balanced"), -1)

    def test_wheel_check_blocks_compatibility_on_output_layout_mismatch(self):
        self.write_probe(dict(self.report, output_matches=False, trial_allowed=False), exit_code=1)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(),
                         "Alpha Mini. Output layout mismatch. Alpha compatibility unavailable.")
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

        self.write_probe(dict(self.report, model="Alpha Ultimate", verified=True))
        self.window.check_button.click()
        self.wait_for(lambda: self.window.start_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Alpha Ultimate. Verified compatibility.")
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

    def test_wheel_check_failure_can_be_copied_and_retried(self):
        self.write_probe({"error": "Access denied to /dev/input/by-id/example-private-serial"}, exit_code=1)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Wheel check failed")
        self.assertFalse(self.window.start_button.isEnabled())
        self.window.copy_report_button.click()
        self.assertEqual(json.loads(self.app.clipboard().text()), {"error": "Wheel check failed"})

        self.write_probe(self.report)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Alpha Mini. Compatible output layout. Full force feedback available.")

    def test_wheel_identification_error_is_shareable(self):
        self.write_probe({"error": IDENTIFICATION_ERROR}, exit_code=1)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Wheel could not be identified")
        self.window.copy_report_button.click()
        self.assertEqual(json.loads(self.app.clipboard().text()), {"error": IDENTIFICATION_ERROR})

    def test_automatic_refresh_coalesces_reconnect_and_preserves_wheelbase_edits(self):
        wheel = Path("/sys/devices/usb/wheel")
        initial = WheelConnection(((wheel, ("Alpha Mini", 10)),))
        reconnected = WheelConnection(((wheel, ("Alpha Mini", 11)),))
        settings = self.window.wheelbase_settings
        snapshot = SimpleNamespace(model="Alpha Mini", firmware="v195", values={"max_angle": 900})
        settings._show_snapshot(snapshot)
        settings.inputs["max_angle"].setValue(920)
        with (
            patch("simagic_ffb_gui.wheel_connection", return_value=initial) as observe,
            patch("simagic_ffb_gui.bridge_lock_held", return_value=False),
            patch.object(settings, "refresh") as refresh_settings,
        ):
            self.window.start_wheel_monitor()
            self.window.wheel_monitor.stop()
            self.check_wheel()
            with patch.object(self.window, "check_wheel", wraps=self.window.check_wheel) as check:
                self.window.poll_wheel()
                self.window.poll_wheel()
                check.assert_not_called()

                observe.return_value = WheelConnection(())
                self.window.poll_wheel()
                observe.return_value = reconnected
                self.window.poll_wheel()
                check.assert_not_called()

                self.window.poll_wheel()
                self.wait_for(lambda: self.window.copy_report_button.isEnabled())
                self.window.poll_wheel()
                check.assert_called_once_with()
        refresh_settings.assert_not_called()
        self.assertIs(settings._snapshot, snapshot)
        self.assertEqual(settings.inputs["max_angle"].value(), 920)

    def test_automatic_refresh_defers_until_external_bridge_releases_wheel(self):
        connected = WheelConnection(((Path("/sys/devices/usb/wheel"), ("Alpha Mini", 10)),))
        with (
            patch("simagic_ffb_gui.wheel_connection", return_value=WheelConnection(())) as observe,
            patch("simagic_ffb_gui.bridge_lock_held", return_value=True) as held,
            patch.object(self.window, "check_wheel") as check,
        ):
            self.window.start_wheel_monitor()
            self.window.wheel_monitor.stop()
            observe.return_value = connected
            self.window.poll_wheel()
            self.window.poll_wheel()
            check.assert_not_called()
            self.assertFalse(self.window.start_button.isEnabled())
            held.return_value = False
            self.window.poll_wheel()
            check.assert_called_once_with()

    def test_automatic_refresh_waits_for_input_device_nodes(self):
        devices = ((Path("/sys/devices/usb/wheel"), ("Alpha Mini", 10)),)
        with (
            patch("simagic_ffb_gui.wheel_connection", return_value=WheelConnection(())) as observe,
            patch("simagic_ffb_gui.bridge_lock_held", return_value=False),
            patch.object(self.window, "check_wheel") as check,
        ):
            self.window.start_wheel_monitor()
            self.window.wheel_monitor.stop()
            observe.return_value = WheelConnection(devices, waiting_for_nodes=True)
            self.window.poll_wheel()
            self.window.poll_wheel()
            check.assert_not_called()
            observe.return_value = WheelConnection(devices)
            self.window.poll_wheel()
            self.window.poll_wheel()
            check.assert_called_once_with()

    def test_automatic_refresh_updates_permission_and_disconnect_status(self):
        devices = ((Path("/sys/devices/usb/wheel"), ("Alpha Mini", 10)),)
        with (
            patch("simagic_ffb_gui.wheel_connection", return_value=WheelConnection(devices)) as observe,
            patch("simagic_ffb_gui.bridge_lock_held", return_value=False),
        ):
            self.window.start_wheel_monitor()
            self.window.wheel_monitor.stop()
            self.check_wheel()
            for permissions in (("uinput",), ()):
                observe.return_value = WheelConnection(devices, permissions)
                self.window.poll_wheel()
                self.window.poll_wheel()
                self.wait_for(lambda: self.window.copy_report_button.isEnabled())
                self.assertEqual(self.window.start_button.isEnabled(), not permissions)
            observe.return_value = WheelConnection(())
            self.window.poll_wheel()
            self.window.poll_wheel()
        self.assertEqual(self.window.wheel_status.text(), "No supported SIMAGIC wheel connected.")
        self.assertFalse(self.window.start_button.isEnabled())

    def test_close_cancels_in_progress_wheel_check(self):
        self.probe.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
        self.window.check_button.click()
        self.window.close()
        self.wait_for(lambda: not self.window.isVisible())
        self.assertEqual(self.window.wheel_check.state(), QProcess.ProcessState.NotRunning)


if __name__ == "__main__":
    unittest.main()
