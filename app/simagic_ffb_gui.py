"""Configure and monitor the local SIMAGIC force-feedback bridge."""

import argparse
import codecs
import json
from pathlib import Path
import re
import shlex
import sys

from PySide6.QtCore import QProcess, QTimer, Qt
from PySide6.QtGui import QFontDatabase, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from gts_lighting_widget import GtsLightingWidget
from local_gain import local_gain_eligible, local_gain_enabled, set_local_gain
from update_widget import UpdateWidget
from wheelbase_widget import WheelbaseWidget


WHEEL_OPTIONS = (
    ("Native wheel identity", "--native-identity"),
    ("Legacy virtual (Steam hides physical wheel)", "--hide-physical"),
    ("Legacy virtual (Steam shows physical wheel)", "--virtual-identity"),
)
FORCE_OPTIONS = (
    ("DKMS", None),
    ("DKMS trial (20% gain)", "--trial"),
    ("Balanced", "--balanced"),
    ("Alpha Compatibility Force Test", "--alpha-local"),
)
FORCE_TOOLTIPS = {
    None: "Normal full-range force feedback with gain controlled by the game.",
    "--trial": "DKMS-style force feedback with a temporary 20% wheelbase gain ceiling.",
    "--balanced": "Lighter force feedback with fixed software limits on steering force and damping.",
    "--alpha-local": "Uses reduced force by default to test compatible Alpha-series wheelbases.",
}
FORCE_DEFAULT_HINT = "If you're unsure, leave DKMS selected on a verified wheel."
PROTON_OPTIONS = (
    ("Logging", "PROTON_LOG=1", "Write a Proton log for this Steam game."),
    ("OpenGL fallback (WineD3D)", "PROTON_USE_WINED3D=1",
     "Use WineD3D to translate Direct3D 9, 10, and 11 to OpenGL."),
    ("Disable Fsync", "PROTON_NO_FSYNC=1", "Disable futex-based synchronization in Proton."),
    ("Disable NTSync", "PROTON_NO_NTSYNC=1", "Disable the NTSync kernel interface in Proton."),
    ("Disable Xalia", "PROTON_USE_XALIA=0", "Disable Xalia's controller navigation for Windows menus and dialogs."),
)
GTS_RPM_OPTIONS = (
    ("Off", None),
    ("Assetto Corsa", "ac"),
)
COMPATIBILITY_MODELS = ("Alpha", "Alpha Mini", "Alpha Ultimate")
IDENTIFICATION_ERROR = ("Could not identify a single original SIMAGIC Alpha-series wheelbase. "
                        "Check normal USB mode and device read access.")
CHECK_TIMEOUT_MS = 5000
STOP_GRACE_MS = 3000


def default_runner(script):
    adjacent = script.with_name("simagic-ffb-run")
    installed = Path.home() / ".local/bin/simagic-ffb-run"
    if installed.is_file() and installed.resolve() == adjacent.resolve():
        return installed
    return adjacent


def steam_command(runner, wheel, force, *, mangohud, gamemode, obs, proton_options=(),
                  gts_rpm=None, gts_max_rpm=None):
    words = ["MANGOHUD=1"] if mangohud else []
    words.extend(proton_options)
    # Split Steam's placeholder at a shell quote boundary if it appears in the path.
    runner_word = '"%"command%'.join(shlex.quote(part) for part in str(runner).split("%command%"))
    words.append(runner_word)
    if wheel != "--native-identity":
        words.append(wheel)
    if force is not None:
        words.append(force)
    if gts_rpm is not None:
        words.extend(("--gts-rpm", gts_rpm))
    if gts_rpm == "ac" and gts_max_rpm:
        words.extend(("--gts-max-rpm", str(gts_max_rpm)))
    words.append("--")
    if gamemode:
        words.append("gamemoderun")
    if obs:
        words.append("obs-gamecapture")
    words.append("%command%")
    return " ".join(words)


