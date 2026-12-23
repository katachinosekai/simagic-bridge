"""Exercise GTS lighting controls with a simulated wheel."""

from dataclasses import replace
from threading import Event, get_ident
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QScrollArea, QSpinBox

import gts_lighting
from gts_lighting_widget import GtsLightingWidget


class GtsLightingWidgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.blue = gts_lighting.LightingSnapshot(
            "Blue", "Pit Limiter", 0, (84, 86, 89, 91, 92, 93, 94, 96, 96), 96, True, None, (0, 0, 0), b"",
        )
        self.off = replace(self.blue, color="Off")
        self.read = Mock(return_value=self.blue)
        self.apply = Mock(return_value=self.off)
        self.enterContext(patch.multiple(gts_lighting, read_lighting=self.read, apply_lighting=self.apply))
        self.widget = GtsLightingWidget()
        self.widget.show()
        self.addCleanup(self.close_widget)

    def close_widget(self):
        self.wait_for(lambda: not self.widget.busy)
        self.widget.close()
        self.widget.deleteLater()
        self.app.processEvents()

    def wait_for(self, condition):
        deadline = monotonic() + 5
        while not condition() and monotonic() < deadline:
            self.app.processEvents()
            sleep(0.01)
        self.assertTrue(condition(), self.widget.status.text())

    def refresh(self):
        self.widget.refresh_button.click()
        self.wait_for(lambda: not self.widget.busy)

    def test_color_descriptions_are_available_on_information_buttons(self):
        for field, info in ((self.widget.current_color, self.widget.saved_color_help),
                            (self.widget.color, self.widget.color_help)):
            self.assertFalse(field.toolTip())
            self.assertIn("Upper right (B4)", info.accessibleDescription())
            self.assertTrue(info.isEnabled())

    def test_profile_mismatch_leaves_editing_disabled(self):
        self.read.side_effect = ValueError("The GTS lighting profile does not match the local enrollment")
        self.refresh()
        self.assertIn("Editing is disabled", self.widget.status.text())
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.assertFalse(any(marker.isEnabled() for marker in self.widget.wheel_map.markers.values()))

    def test_tab_entry_reads_when_available_and_preserves_draft(self):
        self.widget.set_available(False)
        self.widget.set_tab_active(True)
        self.read.assert_not_called()
        self.widget.set_available(True)
        self.wait_for(lambda: not self.widget.busy)
        self.read.assert_called_once_with()
        self.assertEqual(self.widget.color.currentText(), "Blue")

        self.widget.color.setCurrentText("Red")
        self.widget.set_tab_active(False)
        self.widget.set_tab_active(True)
        self.read.assert_called_once_with()
        self.assertEqual(self.widget.color.currentText(), "Red")

    def test_failing_tab_read_does_not_retry_on_availability_update(self):
        self.read.side_effect = PermissionError("wheel access denied")
        self.widget.set_tab_active(True)
        self.wait_for(lambda: not self.widget.busy)
        self.widget.set_available(True)
        self.read.assert_called_once_with()
        self.assertTrue(self.widget.refresh_button.isEnabled())
        self.assertIn("wheel access denied", self.widget.status.text())

    def test_rpm_mismatch_keeps_button_and_brightness_controls_available(self):
        snapshot = replace(self.blue, rpm_enrollment_mismatch=True)
        self.read.return_value = snapshot
        self.refresh()
        self.assertIn("RPM settings differ from the saved palette", self.widget.status.text())
        self.assertFalse(self.widget.redline_group.isVisible())
        self.assertFalse(any(stage.isEnabled() for stage in self.widget.rpm_thresholds))
        self.assertFalse(any(slider.isEnabled() for slider in self.widget.rpm_sliders))
        self.assertTrue(self.widget.effect.isEnabled())
        self.assertTrue(self.widget.brightness.isEnabled())
        self.widget.rpm_thresholds[0].setValue(80)
        self.widget.brightness.setValue(10)
        self.assertTrue(self.widget.apply_button.isEnabled())
        self.assertEqual(self.widget._changes(), {"brightness": 10})

    def test_initial_read_and_confirmed_apply_show_verified_color(self):
        self.read.assert_not_called()
        self.assertFalse(self.widget.color.isEnabled())
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.refresh()
        self.read.assert_called_once_with()
        self.assertEqual(self.widget.current_color.text(), "Blue")
        self.assertEqual(self.widget.color.currentText(), "Blue")
        self.assertEqual(
            [self.widget.color.itemText(i) for i in range(self.widget.color.count())],
            ["Red", "Orange", "Yellow", "Green", "Blue", "Cyan", "Purple", "White", "Off"],
        )
        self.assertIn("Upper right (B4)", self.widget.color_help.accessibleDescription())
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.widget.color.setCurrentText("Off")
        self.assertEqual(self.widget.current_color.text(), "Blue")
        self.apply.assert_not_called()

        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as question:
            self.widget.apply_button.click()
        self.apply.assert_not_called()
        self.assertIn("Upper right (B4) color from Blue to Off", question.call_args.args[2])
        self.assertEqual(question.call_args.args[-1], QMessageBox.StandardButton.Cancel)

        def confirm_dialog():
            dialog = self.app.activeModalWidget()
            dialog.button(QMessageBox.StandardButton.Apply).click()

        QTimer.singleShot(0, confirm_dialog)
        self.widget.apply_button.click()
        self.wait_for(lambda: not self.widget.busy)
        self.apply.assert_called_once_with(self.blue, color="Off")
        self.assertEqual(self.widget.current_color.text(), "Off")
        self.assertEqual(self.widget.color.currentText(), "Off")
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.assertIn("verified", self.widget.status.text())

    def test_refresh_reports_error_and_allows_retry(self):
        self.read.side_effect = [PermissionError("wheel access denied"), self.blue]
        self.refresh()
        self.assertIn("wheel access denied", self.widget.status.text())
        self.assertFalse(self.widget.color.isEnabled())
        self.refresh()
        self.assertEqual(self.widget.current_color.text(), "Blue")
        self.assertTrue(self.widget.color.isEnabled())

    def test_extended_edits_are_staged_and_confirmed_together(self):
        self.refresh()
        self.assertEqual(self.widget.effect.currentText(), "Pit Limiter")
        self.assertEqual(self.widget.brightness.value(), 0)
        stage = self.widget.rpm_thresholds[0]
        self.assertEqual(stage.value(), 84)
        self.widget.effect.setCurrentText("DRS")
        self.widget.brightness.setValue(10)
        stage.setValue(86)
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.assertIn("order and ties", self.widget.rpm_constraint.text())
        stage.setValue(81)
        self.assertTrue(self.widget.apply_button.isEnabled())
        self.assertFalse(self.widget.rpm_constraint.isVisible())
        thresholds = (81,) + self.blue.rpm_thresholds[1:]
        self.apply.return_value = replace(self.blue, effect="DRS", brightness=10, rpm_thresholds=thresholds)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Apply) as question:
            self.widget.apply_button.click()
        self.wait_for(lambda: not self.widget.busy)
        self.apply.assert_called_once_with(self.blue, effect="DRS", brightness=10, rpm_thresholds=thresholds)
        self.assertIn("RPM stage 1 from 84% to 81%", question.call_args.args[2])
        self.assertFalse(self.widget.apply_button.isEnabled())

    def test_refresh_can_discard_staged_color_without_writing(self):
        self.refresh()
        self.widget.color.setCurrentText("Red")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            self.widget.refresh_button.click()
        self.read.assert_called_once_with()
        self.assertEqual(self.widget.color.currentText(), "Red")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            self.refresh()
        self.assertEqual(self.read.call_count, 2)
        self.assertEqual(self.widget.color.currentText(), "Blue")
        self.apply.assert_not_called()

    def test_button_selector_keeps_each_color_and_effect_draft(self):
        static = gts_lighting.ButtonLighting("White", "Static")
        b4 = gts_lighting.ButtonLighting(self.blue.color, self.blue.effect)
        choices = gts_lighting.BUTTON_CHOICES
        snapshots = {name: static for name in choices}
        snapshots["B4"] = b4
        original = replace(self.blue, buttons=tuple(snapshots.values()))
        self.read.return_value = original
        self.refresh()
        self.assertEqual(self.widget.button.count(), 7)
        self.widget.wheel_map.markers["B1"].click()
        self.widget.color.setCurrentText("Red")
        self.widget.effect.setCurrentText("ABS")
        self.widget.button.setCurrentIndex(self.widget.button.findData("B4"))
        self.assertTrue(self.widget.wheel_map.markers["B4"].isChecked())
        self.widget.color.setCurrentText("Off")
        self.widget.wheel_map.markers["B1"].click()
        self.assertEqual(self.widget.current_color.text(), "White")
        self.assertEqual(self.widget.color.currentText(), "Red")
        self.assertEqual(self.widget.effect.currentText(), "ABS")
        self.assertIn("B1", self.widget.color_help.toolTip())
        setting = gts_lighting.ButtonLighting("Red", "ABS")
        snapshots["B1"] = setting
        snapshots["B4"] = replace(b4, color="Off")
        self.apply.return_value = replace(original, color="Off", buttons=tuple(snapshots.values()))

        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Apply) as question:
            self.widget.apply_button.click()
        self.wait_for(lambda: not self.widget.busy)
        self.apply.assert_called_once_with(original, color="Off", buttons={"B1": setting})
        for change in ("Lower right (B1) color from White to Red", "Lower right (B1) effect from Static to ABS", "Upper right (B4) color from Blue to Off"):
            self.assertIn(change, question.call_args.args[2])
        self.assertEqual(self.widget.button.currentText(), "Lower right (B1)")
        self.assertEqual(self.widget.current_color.text(), "Red")
        self.assertFalse(self.widget.apply_button.isEnabled())

    def test_rpm_palette_keeps_separate_drafts_for_each_led_and_redline(self):
        greens = (4,) * 9
        reds = (1,) * 9
        original = replace(self.blue, rpm_colors=greens, rpm_redline_colors=reds, rpm_redline_enabled=True)
        self.read.return_value = original
        self.refresh()
        self.assertTrue(self.widget.redline_group.isVisible())
        normal = self.widget.rpm_color_fields["rpm_colors"]
        redline = self.widget.rpm_color_fields["rpm_redline_colors"]
        self.assertEqual(len(normal), 9)
        self.assertEqual(len(redline), 9)
        names = [action.text() for action in normal[0].menu().actions()]
        self.assertEqual(names, list(gts_lighting.COLOR_CHOICES))
        normal[0].menu().actions()[names.index("Blue")].trigger()
        menu = redline[8].menu()
        opened = []

        def select_off():
            opened.append(menu.isVisible())
            menu.setActiveAction(menu.actions()[names.index("Off")])
            QTest.keyClick(menu, Qt.Key.Key_Return)
            menu.close()

        redline[8].setFocus()
        QTimer.singleShot(20, select_off)
        QTest.keyClick(redline[8], Qt.Key.Key_Space)
        self.assertEqual(opened, [True])
        self.assertEqual(normal[0].accessibleName(), "LED 1 normal color, Blue")
        self.assertEqual(normal[8].accessibleName(), "LED 9 normal color, Green")
        self.assertEqual(redline[0].accessibleName(), "LED 1 redline color, Red")
        self.assertEqual(redline[8].accessibleName(), "LED 9 redline color, Off")
        self.apply.assert_not_called()
        self.widget.redline_enabled.setChecked(False)
        self.widget.redline_threshold.setValue(94)
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.widget.redline_threshold.setValue(99)
        self.assertTrue(self.widget.apply_button.isEnabled())
        changes = {
            "rpm_colors": (5,) + greens[1:],
            "rpm_redline_colors": reds[:-1] + (9,),
            "rpm_redline_enabled": False,
            "rpm_redline_threshold": 99,
        }
        self.apply.return_value = replace(
            original, rpm_colors=changes["rpm_colors"], rpm_redline_colors=changes["rpm_redline_colors"],
            rpm_redline_enabled=False, rpm_redline=99,
        )
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Apply) as question:
            self.widget.apply_button.click()
        self.wait_for(lambda: not self.widget.busy)
        self.apply.assert_called_once_with(original, **changes)
        self.assertIn("LED 9 redline color from Red to Off", question.call_args.args[2])
        self.assertFalse(self.widget.apply_button.isEnabled())

    def test_sliders_and_percentage_fields_stage_the_same_changes(self):
        self.refresh()
        stage = self.widget.rpm_thresholds[0]
        slider = self.widget.rpm_sliders[0]
        self.assertEqual(slider.orientation(), Qt.Orientation.Vertical)
        self.assertEqual(slider.value(), 84)
        QTest.keyClick(slider, Qt.Key.Key_Down)
        self.assertEqual(stage.value(), 83)
        stage.lineEdit().selectAll()
        QTest.keyClicks(stage.lineEdit(), "81")
        QTest.keyClick(stage.lineEdit(), Qt.Key.Key_Return)
        self.assertEqual(slider.value(), 81)
        self.assertFalse(self.widget.redline_group.isVisible())
        self.assertTrue(all(field.isHidden() for field in self.widget.rpm_color_fields["rpm_colors"]))

        brightness = self.widget.brightness
        brightness_slider = self.widget.brightness_slider
        self.assertEqual(brightness_slider.orientation(), Qt.Orientation.Horizontal)
        self.assertEqual(brightness.buttonSymbols(), QSpinBox.ButtonSymbols.NoButtons)
        QTest.keyClick(brightness_slider, Qt.Key.Key_Right)
        self.assertEqual(brightness.value(), 1)
        brightness.setValue(25)
        self.assertEqual(brightness_slider.value(), 25)
        self.assertEqual(self.widget._changes(), {"brightness": 25, "rpm_thresholds": (81,) + self.blue.rpm_thresholds[1:]})
        self.assertTrue(self.widget.apply_button.isEnabled())
        self.apply.assert_not_called()

    def test_rpm_editor_fits_the_default_window_width_when_enrolled(self):
        self.read.return_value = replace(
            self.blue, rpm_colors=(4,) * 9, rpm_redline_colors=(1,) * 9, rpm_redline_enabled=True,
        )
        self.widget.resize(610, 565)
        self.refresh()
        self.app.processEvents()
        scroll = self.widget.findChild(QScrollArea)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        for swatch, slider, field in zip(self.widget.rpm_color_fields["rpm_colors"],
                                         self.widget.rpm_sliders, self.widget.rpm_thresholds):
            self.assertLess(swatch.y(), slider.y())
            self.assertLess(slider.y(), field.y())

    def test_failed_apply_requires_fresh_read_before_editing(self):
        self.refresh()
        self.widget.color.setCurrentText("Red")
        self.apply.side_effect = RuntimeError("readback did not match")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Apply):
            self.widget.apply_button.click()
        self.wait_for(lambda: not self.widget.busy)
        self.assertIn("readback did not match", self.widget.status.text())
        self.assertEqual(self.widget.current_color.text(), "—")
        self.assertFalse(self.widget.color.isEnabled())
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.refresh()
        self.assertTrue(self.widget.color.isEnabled())

    def test_read_runs_off_main_thread_and_availability_blocks_actions(self):
        release = Event()
        self.addCleanup(release.set)
        reads = []

        def delayed_read():
            reads.append(get_ident())
            release.wait(5)
            return self.blue

        self.read.side_effect = delayed_read
        busy_states = []
        self.widget.busy_changed.connect(busy_states.append)
        self.widget.refresh_button.click()
        self.wait_for(lambda: bool(reads))
        self.assertNotEqual(reads[0], get_ident())
        self.assertFalse(self.widget.refresh_button.isEnabled())
        self.widget.set_available(False)
        release.set()
        self.wait_for(lambda: not self.widget.busy)
        self.assertEqual(busy_states, [True, False])
        self.assertFalse(self.widget.refresh_button.isEnabled())
        self.assertFalse(self.widget.color.isEnabled())
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.widget.set_available(True)
        self.assertTrue(self.widget.refresh_button.isEnabled())
        self.assertTrue(self.widget.color.isEnabled())


if __name__ == "__main__":
    unittest.main()
