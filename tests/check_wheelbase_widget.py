"""Exercise the Wheelbase Settings panel without connecting to a wheel."""

from html import unescape
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QInputDialog, QLabel, QMessageBox

import wheelbase_settings
import wheelbase_presets
import wheelbase_backups
from wheelbase_widget import FIRMWARE_DOWNLOAD_URL, WheelbaseWidget


class WheelbaseWidgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        config = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {"XDG_CONFIG_HOME": config}))
        values = {key: (minimum + maximum) // 2
                  for key, (_, minimum, maximum, _) in wheelbase_settings.SETTINGS.items()}
        self.snapshot = SimpleNamespace(model="Alpha Ultimate", firmware="v195", values=values)
        self.read = Mock(return_value=self.snapshot)
        self.apply = Mock()
        patches = patch.multiple(wheelbase_settings, read_settings=self.read, apply_settings=self.apply)
        patches.start()
        self.addCleanup(patches.stop)
        self.widget = WheelbaseWidget()
        self.widget.show()
        self.addCleanup(self.close_widget)
        self.key = next(iter(values))
        self.field = self.widget.inputs[self.key]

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

    def test_setting_descriptions_are_available_on_information_buttons(self):
        self.assertEqual(self.widget.inputs.keys(), wheelbase_settings.SETTINGS.keys())
        for key, field in self.widget.inputs.items():
            with self.subTest(setting=key):
                info = self.widget.setting_help[key]
                self.assertFalse(field.toolTip())
                self.assertTrue(info.accessibleDescription())
                self.assertIn(info.accessibleDescription(), unescape(info.toolTip()))
                self.assertTrue(info.isEnabled())

    def test_refresh_reads_model_firmware_and_values_without_writing(self):
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.assertFalse(self.field.isEnabled())
        self.read.assert_not_called()
        self.refresh()
        self.read.assert_called_once_with()
        self.apply.assert_not_called()
        self.assertEqual(self.widget.model.text(), "Alpha Ultimate")
        self.assertEqual(self.widget.firmware.text(), "v195")
        self.assertTrue(self.field.isEnabled())
        self.assertEqual({key: field.value() for key, field in self.widget.inputs.items()}, self.snapshot.values)
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.assertTrue(any(FIRMWARE_DOWNLOAD_URL in label.text() and label.openExternalLinks()
                            for label in self.widget.findChildren(QLabel)))

    def test_cancel_and_apply_staged_edit_with_readback(self):
        self.refresh()
        new_value = self.field.value() + 1
        self.field.setValue(new_value)
        self.apply.assert_not_called()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as question:
            self.widget.apply_button.click()
        self.apply.assert_not_called()
        label, _, _, suffix = wheelbase_settings.SETTINGS[self.key]
        self.assertIn(label, question.call_args.args[2])
        self.assertIn(f"{self.snapshot.values[self.key]}{suffix} → {new_value}{suffix}", question.call_args.args[2])
        self.assertEqual(question.call_args.args[-1], QMessageBox.StandardButton.Cancel)
        self.assertEqual(self.field.value(), new_value)

        readback_values = dict(self.snapshot.values, **{self.key: new_value})
        self.apply.return_value = SimpleNamespace(model="Alpha Ultimate", firmware="v195", values=readback_values)

        def confirm_dialog():
            dialog = self.app.activeModalWidget()
            dialog.button(QMessageBox.StandardButton.Apply).click()

        QTimer.singleShot(0, confirm_dialog)
        self.widget.apply_button.click()
        self.wait_for(lambda: not self.widget.busy)
        self.apply.assert_called_once_with(self.snapshot, {self.key: new_value})
        self.assertEqual(self.widget.firmware.text(), "v195")
        self.assertEqual(self.field.value(), new_value)
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.assertIn("verified", self.widget.status.text())

    def test_refresh_only_discards_staged_edits_after_confirmation(self):
        self.refresh()
        value = self.field.value()
        self.field.setValue(value + 1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            self.widget.refresh_button.click()
        self.read.assert_called_once_with()
        self.assertEqual(self.field.value(), value + 1)
        self.assertTrue(self.widget.apply_button.isEnabled())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            self.refresh()
        self.assertEqual(self.read.call_count, 2)
        self.assertEqual(self.field.value(), value)
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.apply.assert_not_called()

    def test_restore_shows_backup_changes_and_uses_the_normal_apply_path(self):
        self.snapshot._firmware_number = 18196
        self.snapshot.firmware = "v196"
        self.snapshot.verified_firmware = False
        self.snapshot.writable = True
        self.snapshot.identity = SimpleNamespace(usb_revision="0210", descriptor_sha256="a" * 64)
        backed_up_values = self.snapshot.values | {self.key: self.snapshot.values[self.key] + 1}
        backup_snapshot = SimpleNamespace(**(vars(self.snapshot) | {"values": backed_up_values}))
        name = wheelbase_backups.save_backup(backup_snapshot)
        self.refresh()
        self.assertTrue(self.widget.unverified_notice.isVisible())
        self.assertTrue(self.field.isEnabled())
        self.assertTrue(self.widget.restore_button.isEnabled())
        self.apply.return_value = backup_snapshot
        with (patch.object(QInputDialog, "getItem", return_value=(wheelbase_backups.backup_label(name), True)),
              patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as confirm):
            self.widget.restore_button.click()
            self.apply.assert_not_called()
            self.assertIn("Unverified firmware v196", confirm.call_args.args[2])
            self.assertIn(wheelbase_settings.SETTINGS[self.key][0], confirm.call_args.args[2])
            confirm.return_value = QMessageBox.StandardButton.Apply
            self.widget.restore_button.click()
            self.wait_for(lambda: not self.widget.busy)
        self.apply.assert_called_once_with(self.snapshot, {self.key: backed_up_values[self.key]})
        self.assertEqual(self.field.value(), backed_up_values[self.key])

    def test_failed_apply_requires_a_new_snapshot_before_editing(self):
        self.refresh()
        self.field.setValue(self.field.value() + 1)
        self.apply.side_effect = RuntimeError("wheel disconnected")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Apply):
            self.widget.apply_button.click()
        self.wait_for(lambda: not self.widget.busy)
        self.assertIn("wheel disconnected", self.widget.status.text())
        self.assertFalse(self.field.isEnabled())
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.refresh()
        self.assertTrue(self.field.isEnabled())

    def test_read_error_allows_retry(self):
        self.read.side_effect = [PermissionError("permission denied"), self.snapshot]
        self.refresh()
        self.assertIn("permission denied", self.widget.status.text())
        self.assertFalse(self.field.isEnabled())
        self.refresh()
        self.assertEqual(self.widget.firmware.text(), self.snapshot.firmware)
        self.assertTrue(self.field.isEnabled())

    def test_named_preset_saves_and_loads_edited_values_without_writing(self):
        self.refresh()
        changed = self.field.value() + 1
        self.field.setValue(changed)
        values = {"max_torque": 95, "smoothness": 2, "feedback_frequency": 8}
        for key, value in values.items():
            self.widget.inputs[key].setValue(value)
        with patch.object(QInputDialog, "getText", return_value=("Practice", True)):
            self.widget.save_preset.click()
        self.assertEqual(self.widget.preset.currentText(), "Practice")
        self.field.setValue(self.snapshot.values[self.key])
        for key in values:
            self.widget.inputs[key].setValue(self.snapshot.values[key])
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.widget.load_preset.click()
        self.assertEqual(self.field.value(), changed)
        for key, value in values.items():
            self.assertEqual(self.widget.inputs[key].value(), value)
        self.assertTrue(self.widget.apply_button.isEnabled())
        self.apply.assert_not_called()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.widget.delete_preset.click()
        self.assertEqual(self.widget.preset.count(), 0)
        self.apply.assert_not_called()

    def test_older_preset_uses_live_alpha_values_for_missing_settings(self):
        wheelbase_presets.save_preset("Alpha Ultimate", "v195", "Older preset", {self.key: 900})
        self.refresh()
        torque = self.widget.inputs["max_torque"]
        self.assertEqual(torque.suffix(), "% (11.5 N·m)")
        for key, value in {"max_torque": 95, "smoothness": 2, "feedback_frequency": 8}.items():
            self.widget.inputs[key].setValue(value)
        self.assertEqual(torque.suffix(), "% (21.9 N·m)")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as question:
            self.widget.apply_button.click()
        self.assertIn("50% (11.5 N·m) → 95% (21.9 N·m)", question.call_args.args[2])
        self.widget.load_preset.click()
        self.assertEqual(self.widget._changes(), {self.key: 900})
        self.assertEqual(torque.suffix(), "% (11.5 N·m)")
        self.apply.assert_not_called()

    def test_in_flight_read_leaves_the_gui_responsive_and_prevents_other_actions(self):
        release_read = Event()
        self.addCleanup(release_read.set)
        worker_ids = []

        def delayed_read():
            worker_ids.append(get_ident())
            release_read.wait(5)
            return self.snapshot

        self.read.side_effect = delayed_read
        states = []
        self.widget.busy_changed.connect(states.append)
        self.widget.refresh_button.click()
        self.wait_for(lambda: bool(worker_ids))
        self.assertNotEqual(worker_ids[0], get_ident())
        self.assertEqual(states, [True])
        self.assertFalse(self.widget.refresh_button.isEnabled())
        self.assertFalse(self.widget.apply_button.isEnabled())
        self.widget.set_available(False)
        release_read.set()
        self.wait_for(lambda: not self.widget.busy)
        self.assertEqual(states, [True, False])
        self.assertFalse(self.widget.refresh_button.isEnabled())
        self.assertFalse(self.field.isEnabled())
        self.widget.set_available(True)
        self.assertTrue(self.widget.refresh_button.isEnabled())
        self.assertTrue(self.field.isEnabled())


if __name__ == "__main__":
    unittest.main()
