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
from PySide6.QtWidgets import QApplication, QLabel

from simagic_ffb_gui import BridgeWindow, IDENTIFICATION_ERROR, main, steam_command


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
        self.assertIn("telemetry", game.toolTip())
        self.assertEqual(rpm_label.toolTip(), game.toolTip())
        self.assertIn("redline is unavailable", redline.toolTip())
        self.assertEqual(self.window.redline_label.toolTip(), redline.toolTip())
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
        self.assertEqual(log[-2], "--gui-session --live --grab --timeout 0")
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
        self.assertEqual(self.window.wheel_status.text(), "Alpha Mini. Compatible output layout, untested.")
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

    def test_alpha_compatibility_applies_to_local_and_steam_launches(self):
        self.assertFalse(self.window.use_game_gain.isEnabled())
        self.check_wheel()
        self.assertTrue(self.window.use_game_gain.isEnabled())
        self.assertFalse(self.window.use_game_gain.isChecked())
        self.assertEqual(shlex.split(self.window.command.text()),
                         [str(self.runner), "--alpha-local", "--", "%command%"])
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

        self.window.use_game_gain.click()
        self.assertTrue(self.window.use_game_gain.isChecked())
        self.assertEqual(shlex.split(self.window.command.text()),
                         [str(self.runner), "--alpha-local", "--", "%command%"])
        self.window.start_button.click()
        self.wait_for(lambda: self.window.status.text() == "Ready")
        self.assertFalse(self.window.use_game_gain.isEnabled())
        self.assertIn("--gui-session --live --grab --timeout 0 --alpha-local --native-identity",
                      self.window.log.toPlainText())
        self.assertNotIn("--dkms-force", self.window.log.toPlainText())
        self.window.stop_button.click()
        self.wait_for(lambda: self.window.status.text() == "Stopped")
        self.assertTrue(self.window.use_game_gain.isEnabled())
        self.window.use_game_gain.click()
        self.check_wheel()
        self.assertFalse(self.window.use_game_gain.isChecked())

    def test_saved_gain_survives_reopening_and_tracks_the_wheel_fingerprint(self):
        self.check_wheel()
        self.window.use_game_gain.click()
        self.close_window()
        self.window = BridgeWindow(self.probe, self.runner)
        self.window.show()
        self.assertFalse(self.window.use_game_gain.isChecked())
        self.check_wheel()
        self.assertTrue(self.window.use_game_gain.isChecked())
        self.assertEqual(self.window.force.currentData(), "--alpha-local")

        self.write_probe(dict(self.report, descriptor_sha256="b" * 64))
        self.check_wheel()
        self.assertFalse(self.window.use_game_gain.isChecked())
        self.write_probe(self.report)
        self.check_wheel()
        self.assertTrue(self.window.use_game_gain.isChecked())

    def test_wheel_check_preserves_explicit_mapping_until_gain_toggle_is_clicked(self):
        self.window.force.activated.emit(0)
        self.check_wheel()
        self.assertIsNone(self.window.force.currentData())
        self.window.use_game_gain.click()
        self.assertEqual(self.window.force.currentData(), "--alpha-local")

    def test_gain_save_failure_restores_checkbox_and_keeps_mapping(self):
        self.window.force.setCurrentIndex(self.window.force.findData("--balanced"))
        self.check_wheel()
        with patch("simagic_ffb_gui.set_local_gain", side_effect=OSError):
            self.window.use_game_gain.click()
        self.assertFalse(self.window.use_game_gain.isChecked())
        self.assertEqual(self.window.force.currentData(), "--balanced")
        self.assertIn("Could not save the game-controlled gain setting.", self.window.log.toPlainText())

    def test_force_mapping_tooltips_explain_each_choice_and_the_default(self):
        for mapping, description in (
            (None, "full-range"),
            ("--trial", "20%"),
            ("--balanced", "software limits"),
            ("--alpha-local", "reduced force by default"),
        ):
            with self.subTest(mapping=mapping):
                index = self.window.force.findData(mapping)
                tooltip = self.window.force.itemData(index, Qt.ItemDataRole.ToolTipRole)
                self.assertIn(description, tooltip)
                self.window.force.setCurrentIndex(index)
                self.assertIn(tooltip, self.window.force.toolTip())
                self.assertIn("leave DKMS selected", self.window.force.toolTip())
        self.assertEqual(self.window.force.currentText(), "Alpha Compatibility Force Test")

    def test_verified_wheel_check_preserves_default_mapping(self):
        self.write_probe(dict(self.report, model="Alpha Ultimate", verified=True))
        self.check_wheel()
        self.assertIsNone(self.window.force.currentData())

    def test_switching_to_verified_wheel_restores_the_automatic_default(self):
        self.check_wheel()
        self.assertEqual(self.window.force.currentData(), "--alpha-local")
        self.write_probe(dict(self.report, model="Alpha Ultimate", verified=True))
        self.check_wheel()
        self.assertIsNone(self.window.force.currentData())
        self.assertFalse(self.window.use_game_gain.isChecked())

    def test_alpha_compatibility_keeps_physical_wheel_hidden_for_steam(self):
        visible = self.window.wheel.findData("--virtual-identity")
        self.window.wheel.setCurrentIndex(visible)
        self.window.force.setCurrentIndex(self.window.force.findData("--alpha-local"))
        self.assertEqual(self.window.wheel.currentData(), "--hide-physical")
        self.assertFalse(self.window.wheel.model().item(visible).isEnabled())
        self.assertIn("--hide-physical --alpha-local -- %command%", self.window.command.text())

    def test_wheel_check_blocks_compatibility_on_output_layout_mismatch(self):
        self.write_probe(dict(self.report, output_matches=False, trial_allowed=False), exit_code=1)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(),
                         "Alpha Mini. Output layout mismatch. Alpha compatibility unavailable.")
        self.assertFalse(self.window.use_game_gain.isEnabled())
        self.assertTrue(self.window.start_button.isEnabled())
        self.window.force.setCurrentIndex(self.window.force.findData("--alpha-local"))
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
        self.assertFalse(self.window.use_game_gain.isEnabled())
        self.window.copy_report_button.click()
        self.assertEqual(json.loads(self.app.clipboard().text()), {"error": "Wheel check failed"})

        self.write_probe(self.report)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Alpha Mini. Compatible output layout, untested.")

    def test_wheel_identification_error_is_shareable(self):
        self.write_probe({"error": IDENTIFICATION_ERROR}, exit_code=1)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Wheel could not be identified")
        self.window.copy_report_button.click()
        self.assertEqual(json.loads(self.app.clipboard().text()), {"error": IDENTIFICATION_ERROR})

    def test_close_cancels_in_progress_wheel_check(self):
        self.probe.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
        self.window.check_button.click()
        self.window.close()
        self.wait_for(lambda: not self.window.isVisible())
        self.assertEqual(self.window.wheel_check.state(), QProcess.ProcessState.NotRunning)


if __name__ == "__main__":
    unittest.main()
