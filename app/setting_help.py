"""Accessible help buttons for settings."""

from html import escape

from PySide6.QtCore import QPoint, QRectF, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QToolButton, QToolTip, QWidget


class InfoButton(QToolButton):
    def __init__(self, label, help_text):
        super().__init__()
        self.setIcon(self._information_icon())
        self.setIconSize(QSize(16, 16))
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(f"{label.replace('&', '')} information")
        self.set_help(help_text)
        self.clicked.connect(self.show_help)

    def _information_icon(self):
        image = QPixmap(32, 32)
        image.setDevicePixelRatio(2)
        image.fill(Qt.GlobalColor.transparent)
        color = self.palette().color(QPalette.ColorRole.ButtonText)
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(color, 1.25))
            painter.drawEllipse(QRectF(1.5, 1.5, 13, 13))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QRectF(7.2, 4.2, 1.6, 1.6))
            painter.drawRoundedRect(QRectF(7.25, 7, 1.5, 4.7), 0.7, 0.7)
        return QIcon(image)

    def set_help(self, text):
        self.setAccessibleDescription(text)
        self.setToolTip(f"<p>{escape(text)}</p>")

    def show_help(self):
        QToolTip.showText(self.mapToGlobal(QPoint(0, self.height())), self.toolTip(), self)


def add_help_row(form, label, field, help_text):
    row = QWidget()
    fields = QHBoxLayout(row)
    fields.setContentsMargins(0, 0, 0, 0)
    fields.addWidget(field, 1)
    help_button = InfoButton(label, help_text)
    fields.addWidget(help_button)
    form.addRow(label, row)
    form.labelForField(row).setBuddy(field)
    return help_button
