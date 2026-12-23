"""Manual release updates for the Simagic Bridge window."""

from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout

from app_updater import UpdateError, Updater


class UpdateWidget(QGroupBox):
    busy_changed = Signal(bool)

    def __init__(self):
        super().__init__("Updates")
        self.updater = None
        self.release = None
        self.busy = False
        self.restart_required = False
        self.result = SimpleQueue()

        self.version_label = QLabel()
        self.status_label = QLabel()
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.check_button = QPushButton("Check for updates")
        self.update_button = QPushButton("Update")
        self.check_button.clicked.connect(self.check_updates)
        self.update_button.clicked.connect(self.confirm_update)

        buttons = QHBoxLayout()
        buttons.addWidget(self.check_button)
        buttons.addWidget(self.update_button)
        buttons.addStretch()
        layout = QVBoxLayout(self)
        layout.addWidget(self.version_label)
        layout.addWidget(self.status_label)
        layout.addLayout(buttons)

        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self.poll_result)

        directory = Path(__file__).resolve().parent.parent
        try:
            self.updater = Updater(directory)
        except UpdateError as error:
            self.version_label.setText("Simagic Bridge")
            self.status_label.setText(str(error))
        else:
            self.version_label.setText(f"Running version {self.updater.build.version}")
            if not self.updater.build.github_repo:
                self.status_label.setText("This build has no GitHub release repository configured.")
            elif not self.updater.managed():
                self.status_label.setText("See the README for instructions to set up a managed installation.")
            else:
                self.status_label.hide()
        self.refresh_buttons()

    def refresh_buttons(self):
        enabled = (not self.busy and not self.restart_required
                   and self.updater is not None and bool(self.updater.build.github_repo))
        self.check_button.setEnabled(enabled)
        self.update_button.setEnabled(enabled and self.release is not None
                                      and self.updater.managed())

    def set_status(self, message):
        self.status_label.setText(message)
        self.status_label.show()

    def start(self, operation, action):
        self.busy = True
        self.refresh_buttons()
        self.busy_changed.emit(True)

        def work():
            try:
                value = action()
            except UpdateError as error:
                self.result.put((operation, None, str(error)))
            except Exception:
                self.result.put((operation, None, "The update operation could not finish. Try again."))
            else:
                self.result.put((operation, value, None))

        Thread(target=work, name=f"simagic-update-{operation}", daemon=True).start()
        self.timer.start()

    def check_updates(self):
        if not self.check_button.isEnabled():
            return
        self.release = None
        self.set_status("Checking GitHub for updates…")
        self.start("check", self.updater.check)

    def confirm_update(self):
        if not self.update_button.isEnabled():
            return
        release = self.release
        answer = QMessageBox.question(
            self, "Install Simagic Bridge update?",
            f"Download and install version {release.version} from {self.updater.build.github_repo}?\n\n"
            "Restart Simagic Bridge after installation. Your previous version will be kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.set_status(f"Downloading and verifying version {release.version}…")
            self.start("install", lambda: self.updater.install(release))

    def poll_result(self):
        try:
            operation, value, error = self.result.get_nowait()
        except Empty:
            return
        self.timer.stop()
        if error is not None:
            self.set_status(error)
        elif operation == "install":
            self.set_status(f"Installed version {self.release.version}. Restart Simagic Bridge to use it.")
            self.restart_required = True
            self.release = None
        elif value is None:
            self.set_status("You’re running the latest release.")
        else:
            self.release = value
            message = f"Version {value.version} is available."
            if not self.updater.managed():
                message += " See the README for instructions to set up a managed installation."
            self.set_status(message)
        self.busy = False
        self.refresh_buttons()
        self.busy_changed.emit(False)
