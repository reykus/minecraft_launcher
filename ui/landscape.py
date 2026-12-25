from pathlib import Path

from PySide6.QtCore import Qt, QTime, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

ROOT = Path(__file__).resolve().parents[1]


class Landscape(QWidget):
    def __init__(self):
        super().__init__()
        self.art = QPixmap(str(ROOT / "assets" / "valley.png"))
        self.setMinimumHeight(230)
        self.dynamic = False
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.update)
        self.clock.start(60000)

    def theme(self, config):
        art = QPixmap(config.get("background", ""))
        if not art.isNull():
            self.art = art
        self.dynamic = config.get("dynamic", True)

    def paintEvent(self, event):
        painter = QPainter(self)
        if not self.art.isNull():
            size = self.art.size().scaled(self.size(), Qt.KeepAspectRatioByExpanding)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(
                (self.width() - size.width()) // 2,
                (self.height() - size.height()) // 2,
                size.width(),
                size.height(),
                self.art,
            )
        if self.dynamic:
            hour = QTime.currentTime().hour()
            if hour < 6 or hour >= 21:
                painter.fillRect(self.rect(), QColor(8, 16, 63, 132))
            elif hour < 9 or hour >= 17:
                painter.fillRect(self.rect(), QColor(238, 117, 43, 65))
        shade = QLinearGradient(0, 0, self.width(), 0)
        shade.setColorAt(0, QColor(7, 14, 18, 225))
        shade.setColorAt(0.42, QColor(7, 14, 18, 155))
        shade.setColorAt(0.8, Qt.transparent)
        painter.fillRect(self.rect(), shade)
