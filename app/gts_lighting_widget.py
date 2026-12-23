"""Native controls for the SIMAGIC GTS lighting profile."""

from functools import partial

from PySide6.QtCore import QObject, QRunnable, QSignalBlocker, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

import gts_lighting
from gts_wheel_map import GtsWheelMap, button_label
from setting_help import InfoButton, add_help_row


class _LightingResult(QObject):
    finished = Signal(object, object)


class _LightingJob(QRunnable):
    def __init__(self, action):
        super().__init__()
        self.action = action
        self.result = _LightingResult()

    def run(self):
        try:
            snapshot = self.action()
        except (OSError, ValueError, RuntimeError) as error:
            self.result.finished.emit(None, str(error) or type(error).__name__)
        else:
            self.result.finished.emit(snapshot, None)


class GtsLightingWidget(QWidget):
    busy_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self._snapshot = None
        self._job = None
        self._applying = False
        self._available = True
        self._read_on_entry = False
        self._palette_draft = {}
        self._button_saved = {}
        self._button_draft = {}

        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        settings = QVBoxLayout(body)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        button_group = QGroupBox("Wheel lighting")
        wheel_layout = QHBoxLayout(button_group)
        self.wheel_map = GtsWheelMap()
        self.wheel_map.button_selected.connect(self._select_button)
        wheel_layout.addWidget(self.wheel_map)
        fields = QWidget()
        form = QFormLayout(fields)
        wheel_layout.addWidget(fields, 1)
        self.brightness = QSpinBox(suffix="%", minimum=0, maximum=100)
        self.brightness.valueChanged.connect(self._update_controls)
        add_help_row(form, "&Brightness", self.brightness,
                     "Sets the overall brightness stored in the GTS lighting profile.")
        self.button = QComboBox()
        self.button.addItem(button_label("B4"), "B4")
        self.button.currentIndexChanged.connect(self._load_button)
        form.addRow("&Button", self.button)
        self.effect = QComboBox()
        self.effect.addItems(gts_lighting.EFFECT_CHOICES)
        self.effect.currentIndexChanged.connect(self._stage_button)
        self.current_color = QLabel("—", textFormat=Qt.TextFormat.PlainText)
        self.color = QComboBox()
        self.color.addItems(gts_lighting.COLOR_CHOICES)
        self.color.currentIndexChanged.connect(self._stage_button)
        self.effect_help = add_help_row(form, "&Effect assignment", self.effect, "")
        self.saved_color_help = add_help_row(form, "Saved color", self.current_color, "")
        self.color_help = add_help_row(form, "New &color", self.color, "")
        settings.addWidget(button_group)

        stage_group = QGroupBox("RPM stage thresholds")
        stages = QGridLayout(stage_group)
        self.rpm_thresholds = []
        for index in range(gts_lighting.RPM_STAGE_COUNT):
            stage = QSpinBox(suffix="%", minimum=0, maximum=100)
            label = QLabel(f"Stage {index + 1}")
            label.setBuddy(stage)
            row, column = divmod(index, 3)
            stages.addWidget(label, row, column * 3)
            stages.addWidget(stage, row, column * 3 + 1)
            stages.addWidget(InfoButton(label.text(),
                                        "Changes when the stage lights. Keep the existing order and ties."),
                             row, column * 3 + 2)
            stage.valueChanged.connect(self._update_controls)
            self.rpm_thresholds.append(stage)
        saved_redline_row = QWidget()
        saved_redline_layout = QHBoxLayout(saved_redline_row)
        saved_redline_layout.setContentsMargins(0, 0, 0, 0)
        self.saved_redline = QLabel("Saved redline —", textFormat=Qt.TextFormat.PlainText)
        saved_redline_layout.addWidget(self.saved_redline)
        saved_redline_layout.addWidget(InfoButton("Saved redline", "RPM threshold edits preserve the saved redline."))
        saved_redline_layout.addStretch()
        self.saved_redline_row = saved_redline_row
        stages.addWidget(saved_redline_row, 3, 0, 1, 9)
        self.rpm_constraint = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        stages.addWidget(self.rpm_constraint, 4, 0, 1, 9)
        settings.addWidget(stage_group)

        self.palette_group = QGroupBox("RPM light colors")
        palette = QFormLayout(self.palette_group)
        self.rpm_led = QComboBox()
        self.rpm_led.addItems([str(index + 1) for index in range(gts_lighting.RPM_STAGE_COUNT)])
        self.rpm_led.currentIndexChanged.connect(self._load_led_colors)
        palette.addRow("&LED", self.rpm_led)

        colors = QHBoxLayout()
        self.rpm_color_fields = {}
        for name, label, tooltip in (
            ("rpm_colors", "Normal", "Color used when this LED reaches its RPM stage."),
            ("rpm_redline_colors", "At redline", "Color used for this LED while the redline effect is active."),
        ):
            color = QComboBox()
            color.addItems(gts_lighting.COLOR_CHOICES)
            title = QLabel(label)
            title.setBuddy(color)
            colors.addWidget(title)
            colors.addWidget(color, 1)
            colors.addWidget(InfoButton(label, tooltip))
            self.rpm_color_fields[name] = color
            color.currentIndexChanged.connect(partial(self._stage_led_color, name))
        palette.addRow(colors)

        redline_options = QHBoxLayout()
        self.redline_enabled = QCheckBox("&Redline effect")
        self.redline_enabled.toggled.connect(self._update_controls)
        redline_options.addWidget(self.redline_enabled)
        redline_options.addWidget(InfoButton("Redline effect", "Uses the redline colors at the redline threshold."))
        threshold_label = QLabel("&Threshold")
        self.redline_threshold = QSpinBox(suffix="%", minimum=0, maximum=100)
        self.redline_threshold.valueChanged.connect(self._update_controls)
        threshold_label.setBuddy(self.redline_threshold)
        redline_options.addWidget(threshold_label)
        redline_options.addWidget(self.redline_threshold)
        redline_options.addWidget(InfoButton("Redline threshold",
                                             "Sets the threshold at or above the highest ordinary RPM stage."))
        palette.addRow(redline_options)
        self.palette_group.hide()
        settings.addWidget(self.palette_group)
        settings.addStretch()

        self.refresh_button = QPushButton("&Read lighting")
        self.refresh_button.clicked.connect(self.refresh)
        self.apply_button = QPushButton("&Apply lighting")
        self.apply_button.clicked.connect(self._apply)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.apply_button)
        layout.addLayout(actions)

        self.unavailable_note = QLabel(
            "Lighting controls are paused while the bridge or another wheel operation is running.", wordWrap=True,
        )
        layout.addWidget(self.unavailable_note)
        self.status = QLabel("Waiting to read the wheel lighting profile.",
                             textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.status.setAccessibleName("GTS lighting status")
        layout.addWidget(self.status)
        self._load_button()
        self._update_controls()

    @property
    def busy(self):
        return self._job is not None

    def set_available(self, available):
        self._available = available
        self._update_controls()
        self._read_when_available()

    def set_tab_active(self, active):
        self._read_on_entry = active and not self.busy
        self._read_when_available()

    def _read_when_available(self):
        if self._read_on_entry and self.refresh_button.isEnabled():
            self._read_on_entry = False
            if not self._changes():
                self._start(gts_lighting.read_lighting, applying=False)

    @property
    def _rpm_mismatch(self):
        return self._snapshot is not None and self._snapshot.rpm_enrollment_mismatch

    @Slot()
    def _load_button(self):
        button = self.button.currentData()
        saved = self._button_saved.get(button)
        draft = self._button_draft.get(button)
        self.current_color.setText(saved.color if saved else "—")
        with QSignalBlocker(self.color), QSignalBlocker(self.effect):
            self.color.setCurrentIndex(self.color.findText(draft.color) if draft else -1)
            self.effect.setCurrentIndex(self.effect.findText(draft.effect) if draft else -1)
        name = button_label(button)
        self.effect_help.set_help(f"Stores the lighting effect assigned to {name}.")
        self.saved_color_help.set_help(f"Shows the verified color read from {name}.")
        self.color_help.set_help(f"Sets the color for the lighting effect on {name}.")
        self._update_wheel_map()

    @Slot(str)
    def _select_button(self, button):
        self.button.setCurrentIndex(self.button.findData(button))
        self._update_wheel_map()

    def _update_wheel_map(self):
        selectable = self._button_saved if self._available and not self.busy else ()
        self.wheel_map.show_selection(self.button.currentData(), selectable)

    @Slot()
    def _stage_button(self):
        button = self.button.currentData()
        color, effect = self.color.currentText(), self.effect.currentText()
        if button in self._button_draft and color and effect:
            self._button_draft[button] = gts_lighting.ButtonLighting(color, effect)
            self._update_controls()

    @Slot()
    def _load_led_colors(self):
        index = self.rpm_led.currentIndex()
        if index < 0:
            return
        for name, field in self.rpm_color_fields.items():
            values = self._palette_draft.get(name)
            with QSignalBlocker(field):
                field.setCurrentIndex(values[index] - 1 if values else -1)

    def _stage_led_color(self, name, value):
        index = self.rpm_led.currentIndex()
        if name in self._palette_draft and index >= 0 and value >= 0:
            self._palette_draft[name][index] = value + 1
            self._update_controls()

    def _changes(self):
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        changes = {}
        b4 = self._button_draft["B4"]
        if b4.color != snapshot.color:
            changes["color"] = b4.color
        if snapshot.supports_extended_editing:
            if b4.effect != snapshot.effect:
                changes["effect"] = b4.effect
            buttons = {
                name: draft for name, draft in self._button_draft.items()
                if name != "B4" and draft != self._button_saved[name]
            }
            if buttons:
                changes["buttons"] = buttons
            brightness = self.brightness.value()
            if brightness != snapshot.brightness:
                changes["brightness"] = brightness
            if not self._rpm_mismatch:
                thresholds = tuple(stage.value() for stage in self.rpm_thresholds)
                if thresholds != snapshot.rpm_thresholds:
                    changes["rpm_thresholds"] = thresholds
        for name, draft in self._palette_draft.items():
            selected = tuple(draft)
            if selected != getattr(snapshot, name):
                changes[name] = selected
        if self._palette_draft:
            if self.redline_enabled.isChecked() != snapshot.rpm_redline_enabled:
                changes["rpm_redline_enabled"] = self.redline_enabled.isChecked()
            if self.redline_threshold.value() != snapshot.rpm_redline:
                changes["rpm_redline_threshold"] = self.redline_threshold.value()
        return changes

    @Slot()
    def _update_controls(self):
        available = self._available and not self.busy
        writable = available and self._snapshot is not None
        extended = writable and self._snapshot.supports_extended_editing
        self.unavailable_note.setVisible(not self._available and not self.busy)
        self.refresh_button.setEnabled(available)
        self.button.setEnabled(extended and len(self._button_saved) > 1)
        self._update_wheel_map()
        self.color.setEnabled(writable)
        self.effect.setEnabled(extended)
        self.brightness.setEnabled(extended)
        self.palette_group.setEnabled(extended and bool(self._palette_draft))
        for stage in self.rpm_thresholds:
            stage.setEnabled(extended and not self._rpm_mismatch)
        changes = self._changes() if writable else {}
        threshold_error = ""
        if "rpm_thresholds" in changes or "rpm_redline_threshold" in changes:
            try:
                thresholds = changes.get("rpm_thresholds", self._snapshot.rpm_thresholds)
                gts_lighting.validate_rpm_thresholds(self._snapshot, thresholds,
                                                      redline=changes.get("rpm_redline_threshold"))
            except ValueError as error:
                threshold_error = str(error)
        self.rpm_constraint.setText(threshold_error)
        self.rpm_constraint.setVisible(bool(threshold_error))
        self.apply_button.setEnabled(writable and bool(changes) and not threshold_error)

    @Slot()
    def refresh(self):
        if not self.refresh_button.isEnabled():
            return
        if self._changes():
            choice = QMessageBox.question(
                self, "Refresh GTS lighting", "Discard your changes and read the wheel lighting profile again?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if choice != QMessageBox.StandardButton.Discard:
                return
        if self.refresh_button.isEnabled():
            self._start(gts_lighting.read_lighting, applying=False)

    @Slot()
    def _apply(self):
        if not self.apply_button.isEnabled():
            return
        snapshot = self._snapshot
        changes = self._changes()
        summary = []
        if "effect" in changes:
            summary.append(f"{button_label('B4')} effect from {snapshot.effect} to {changes['effect']}")
        if "color" in changes:
            summary.append(f"{button_label('B4')} color from {snapshot.color} to {changes['color']}")
        for button, setting in changes.get("buttons", {}).items():
            previous = self._button_saved[button]
            if previous.color != setting.color:
                summary.append(f"{button_label(button)} color from {previous.color} to {setting.color}")
            if previous.effect != setting.effect:
                summary.append(f"{button_label(button)} effect from {previous.effect} to {setting.effect}")
        if "brightness" in changes:
            summary.append(f"Brightness from {snapshot.brightness}% to {changes['brightness']}%")
        if "rpm_thresholds" in changes:
            for index, (before, after) in enumerate(zip(snapshot.rpm_thresholds, changes["rpm_thresholds"])):
                if before != after:
                    summary.append(f"RPM stage {index + 1} from {before}% to {after}%")
        for name, label in (("rpm_colors", "normal"), ("rpm_redline_colors", "redline")):
            if name in changes:
                for index, (before, after) in enumerate(zip(getattr(snapshot, name), changes[name]), start=1):
                    if before != after:
                        colors = gts_lighting.COLOR_CHOICES
                        summary.append(f"LED {index} {label} color from {colors[before - 1]} to {colors[after - 1]}")
        if "rpm_redline_enabled" in changes:
            summary.append("Enable redline effect" if changes["rpm_redline_enabled"] else "Disable redline effect")
        if "rpm_redline_threshold" in changes:
            summary.append(f"Redline threshold from {snapshot.rpm_redline}% to {changes['rpm_redline_threshold']}%")
        choice = QMessageBox.question(
            self, "Apply GTS lighting",
            "Save these lighting changes to the wheel?\n\n" + "\n".join(summary),
            QMessageBox.StandardButton.Apply | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if choice == QMessageBox.StandardButton.Apply and self.apply_button.isEnabled():
            self._start(partial(gts_lighting.apply_lighting, snapshot, **changes), applying=True)

    def _start(self, action, *, applying):
        self._applying = applying
        self._job = _LightingJob(action)
        self._job.result.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self.status.setText(
            "Applying and verifying the wheel lighting settings…" if applying
            else "Reading the wheel lighting profile…"
        )
        self._update_controls()
        self.busy_changed.emit(True)
        QThreadPool.globalInstance().start(self._job)

    @Slot(object, object)
    def _finished(self, snapshot, error):
        self._snapshot = snapshot
        self._button_saved = {}
        if snapshot and snapshot.supports_extended_editing:
            self._button_saved = dict(zip(gts_lighting.BUTTON_CHOICES, snapshot.buttons or ()))
        if snapshot:
            self._button_saved["B4"] = gts_lighting.ButtonLighting(snapshot.color, snapshot.effect)
        self._button_draft = self._button_saved.copy()
        selected = self.button.currentData()
        with QSignalBlocker(self.button):
            self.button.clear()
            for button in self._button_saved or ("B4",):
                self.button.addItem(button_label(button), button)
            self.button.setCurrentIndex(self.button.findData(selected if selected in self._button_saved else "B4"))
        self._load_button()
        self._palette_draft = {}
        if (snapshot and not self._rpm_mismatch
                and snapshot.rpm_colors is not None and snapshot.rpm_redline_colors is not None):
            self._palette_draft = {
                "rpm_colors": list(snapshot.rpm_colors), "rpm_redline_colors": list(snapshot.rpm_redline_colors),
            }
        with QSignalBlocker(self.redline_enabled), QSignalBlocker(self.redline_threshold):
            self.redline_enabled.setChecked(bool(snapshot and snapshot.rpm_redline_enabled))
            self.redline_threshold.setValue(snapshot.rpm_redline if self._palette_draft else 0)
        self._load_led_colors()
        self.palette_group.setVisible(bool(self._palette_draft))
        self.brightness.setValue(snapshot.brightness if snapshot and snapshot.brightness is not None else 0)
        for index, stage in enumerate(self.rpm_thresholds):
            stage.setValue(snapshot.rpm_thresholds[index] if snapshot else 0)
        redline = f"{snapshot.rpm_redline}%" if snapshot and snapshot.rpm_redline <= 100 else "—"
        self.saved_redline.setText(f"Saved redline {redline}")
        self.saved_redline_row.setVisible(not self._palette_draft)
        self.refresh_button.setText("&Refresh" if snapshot else "&Read lighting")
        if error and self._applying:
            self.status.setText(
                f"Could not verify the applied lighting settings. {error}\n"
                "Read the wheel lighting profile to continue."
            )
        elif error == "The GTS lighting profile does not match the local enrollment":
            self.status.setText(
                "The wheel’s lighting profile could not be verified against the saved enrollment. "
                "Editing is disabled."
            )
        elif error:
            self.status.setText(f"Could not read the wheel lighting profile. {error}")
        elif not snapshot.supports_extended_editing:
            self.status.setText("The wheel profile supports color editing for Upper right (B4) only.")
        elif self._rpm_mismatch:
            self.status.setText(
                ("Lighting settings applied and verified on the wheel. " if self._applying else "")
                + "The wheel’s RPM settings differ from the saved palette. "
                "You can still edit button lighting and brightness."
            )
        elif self._applying:
            self.status.setText("Lighting settings applied and verified on the wheel.")
        else:
            self.status.setText("Lighting settings read from the wheel.")
        self._job = None
        self._update_controls()
        self.busy_changed.emit(False)
