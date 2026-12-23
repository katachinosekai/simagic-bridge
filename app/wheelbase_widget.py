"""Native controls for reading and changing settings on a SIMAGIC wheelbase."""

from functools import partial

from PySide6.QtCore import QObject, QRunnable, QSignalBlocker, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
    QMessageBox, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

import wheelbase_presets
import wheelbase_settings
import wheelbase_backups
from setting_help import InfoButton, add_help_row


FIRMWARE_DOWNLOAD_URL = "https://simagic.com/pages/download-center"
SETTING_GROUPS = (
    ("Steering", ("max_angle", "angle_lock", "angle_lock_strength", "wheel_rotation_speed")),
    ("Force feedback", ("ff_strength", "max_torque", "smoothness",
                        "feedback_detail", "feedback_frequency", "filter_level")),
    ("Mechanical effects", ("mechanical_centering", "mechanical_damper", "center_damper",
                            "mechanical_friction", "mechanical_inertia")),
    ("Game effects", ("game_centering", "game_damper", "game_friction", "game_inertia")),
)
SETTING_TOOLTIPS = {
    "max_angle": "Sets the wheelbase's full left-to-right steering range.",
    "angle_lock": "Sets the angle at which force feedback creates an end stop.",
    "angle_lock_strength": "Sets resistance and rebound at the steering stops. 0 Soft, 1 Normal, 2 Firm.",
    "wheel_rotation_speed": "Controls how fast the wheel can rotate in response to force feedback. "
                            "Lower values can improve stability at the cost of responsiveness.",
    "ff_strength": "Scales the force feedback sent by the game. Negative values reverse the force direction.",
    "max_torque": "Caps the peak output as a percentage of the Alpha Ultimate’s rated 23 N·m. "
                  "100% leaves the full rated output available.",
    "smoothness": "Smooths sudden changes in force feedback. Higher levels can reduce noise and soften "
                  "fine detail. 0 is off.",
    "feedback_detail": "Boosts road texture and suspension feedback. Higher values can increase noise and heat.",
    "feedback_frequency": "Controls force feedback upsampling. Higher levels increase interpolation "
                          "between game updates. 0 is off.",
    "filter_level": "Filters high-frequency noise from force feedback. "
                    "Higher values smooth the signal and may soften fine detail. 0 is off.",
    "mechanical_centering": "Adds a wheelbase spring that pulls the wheel back toward center.",
    "mechanical_damper": "Adds smooth resistance to wheel rotation to soften sharp force feedback.",
    "center_damper": "Adds damping near center as vehicle speed rises. Requires compatible game telemetry.",
    "mechanical_friction": "Adds steady resistance to wheel rotation. Higher values make the wheel harder to turn.",
    "mechanical_inertia": "Makes the wheel feel heavier and carry more momentum as it turns.",
    "game_centering": "Scales the spring force sent by the game. The default is 100%.",
    "game_damper": "Scales the damping effect sent by the game. The default is 100%.",
    "game_friction": "Scales the friction effect sent by the game. The default is 100%.",
    "game_inertia": "Scales the inertia effect sent by the game. The default is 100%.",
}


def _setting_suffix(key, value):
    if key == "max_torque":
        # Match SimPro's one-decimal readout, rounding half up.
        tenths = (23 * value + 5) // 10
        return f"% ({tenths // 10}.{tenths % 10} N·m)"
    return wheelbase_settings.SETTINGS[key][3]


class _WheelbaseResult(QObject):
    finished = Signal(object, object)


class _WheelbaseJob(QRunnable):
    def __init__(self, action):
        super().__init__()
        self.action = action
        self.result = _WheelbaseResult()

    def run(self):
        try:
            snapshot = self.action()
        except (OSError, ValueError, RuntimeError) as error:
            self.result.finished.emit(None, str(error) or type(error).__name__)
        else:
            self.result.finished.emit(snapshot, None)


