"""Front-view guide to the seven GTS lighting buttons."""

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QToolButton, QWidget


# Positions are viewed from the driver's seat. The hardware report uses B1–B7.
BUTTON_POSITIONS = {
    "B1": ("Lower right", 143, 132),
    "B2": ("Center right", 134, 111),
    "B3": ("Bottom", 100, 148),
    "B4": ("Upper right", 143, 71),
    "B5": ("Lower left", 57, 132),
    "B6": ("Center left", 66, 111),
    "B7": ("Upper left", 57, 71),
}


def button_label(button):
    return f"{BUTTON_POSITIONS[button][0]} ({button})"


class GtsWheelMap(QWidget):
    button_selected = Signal(str)

    def __init__(self):
        super().__init__()
        self.setAccessibleName("GTS wheel seen from the driver's seat")
        self.setMinimumSize(200, 200)
        self.markers = {}
        for button in BUTTON_POSITIONS:
            marker = QToolButton(self)
            marker.setText(button[1:])
            marker.setAccessibleName(button_label(button))
            marker.setToolTip(button_label(button))
            marker.setCheckable(True)
            marker.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            marker.setFixedSize(24, 24)
            marker.setStyleSheet(
                "QToolButton { border-radius: 12px; border: 1px solid #72849a; background: #f4f7fb; color: #182431; }"
                "QToolButton:checked { border: 2px solid #f4f7fb; background: #28568a; color: white; }"
                "QToolButton:disabled { border-color: #8794a2; background: #3c4856; color: #ccd7e2; }"
                "QToolButton:focus { border: 2px solid #71baf1; }"
            )
            marker.clicked.connect(lambda checked=False, name=button: self.button_selected.emit(name))
            self.markers[button] = marker

    def sizeHint(self):
        return QSize(216, 216)

    def show_selection(self, selected, selectable):
        for button, marker in self.markers.items():
            marker.setEnabled(button in selectable)
            marker.setChecked(button == selected)

    def _wheel_origin(self):
        return QPoint((self.width() - 200) // 2, (self.height() - 200) // 2)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        origin = self._wheel_origin()
        for button, (_, x, y) in BUTTON_POSITIONS.items():
            self.markers[button].move(origin + QPoint(x - 12, y - 12))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self._wheel_origin())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#333d49"), 16))
        painter.drawEllipse(QRectF(11, 11, 178, 178))
        painter.setPen(QPen(QColor("#758293"), 1))
        painter.drawEllipse(QRectF(3, 3, 194, 194))
        painter.drawEllipse(QRectF(19, 19, 162, 162))

        hub = QPainterPath()
        hub.moveTo(23, 86)
        hub.lineTo(43, 83)
        hub.lineTo(51, 60)
        hub.lineTo(149, 60)
        hub.lineTo(157, 83)
        hub.lineTo(177, 86)
        hub.lineTo(177, 103)
        hub.lineTo(157, 105)
        hub.lineTo(154, 139)
        hub.lineTo(113, 154)
        hub.lineTo(111, 184)
        hub.lineTo(89, 184)
        hub.lineTo(87, 154)
        hub.lineTo(46, 139)
        hub.lineTo(43, 105)
        hub.lineTo(23, 103)
        hub.closeSubpath()
        painter.setBrush(QColor("#3c4856"))
        painter.drawPath(hub)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#e26d62"))
        painter.drawRoundedRect(QRectF(96, 4, 8, 14), 2, 2)
        painter.setBrush(QColor("#91aec9"))
        for index in range(9):
            painter.drawEllipse(QRectF(78 + index * 5, 73, 3, 3))