def probe_arguments(probe, wheel, force):
    arguments = [str(probe), "--gui-session", "--live", "--grab", "--timeout", "0"]
    if force in (None, "--trial"):
        arguments.append("--dkms-force")
    if force in ("--trial", "--alpha-local"):
        arguments.append(force)
    if wheel == "--native-identity":
        arguments.append(wheel)
    return arguments


def public_compatibility_report(report):
    """Keep only the documented fields that are safe to share."""
    if not isinstance(report, dict) or report.get("model") not in COMPATIBILITY_MODELS:
        raise ValueError("Invalid wheel model")
    if report.get("usb_id") != "0483:0522":
        raise ValueError("Invalid USB ID")
    safe_report = {"model": report["model"], "usb_id": report["usb_id"]}
    for key, pattern in (("usb_revision", r"[0-9a-f]{4}"),
                         ("descriptor_sha256", r"[0-9a-f]{64}")):
        value = report.get(key)
        if value is not None and (not isinstance(value, str) or not re.fullmatch(pattern, value)):
            raise ValueError(f"Invalid {key}")
        safe_report[key] = value
    for key in ("verified", "output_matches", "trial_allowed"):
        if not isinstance(report.get(key), bool):
            raise ValueError(f"Invalid {key}")
        safe_report[key] = report[key]
    return safe_report