class WheelbaseWidget(QWidget):
    busy_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self._snapshot = None
        self._job = None
        self._applying = False
        self._available = True
        self._read_status = "Refresh to read settings from the wheelbase."

        layout = QVBoxLayout(self)
        device_group = QGroupBox("Wheelbase")
        device_layout = QFormLayout(device_group)
        self.model = QLabel(textFormat=Qt.TextFormat.PlainText)
        self.firmware = QLabel(textFormat=Qt.TextFormat.PlainText)
        self.channel = QLabel(textFormat=Qt.TextFormat.PlainText)
        device_layout.addRow("Model", self.model)
        device_layout.addRow("Firmware version", self.firmware)
        device_layout.addRow("Wheel channel", self.channel)
        self.unverified_notice = QLabel(
            "Unverified firmware. Review changes carefully before applying.", wordWrap=True,
        )
        device_layout.addRow(self.unverified_notice)
        firmware_link = QLabel(f'<a href="{FIRMWARE_DOWNLOAD_URL}">Official SIMAGIC firmware downloads</a>')
        firmware_link.setOpenExternalLinks(True)
        firmware_link.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse |
                                              Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        device_layout.addRow(firmware_link)
        layout.addWidget(device_group)

        presets = QGroupBox("Local presets")
        presets_layout = QHBoxLayout(presets)
        self.preset = QComboBox()
        self.preset.setAccessibleName("Wheelbase preset")
        self.preset.currentIndexChanged.connect(self._update_controls)
        presets_layout.addWidget(self.preset, 1)
        self.load_preset = QPushButton("Load")
        self.load_preset.clicked.connect(self._load_preset)
        self.save_preset = QPushButton("Save as…")
        self.save_preset.clicked.connect(self._save_preset)
        self.delete_preset = QPushButton("Delete")
        self.delete_preset.clicked.connect(self._delete_preset)
        presets_layout.addWidget(self.load_preset)
        presets_layout.addWidget(InfoButton("Load preset", "Stage the selected preset for review before applying it."))
        presets_layout.addWidget(self.save_preset)
        presets_layout.addWidget(InfoButton("Save preset", "Save the displayed settings as a local preset."))
        presets_layout.addWidget(self.delete_preset)
        layout.addWidget(presets)

        settings_body = QWidget()
        settings_layout = QGridLayout(settings_body)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        settings_layout.setColumnStretch(0, 1)
        settings_layout.setColumnStretch(1, 1)
        self.inputs = {}
        self.setting_help = {}
        for index, (title, keys) in enumerate(SETTING_GROUPS):
            settings_group = QGroupBox(title)
            form = QFormLayout(settings_group)
            for key in keys:
                label, minimum, maximum, _ = wheelbase_settings.SETTINGS[key]
                field = QSpinBox()
                field.setKeyboardTracking(False)
                field.setRange(minimum, maximum)
                field.setAccessibleName(label)
                field.valueChanged.connect(self._edited)
                self.inputs[key] = field
                self.setting_help[key] = add_help_row(form, label, field, SETTING_TOOLTIPS[key])
            row, column = divmod(index, 2)
            settings_layout.addWidget(settings_group, row, column)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(settings_body)
        layout.addWidget(scroll, 1)

        self.refresh_button = QPushButton("&Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        self.apply_button = QPushButton("&Apply changes")
        self.apply_button.clicked.connect(self._apply)
        self.restore_button = QPushButton("Restore from &backup…")
        self.restore_button.clicked.connect(self._restore_backup)
        actions = QHBoxLayout()
        actions.addWidget(self.restore_button)
        actions.addWidget(InfoButton("Wheelbase backups",
                                     "A backup is saved before each write, including when restoring a backup."))
        actions.addStretch()
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.apply_button)
        layout.addWidget(QLabel(
            "Your settings are backed up before changes are applied, so you can restore them if needed.",
            wordWrap=True,
        ))
        layout.addLayout(actions)

        self.unavailable_note = QLabel("Wheelbase settings are paused while the bridge or wheel check is running.")
        self.unavailable_note.setWordWrap(True)
        layout.addWidget(self.unavailable_note)
        self.status = QLabel(self._read_status, textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.status.setAccessibleName("Wheelbase settings status")
        layout.addWidget(self.status)
        self._show_snapshot(None)
        self._update_controls()

    @property
    def busy(self):
        return self._job is not None

    def set_available(self, available):
        self._available = available
        self._update_controls()

    def _changes(self):
        if self._snapshot is None:
            return {}
        return {key: field.value() for key, field in self.inputs.items()
                if key in self._snapshot.values and field.value() != self._snapshot.values[key]}

    def _update_controls(self):
        available = self._available and not self.busy
        writable = available and self._snapshot is not None and getattr(self._snapshot, "writable", True)
        self.unavailable_note.setVisible(not self._available and not self.busy)
        self.refresh_button.setEnabled(available)
        self.apply_button.setEnabled(writable and bool(self._changes()))
        self.restore_button.setEnabled(writable)
        has_presets = self.preset.count() > 0
        self.preset.setEnabled(writable and has_presets)
        self.load_preset.setEnabled(writable and has_presets)
        self.delete_preset.setEnabled(writable and has_presets)
        self.save_preset.setEnabled(writable)
        for key, field in self.inputs.items():
            field.setEnabled(writable and key in self._snapshot.values)

    def _show_snapshot(self, snapshot):
        self._snapshot = snapshot
        self.model.setText(snapshot.model if snapshot else "—")
        self.firmware.setText((snapshot.firmware or "Unavailable") if snapshot else "—")
        self.unverified_notice.setVisible(
            snapshot is not None and getattr(snapshot, "writable", True)
            and not getattr(snapshot, "verified_firmware", True)
        )
        channel = getattr(snapshot, "wheel_channel", None)
        self.channel.setText(str(channel) if channel is not None else "—")
        for key, field in self.inputs.items():
            with QSignalBlocker(field):
                if snapshot is None or key not in snapshot.values:
                    field.setSuffix("")
                    field.clear()
                else:
                    value = snapshot.values[key]
                    field.setSuffix(_setting_suffix(key, value))
                    field.setValue(value)

    def _preset_call(self, operation, *args, **kwargs):
        return operation(self._snapshot.model, self._snapshot.firmware, *args,
                         firmware_number=getattr(self._snapshot, "_firmware_number", None), **kwargs)

    def _list_presets(self, selected=""):
        with QSignalBlocker(self.preset):
            self.preset.clear()
            if self._snapshot is not None and getattr(self._snapshot, "writable", True):
                self.preset.addItems(self._preset_call(wheelbase_presets.list_presets))
                if selected:
                    self.preset.setCurrentText(selected)
        self._update_controls()

    def _load_preset(self):
        if not self.load_preset.isEnabled():
            return
        name = self.preset.currentText()
        try:
            values = self._preset_call(wheelbase_presets.load_preset, name)
        except (OSError, ValueError) as error:
            self.status.setText(f"Could not load the preset. {error}")
            return
        for key, field in self.inputs.items():
            if key in self._snapshot.values:
                with QSignalBlocker(field):
                    value = values.get(key, self._snapshot.values[key])
                    field.setSuffix(_setting_suffix(key, value))
                    field.setValue(value)
        self._update_controls()
        self.status.setText(f"Preset ‘{name}’ loaded. Review the settings before applying." if self._changes()
                            else f"Preset ‘{name}’ matches the current settings.")

    def _save_preset(self):
        if not self.save_preset.isEnabled():
            return
        name, accepted = QInputDialog.getText(self, "Save wheelbase preset", "Preset name")
        if not accepted:
            return
        name = name.strip()
        values = {key: field.value() for key, field in self.inputs.items() if key in self._snapshot.values}
        try:
            try:
                self._preset_call(wheelbase_presets.save_preset, name, values)
            except FileExistsError:
                choice = QMessageBox.question(self, "Replace preset?", f"Replace the preset ‘{name}’?",
                                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                              QMessageBox.StandardButton.No)
                if choice != QMessageBox.StandardButton.Yes:
                    return
                self._preset_call(wheelbase_presets.save_preset, name, values, overwrite=True)
            self._list_presets(name)
        except (OSError, ValueError) as error:
            self.status.setText(f"Could not save the preset. {error}")
            return
        self.status.setText(f"Saved preset ‘{name}’.")

    def _delete_preset(self):
        if not self.delete_preset.isEnabled():
            return
        name = self.preset.currentText()
        choice = QMessageBox.question(self, "Delete preset?", f"Delete the preset ‘{name}’?",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if choice != QMessageBox.StandardButton.Yes:
            return
        try:
            self._preset_call(wheelbase_presets.delete_preset, name)
            self._list_presets()
        except (OSError, ValueError) as error:
            self.status.setText(f"Could not delete the preset. {error}")
            return
        self.status.setText(f"Deleted preset ‘{name}’.")

    @Slot()
    def _edited(self):
        torque = self.inputs["max_torque"]
        if self._snapshot is not None and "max_torque" in self._snapshot.values:
            torque.setSuffix(_setting_suffix("max_torque", torque.value()))
        self._update_controls()
        if self._changes():
            self.status.setText("Changes are ready to apply.")
        else:
            self.status.setText(self._read_status)

    @Slot()
    def refresh(self):
        if not self.refresh_button.isEnabled():
            return
        if self._changes():
            choice = QMessageBox.question(
                self, "Refresh wheelbase settings", "Discard unapplied changes and read the wheelbase again?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if choice != QMessageBox.StandardButton.Discard:
                return
        if self.refresh_button.isEnabled():
            self._start(wheelbase_settings.read_settings, applying=False)

    @Slot()
    def _apply(self):
        if not self.apply_button.isEnabled():
            return
        self._confirm_apply(self._changes(), restoring=False)

    @Slot()
    def _restore_backup(self):
        if not self.restore_button.isEnabled():
            return
        snapshot = self._snapshot
        try:
            names = wheelbase_backups.list_backups(snapshot)
            if not names:
                self.status.setText("No saved backups match this wheelbase and firmware.")
                return
            choices = {wheelbase_backups.backup_label(name): name for name in names}
            choice, accepted = QInputDialog.getItem(self, "Restore wheelbase settings",
                                                    "Select a backup", list(choices), editable=False)
            if not accepted or not self.restore_button.isEnabled() or self._snapshot is not snapshot:
                return
            values = wheelbase_backups.load_backup(snapshot, choices[choice])
        except (OSError, ValueError) as error:
            self.status.setText(f"Could not load the wheelbase backup. {error}")
            return
        changes = {key: value for key, value in values.items() if snapshot.values[key] != value}
        if not changes:
            self.status.setText("This backup matches the current wheelbase settings.")
            return
        self._confirm_apply(changes, restoring=True)

    def _confirm_apply(self, changes, *, restoring):
        snapshot = self._snapshot
        lines = []
        for key, value in changes.items():
            label = wheelbase_settings.SETTINGS[key][0]
            old_value = snapshot.values[key]
            lines.append(f"{label} — {old_value}{_setting_suffix(key, old_value)} → "
                         f"{value}{_setting_suffix(key, value)}")
        summary = "\n".join(lines)
        title = "Restore wheelbase settings" if restoring else "Apply wheelbase settings"
        action = "Restore these values on" if restoring else "Apply these changes to"
        allowed = self.restore_button if restoring else self.apply_button
        firmware_notice = ""
        if not getattr(snapshot, "verified_firmware", True):
            firmware_notice = f"Unverified firmware {snapshot.firmware}.\n\n"
        choice = QMessageBox.question(
            self, title,
            f"{firmware_notice}Keep hands clear of the wheel. {action} {snapshot.model}?\n\n{summary}",
            QMessageBox.StandardButton.Apply | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if choice == QMessageBox.StandardButton.Apply and allowed.isEnabled() and self._snapshot is snapshot:
            self._start(partial(wheelbase_settings.apply_settings, snapshot, changes), applying=True)

    def _start(self, action, *, applying):
        self._applying = applying
        self._job = _WheelbaseJob(action)
        self._job.result.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self.status.setText("Applying and reading back settings…" if applying else "Reading wheelbase settings…")
        self._update_controls()
        self.busy_changed.emit(True)
        QThreadPool.globalInstance().start(self._job)

    @Slot(object, object)
    def _finished(self, snapshot, error):
        self._job = None
        self._show_snapshot(snapshot)
        if error and self._applying:
            self._read_status = f"Could not verify applied settings. {error}\nRefresh to read the current settings."
        elif error:
            self._read_status = f"Could not read wheelbase settings. {error}"
        elif self._applying:
            self._read_status = "Settings applied and verified. The before-change backup was saved."
        elif not getattr(snapshot, "writable", True):
            self._read_status = "Basic settings read. Editing requires a matching USB layout and valid settings report."
        else:
            self._read_status = "Settings read from the wheelbase."
        self.status.setText(self._read_status)
        try:
            self._list_presets(self.preset.currentText())
        except (OSError, ValueError) as error:
            self.status.setText(f"{self._read_status} Could not list local presets. {error}")
            self._update_controls()
        self.busy_changed.emit(False)
