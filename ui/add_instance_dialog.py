# ui/add_instance_dialog.py
import json
import re
from contextlib import suppress
from pathlib import Path
from xml.etree.ElementTree import ParseError

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
)

from core.loaders import compatible_releases
from core.minecraft_runner import VERSIONS, MinecraftRunner
from utils.i18n import tr
from utils.settings import DATA_DIR, save_json


class VersionResult(QObject):
    loaded = Signal(str, list, bool)


class Versions(QRunnable):
    def __init__(self, loader, releases):
        super().__init__()
        self.loader = loader
        self.releases = releases
        self.result = VersionResult()

    def run(self):
        cache = Path(DATA_DIR, f"versions-{self.loader}.json")
        try:
            releases = self.releases or MinecraftRunner.get_vanilla_versions()
            versions = compatible_releases(self.loader, releases)
            if not versions:
                raise ValueError("Empty version list")
        except (OSError, ValueError, TypeError, KeyError, ParseError):
            versions = []
            if self.loader != "Vanilla":
                with suppress(OSError, ValueError):
                    saved = json.loads(cache.read_text("utf8"))
                    if isinstance(saved, list):
                        versions = [
                            v
                            for v in saved
                            if isinstance(v, str)
                            and re.fullmatch(r"[0-9]+(?:[.][0-9]+)+", v)
                        ]
            else:
                versions = [
                    p.name
                    for p in VERSIONS.glob("*")
                    if MinecraftRunner.is_version_installed(p.name)
                ]
            self.result.loaded.emit(self.loader, versions, False)
        else:
            if self.loader != "Vanilla":
                with suppress(OSError):
                    save_json(cache, versions)
            self.result.loaded.emit(self.loader, versions, True)


class AddInstanceDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Створити нову збірку", "New instance"))
        self.setFixedSize(540, 330)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        self.selected_data = None

        self.tasks = {}
        self.cache = {}
        self.preferred = None
        self.init_ui()
        self.loader_group.buttonToggled.connect(self.loader_changed)
        self.load_versions()

    def init_ui(self):
        layout = QVBoxLayout(self)

        # Назва
        form_layout = QFormLayout()
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText(tr("Наприклад, Виживання", "e.g. Survival"))
        form_layout.addRow(tr("Назва збірки:", "Instance name"), self.name_input)

        # Версія Minecraft
        self.version_combo = QComboBox()
        self.version_combo.addItem(tr("Завантаження версій...", "Loading versions…"))
        self.version_combo.setEnabled(False)
        form_layout.addRow(
            tr("Версія Minecraft:", "Minecraft version"), self.version_combo
        )

        # Тип завантажувача
        loader_label = QLabel(tr("Тип завантажувача:", "Mod loader"))
        self.loader_group = QButtonGroup(self)

        radio_layout = QHBoxLayout()

        for index, name in enumerate(
            ("Vanilla", "Forge", "Fabric", "NeoForge", "Quilt")
        ):
            radio = QRadioButton(name)
            radio.setChecked(index == 0)
            self.loader_group.addButton(radio, index)
            radio_layout.addWidget(radio)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.retry = QPushButton(tr("Повторити", "Retry"))
        self.retry.clicked.connect(self.load_versions)
        self.retry.hide()
        # Кнопки
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.cancel_btn = QPushButton(tr("Скасувати", "Cancel"))
        self.cancel_btn.clicked.connect(self.reject)

        self.create_btn = QPushButton(tr("Створити", "Create"))
        self.create_btn.setObjectName("playButton")
        self.create_btn.clicked.connect(self.create_instance)

        btn_layout.addWidget(self.cancel_btn)
        btn_layout.addWidget(self.create_btn)

        layout.addWidget(loader_label)
        layout.addLayout(radio_layout)
        layout.addLayout(form_layout)
        layout.addWidget(self.hint)
        layout.addWidget(self.retry)
        layout.addStretch()
        layout.addLayout(btn_layout)

    def loader_changed(self, _button, checked):
        if checked:
            self.load_versions()

    def load_versions(self):
        loader = self.loader_group.checkedButton().text()
        self.preferred = self.version_combo.currentData() or self.preferred
        self.version_combo.clear()
        self.version_combo.setEnabled(False)
        self.create_btn.setEnabled(False)
        self.retry.hide()
        self.hint.clear()
        if loader in self.cache:
            self.populate(loader, self.cache[loader], True)
            return
        self.version_combo.addItem(tr("Завантаження версій…", "Loading versions…"))
        if loader not in self.tasks:
            task = Versions(loader, self.cache.get("Vanilla"))
            self.tasks[loader] = task
            task.result.loaded.connect(self.populate)
            QThreadPool.globalInstance().start(task)

    def populate(self, loader, versions, online):
        self.tasks.pop(loader, None)
        if online and versions:
            self.cache[loader] = versions
        if loader != self.loader_group.checkedButton().text():
            return
        self.version_combo.clear()
        if not versions:
            self.hint.setText(
                tr(
                    f"Немає даних про сумісні версії {loader}. Спробуйте ще раз.",
                    f"No compatible versions found for {loader}. Try again.",
                )
            )
            self.retry.show()
            return
        if not online:
            self.hint.setText(
                tr("Офлайн • лише локальні версії", "Offline • installed versions only")
                if loader == "Vanilla"
                else tr(
                    "Останній збережений список. Для встановлення потрібен інтернет.",
                    "Showing saved versions. Installation requires internet access.",
                )
            )
            self.retry.show()
        if online:
            self.hint.setText(
                tr(
                    f"{loader} • доступних версій Minecraft — {len(versions)}",
                    f"{loader} • {len(versions)} available Minecraft versions",
                )
            )
        for version in versions:
            suffix = (
                tr("   •   гра встановлена", "   •   base game installed")
                if MinecraftRunner.is_version_installed(version)
                else ""
            )
            self.version_combo.addItem(version + suffix, version)
        if self.preferred in versions:
            self.version_combo.setCurrentIndex(versions.index(self.preferred))
        self.version_combo.setEnabled(bool(versions))
        self.create_btn.setEnabled(bool(versions))

    def create_instance(self):
        name = self.name_input.text().strip()
        if not name:
            QMessageBox.warning(
                self,
                tr("Помилка", "Error"),
                tr("Введіть назву збірки!", "Enter an instance name."),
            )
            return

        version = self.version_combo.currentData()
        if not version:
            return
        loader_type = self.loader_group.checkedButton().text()
        self.selected_data = {
            "name": name,
            "version": version,
            "loader_type": loader_type,
        }

        self.accept()