class BridgeWindow(QWidget):
    def __init__(self, probe, runner):
        super().__init__()
        self.probe = probe
        self.runner = runner
        self.closing = False
        self.stopping = False
        self.pending_line = ""
        self.decoder = self.new_decoder()
        self.compatibility_report = None
        self.force_selected = False
        self.load_settings_after_check = False

        self.bridge = QProcess(self)
        self.bridge.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.bridge.started.connect(self.bridge_started)
        self.bridge.readyReadStandardOutput.connect(self.read_bridge_log)
        self.bridge.errorOccurred.connect(self.bridge_error)
        self.bridge.finished.connect(self.bridge_finished)
        self.stop_timer = QTimer(self, singleShot=True)
        self.stop_timer.timeout.connect(self.terminate_bridge)
        self.kill_timer = QTimer(self, singleShot=True)
        self.kill_timer.timeout.connect(self.kill_bridge)
        self.wheel_check = QProcess(self)
        self.wheel_check.finished.connect(self.wheel_check_finished)
        self.wheel_check.errorOccurred.connect(self.wheel_check_error)
        self.check_timer = QTimer(self, singleShot=True)
        self.check_timer.timeout.connect(self.wheel_check.kill)

        self.setWindowTitle("SIMAGIC FFB Bridge")
        self.resize(640, 620)
        tabs = QTabWidget()
        QVBoxLayout(self).addWidget(tabs)
        bridge_tab = QWidget()
        tabs.addTab(bridge_tab, "Bridge")
        layout = QVBoxLayout(bridge_tab)
        self.wheelbase_settings = WheelbaseWidget()
        tabs.addTab(self.wheelbase_settings, "Wheelbase Settings")
        self.gts_lighting = GtsLightingWidget()
        tabs.addTab(self.gts_lighting, "GTS Lighting")
        self.app_updates = UpdateWidget()
        tabs.addTab(self.app_updates, "Updates")

        local_group = QGroupBox("Bridge")
        local_layout = QFormLayout(local_group)
        self.wheel = self.make_combo(WHEEL_OPTIONS)
        self.force = self.make_combo(FORCE_OPTIONS)
        for index in range(self.force.count()):
            self.force.setItemData(index, FORCE_TOOLTIPS[self.force.itemData(index)],
                                   Qt.ItemDataRole.ToolTipRole)
        local_layout.addRow("&Wheel identity", self.wheel)
        local_layout.addRow("&Force mapping", self.force)
        local_layout.labelForField(self.force).setToolTip(FORCE_DEFAULT_HINT)
        self.wheel_status = QLabel("Wheel compatibility unchecked")
        self.wheel_status.setAccessibleName("Wheel compatibility status")
        self.wheel_status.setWordWrap(True)
        self.check_button = QPushButton("C&heck wheel")
        self.check_button.clicked.connect(self.check_wheel)
        self.copy_report_button = QPushButton("Copy compatibility report")
        self.copy_report_button.clicked.connect(self.copy_compatibility_report)
        check_actions = QHBoxLayout()
        check_actions.addWidget(self.wheel_status, 1)
        check_actions.addWidget(self.check_button)
        check_actions.addWidget(self.copy_report_button)
        local_layout.addRow(check_actions)

        self.use_game_gain = QCheckBox("Use game-controlled gain")
        self.use_game_gain.clicked.connect(self.change_local_gain)
        local_layout.addRow(self.use_game_gain)
        self.gain_help = QLabel(
            "For unofficially supported Alpha wheels. After the Alpha Compatibility Force Test works, "
            "turn this on for the full force feedback range on the next launch.")
        self.gain_help.setWordWrap(True)
        local_layout.addRow(self.gain_help)

        self.status = QLabel("Stopped")
        self.status.setAccessibleName("Bridge status")
        self.start_button = QPushButton("&Start")
        self.start_button.clicked.connect(self.start_bridge)
        self.stop_button = QPushButton("S&top")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_bridge)
        actions = QHBoxLayout()
        actions.addWidget(self.status, 1)
        actions.addWidget(self.start_button)
        actions.addWidget(self.stop_button)
        local_layout.addRow(actions)
        layout.addWidget(local_group)

        helpers_group = QGroupBox("Steam Helpers")
        helpers_layout = QVBoxLayout(helpers_group)
        self.mangohud = QCheckBox("MangoHud")
        self.gamemode = QCheckBox("GameMode")
        self.obs = QCheckBox("OBS Game Capture")
        for option in (self.mangohud, self.gamemode, self.obs):
            option.toggled.connect(self.update_command)
            helpers_layout.addWidget(option)
        helpers_layout.addStretch()

        proton_group = QGroupBox("Proton Options")
        proton_layout = QGridLayout(proton_group)
        self.proton_options = {}
        for index, (label, assignment, tooltip) in enumerate(PROTON_OPTIONS):
            option = QCheckBox(label)
            option.setToolTip(tooltip)
            option.toggled.connect(self.update_command)
            row, column = divmod(index, 2)
            proton_layout.addWidget(option, row, column)
            self.proton_options[assignment] = option

        launch_options = QHBoxLayout()
        launch_options.addWidget(helpers_group)
        launch_options.addWidget(proton_group, 1)
        layout.addLayout(launch_options)

        self.gts_rpm_game = self.make_combo(GTS_RPM_OPTIONS)
        rpm_label = QLabel("GTS &RPM lights")
        rpm_label.setBuddy(self.gts_rpm_game)
        self.gts_rpm_game.setToolTip("Uses game telemetry to drive the GTS shift LEDs at the wheel's saved thresholds "
                                    "and trigger supported button effects.")
        rpm_label.setToolTip(self.gts_rpm_game.toolTip())
        self.gts_max_rpm = QSpinBox()
        self.gts_max_rpm.setRange(0, 30000)
        self.gts_max_rpm.setSpecialValueText("Automatic")
        self.gts_max_rpm.setSuffix(" RPM")
        self.gts_max_rpm.setToolTip("Sets the RPM that counts as 100% for the shift LEDs "
                                    "when the car's redline is unavailable in Assetto Corsa.")
        self.redline_label = QLabel("&Fallback redline")
        self.redline_label.setBuddy(self.gts_max_rpm)
        self.redline_label.setToolTip(self.gts_max_rpm.toolTip())
        rpm_options = QHBoxLayout()
        rpm_options.addWidget(rpm_label)
        rpm_options.addWidget(self.gts_rpm_game, 1)
        rpm_options.addWidget(self.redline_label)
        rpm_options.addWidget(self.gts_max_rpm)
        layout.addLayout(rpm_options)

        self.command = QLineEdit(readOnly=True)
        self.command.setAccessibleName("Steam launch command")
        self.command.setMinimumWidth(0)
        command_label = QLabel("Steam &launch command")
        command_label.setBuddy(self.command)
        self.copy_button = QPushButton("&Copy")
        self.copy_button.clicked.connect(self.copy_command)
        copy_row = QHBoxLayout()
        copy_row.addWidget(command_label)
        copy_row.addWidget(self.command, 1)
        copy_row.addWidget(self.copy_button)
        layout.addLayout(copy_row)

        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=2000)
        self.log.setAccessibleName("Bridge log")
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.log.setStyleSheet("QPlainTextEdit { background: #181b20; color: #e1e5eb; }")
        log_label = QLabel("Bridge &log")
        log_label.setBuddy(self.log)
        layout.addWidget(log_label)
        layout.addWidget(self.log, 1)
        self.wheel.currentIndexChanged.connect(self.update_command)
        self.force.currentIndexChanged.connect(self.update_command)
        self.gts_rpm_game.currentIndexChanged.connect(self.update_command)
        self.gts_max_rpm.valueChanged.connect(self.update_command)
        self.force.activated.connect(self.mark_force_selected)
        self.bridge.stateChanged.connect(self.update_actions)
        self.wheel_check.stateChanged.connect(self.update_actions)
        self.wheelbase_settings.busy_changed.connect(self.update_actions)
        self.gts_lighting.busy_changed.connect(self.update_actions)
        self.app_updates.busy_changed.connect(self.update_actions)
        self.update_command()

    @staticmethod
    def new_decoder():
        return codecs.getincrementaldecoder("utf-8")(errors="replace")

    @staticmethod
    def make_combo(options):
        combo = QComboBox()
        for label, argument in options:
            combo.addItem(label, argument)
        return combo

    def update_command(self):
        detail = self.force.currentData(Qt.ItemDataRole.ToolTipRole)
        self.force.setToolTip(f"{detail}\n\n{FORCE_DEFAULT_HINT}")
        alpha_compatibility = self.force.currentData() == "--alpha-local"
        visible = self.wheel.findData("--virtual-identity")
        self.wheel.model().item(visible).setEnabled(not alpha_compatibility)
        if alpha_compatibility and self.wheel.currentIndex() == visible:
            self.wheel.setCurrentIndex(self.wheel.findData("--hide-physical"))
            return
        proton_options = [assignment for assignment, option in self.proton_options.items()
                          if option.isChecked()]
        gts_rpm = self.gts_rpm_game.currentData()
        self.gts_max_rpm.setEnabled(gts_rpm == "ac")
        self.redline_label.setEnabled(gts_rpm == "ac")
        command = steam_command(self.runner, self.wheel.currentData(), self.force.currentData(),
                                mangohud=self.mangohud.isChecked(),
                                gamemode=self.gamemode.isChecked(), obs=self.obs.isChecked(),
                                proton_options=proton_options, gts_rpm=gts_rpm,
                                gts_max_rpm=self.gts_max_rpm.value())
        self.command.setText(command)
        self.command.setCursorPosition(0)
        self.copy_button.setText("&Copy")
        self.update_actions()

    def update_actions(self):
        processes_idle = all(process.state() == QProcess.ProcessState.NotRunning
                             for process in (self.bridge, self.wheel_check))
        controls_available = processes_idle and not self.app_updates.busy and not self.closing
        self.wheelbase_settings.set_available(controls_available and not self.gts_lighting.busy)
        self.gts_lighting.set_available(controls_available and not self.wheelbase_settings.busy)
        idle = controls_available and not self.wheelbase_settings.busy and not self.gts_lighting.busy
        alpha_compatibility = self.force.currentData() == "--alpha-local"
        compatibility_blocked = (alpha_compatibility and self.compatibility_report is not None
                                 and self.compatibility_report.get("trial_allowed") is not True)
        self.start_button.setEnabled(idle and not self.closing and not compatibility_blocked)
        self.check_button.setEnabled(idle and not self.closing)
        self.copy_report_button.setEnabled(self.compatibility_report is not None
                                           and self.wheel_check.state() == QProcess.ProcessState.NotRunning)
        self.use_game_gain.setEnabled(idle and not self.closing and self.compatibility_report is not None
                                      and local_gain_eligible(self.compatibility_report))

    def mark_force_selected(self):
        self.force_selected = True

    def change_local_gain(self, enabled):
        try:
            set_local_gain(self.compatibility_report, enabled)
        except (OSError, ValueError):
            self.use_game_gain.setChecked(local_gain_enabled(self.compatibility_report))
            self.append_log("Could not save the game-controlled gain setting.")
            return
        self.mark_force_selected()
        self.force.setCurrentIndex(self.force.findData("--alpha-local"))

    def copy_command(self):
        QApplication.clipboard().setText(self.command.text())
        self.copy_button.setText("Copied")

    def check_wheel(self, *, load_settings=False):
        if not self.check_button.isEnabled():
            return
        self.load_settings_after_check = load_settings
        self.wheel_status.setText("Checking wheel…")
        self.wheel_status.setToolTip("")
        self.copy_report_button.setText("Copy compatibility report")
        self.check_timer.start(CHECK_TIMEOUT_MS)
        self.wheel_check.start(sys.executable, [str(self.probe), "--compatibility-report"])

    def show_compatibility_result(self, label, report):
        load_settings = self.load_settings_after_check
        self.load_settings_after_check = False
        self.wheel_status.setText(label)
        self.wheel_status.setToolTip(report.get("error", ""))
        self.compatibility_report = report
        gain_eligible = local_gain_eligible(report)
        self.use_game_gain.setChecked(gain_eligible and local_gain_enabled(report))
        if gain_eligible and not self.force_selected and self.force.currentData() is None:
            self.force.setCurrentIndex(self.force.findData("--alpha-local"))
        elif report.get("verified") and not self.force_selected and self.force.currentData() == "--alpha-local":
            self.force.setCurrentIndex(self.force.findData(None))
        self.update_actions()
        if self.closing:
            QTimer.singleShot(0, self.close)
        elif load_settings and report.get("verified") and report.get("trial_allowed"):
            self.wheelbase_settings.refresh()

    def wheel_check_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.check_timer.stop()
            self.show_compatibility_result("Could not start wheel check",
                                           {"error": "Could not start wheel check"})

    def wheel_check_finished(self, exit_code, exit_status):
        self.check_timer.stop()
        try:
            if exit_status != QProcess.ExitStatus.NormalExit:
                raise ValueError("Wheel check did not exit normally")
            result = json.loads(bytes(self.wheel_check.readAllStandardOutput()))
            if isinstance(result, dict) and result.get("error") == IDENTIFICATION_ERROR:
                self.show_compatibility_result("Wheel could not be identified", {"error": IDENTIFICATION_ERROR})
                return
            report = public_compatibility_report(result)
            if exit_code and report["trial_allowed"]:
                raise ValueError("Wheel check failed")
        except ValueError:
            self.show_compatibility_result("Wheel check failed", {"error": "Wheel check failed"})
            return
        model = report["model"]
        if not report["trial_allowed"] and not report["output_matches"]:
            label = f"{model}. Output layout mismatch. Alpha compatibility unavailable."
        elif not report["trial_allowed"]:
            label = f"{model}. Alpha compatibility unavailable."
        elif report["verified"]:
            label = f"{model}. Verified compatibility."
        else:
            label = f"{model}. Compatible output layout, untested."
        self.show_compatibility_result(label, report)

    def copy_compatibility_report(self):
        if self.compatibility_report is not None:
            QApplication.clipboard().setText(json.dumps(self.compatibility_report, indent=2))
            self.copy_report_button.setText("Report copied")

    def start_bridge(self):
        if not self.start_button.isEnabled():
            return
        self.pending_line = ""
        self.decoder = self.new_decoder()
        self.stopping = False
        self.status.setText("Starting…")
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.wheel.setEnabled(False)
        self.force.setEnabled(False)
        self.append_log("Starting local bridge…")
        arguments = probe_arguments(self.probe, self.wheel.currentData(), self.force.currentData())
        self.bridge.start(sys.executable, arguments)

    def bridge_started(self):
        if self.stopping:
            self.bridge.closeWriteChannel()

    def stop_bridge(self):
        if self.stopping or self.bridge.state() == QProcess.ProcessState.NotRunning:
            return
        self.stopping = True
        self.status.setText("Stopping…")
        self.stop_button.setEnabled(False)
        if self.bridge.state() == QProcess.ProcessState.Running:
            self.bridge.closeWriteChannel()
        self.stop_timer.start(STOP_GRACE_MS)

    def terminate_bridge(self):
        if self.bridge.state() != QProcess.ProcessState.NotRunning:
            self.append_log("Bridge did not stop after closing stdin. Sending SIGTERM.")
            self.bridge.terminate()
            self.kill_timer.start(STOP_GRACE_MS)

    def kill_bridge(self):
        if self.bridge.state() != QProcess.ProcessState.NotRunning:
            self.append_log("Bridge did not exit after SIGTERM. Sending SIGKILL.")
            self.bridge.kill()

    def append_log(self, line):
        scroll = self.log.verticalScrollBar()
        follow = scroll.value() == scroll.maximum()
        self.log.appendPlainText(line)
        if follow:
            self.log.moveCursor(QTextCursor.MoveOperation.End)

    def read_bridge_log(self, *, final=False):
        payload = bytes(self.bridge.readAllStandardOutput())
        decoded = self.pending_line + self.decoder.decode(payload, final=final)
        lines = decoded.split("\n")
        self.pending_line = lines.pop()
        if final and self.pending_line:
            lines.append(self.pending_line)
            self.pending_line = ""
        if lines:
            lines = [line.removesuffix("\r") for line in lines]
            self.append_log("\n".join(lines))
            if not self.stopping and any(line == "READY" or " READY name=" in line for line in lines):
                self.status.setText("Ready")

    def bridge_error(self, error):
        self.append_log(self.bridge.errorString())
        if error == QProcess.ProcessError.FailedToStart:
            self.reset_controls("Could not start")

    def bridge_finished(self, exit_code, exit_status):
        self.read_bridge_log(final=True)
        if exit_status == QProcess.ExitStatus.CrashExit:
            self.append_log("Bridge exited unexpectedly.")
            self.reset_controls("Bridge failed")
        elif exit_code != 0:
            self.append_log(f"Bridge exited with status {exit_code}.")
            self.reset_controls("Bridge failed")
        else:
            self.reset_controls("Stopped")

    def reset_controls(self, status):
        self.stop_timer.stop()
        self.kill_timer.stop()
        self.stopping = False
        self.status.setText(status)
        self.stop_button.setEnabled(False)
        self.wheel.setEnabled(True)
        self.force.setEnabled(True)
        self.update_actions()
        if self.closing:
            QTimer.singleShot(0, self.close)

    def closeEvent(self, event):
        if self.wheelbase_settings.busy or self.gts_lighting.busy or self.app_updates.busy:
            event.ignore()
            return
        if all(process.state() == QProcess.ProcessState.NotRunning
               for process in (self.bridge, self.wheel_check)):
            super().closeEvent(event)
        else:
            event.ignore()
            self.closing = True
            self.stop_bridge()
            if self.wheel_check.state() != QProcess.ProcessState.NotRunning:
                self.wheel_check.kill()


def absolute_path(value):
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("provide an absolute path")
    return path


def main(argv=None):
    script = Path(__file__).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=absolute_path, default=script.with_name("wheel_probe.py"))
    parser.add_argument("--runner", type=absolute_path, default=default_runner(script))
    arguments = parser.parse_args(argv)
    app = QApplication([sys.argv[0]])
    window = BridgeWindow(arguments.probe, arguments.runner)
    window.show()
    window.check_wheel(load_settings=True)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
