from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


class InstanceCard(QWidget):
    def __init__(self, instance_data, is_installed, parent=None):
        super().__init__(parent)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(10, 8, 10, 8)

        self.layout.setSpacing(3)
        self.name_label = QLabel()
        self.name_label.setStyleSheet("font-size: 15px; font-weight: bold;")

        self.info_label = QLabel()
        self.info_label.setStyleSheet("font-size: 12px; color: #a6adc8;")

        self.layout.addWidget(self.name_label)
        self.layout.addWidget(self.info_label)

        self.update_data(instance_data, is_installed)

    def update_data(self, data, is_installed):
        name = data["name"]
        loader = data.get("loader_type", "Vanilla")
        version = data.get("version")

        self.name_label.setText(
            self.name_label.fontMetrics().elidedText(name, Qt.ElideRight, 180)
        )
        self.info_label.setText(
            f"{loader}   {version}" + ("" if is_installed else "    ↓")
        )
