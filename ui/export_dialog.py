from pathlib import Path

from PySide6.QtCore import QMimeData, QStandardPaths, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from utils.i18n import tr


class ExportDialog(QDialog):
    def __init__(self, data, parent=None):
        super().__init__(parent)
        self.data = data
        self.setWindowTitle(tr("Експорт збірки", "Export instance"))
        self.setMinimumWidth(495)
        self.resize(540, 480)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 22, 24, 22)
        box.setSpacing(12)
        name = QLabel(data["name"])
        name.setTextFormat(Qt.PlainText)
        name.setObjectName("brand")
        name.setWordWrap(True)
        box.addWidget(name)
        box.addWidget(
            QLabel(
                f"Minecraft {data['version']}    •    {data['loader_type']} {data.get('loader_version', '')}"
            )
        )
        self.format_box = QComboBox()
        self.format_box.addItem("Modrinth  (.mrpack)", ".mrpack")
        self.format_box.addItem("Modern MC  (.zip)", ".zip")
        box.addWidget(self.format_box)
        self.description = QLabel()
        self.description.setWordWrap(True)
        self.description.setObjectName("muted")
        box.addWidget(self.description)
        self.format_box.currentIndexChanged.connect(self.explain)
        self.explain()
        title = QLabel(
            tr("Разом з активними модами додати", "Include alongside enabled mods")
        )
        title.setObjectName("accent")
        box.addWidget(title)
        self.choices = {}
        for dirs, text, checked in [
            (
                ("config", "defaultconfigs"),
                tr("Налаштування модів", "Mod settings"),
                True,
            ),
            (
                ("scripts", "kubejs"),
                tr("Скрипти та рецепти", "Scripts and recipes"),
                True,
            ),
            (
                ("resourcepacks", "shaderpacks"),
                tr("Ресурспаки та шейдери", "Resource packs and shaders"),
                True,
            ),
            ((), tr("Вимкнені моди", "Disabled mods"), False),
        ]:
            widget = QCheckBox(text)
            widget.setChecked(checked)
            self.choices[dirs] = widget
            box.addWidget(widget)
        box.addStretch()
        note = QLabel(
            tr(
                "Світи, список серверів, журнали й особисті налаштування гри не входять до архіву. Перевірте конфігурації модів на приватні дані перед передаванням.",
                "Worlds, server lists, logs and personal game options are excluded. Check mod configurations for private information before sharing.",
            )
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        box.addWidget(note)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton(tr("Скасувати", "Cancel"))
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        save = QPushButton(tr("Зберегти як…", "Save as…"))
        save.setObjectName("playButton")
        save.setDefault(True)
        save.clicked.connect(self.choose)
        row.addWidget(save)
        box.addLayout(row)

    def explain(self):
        if self.format_box.currentData() == ".zip":
            text = tr(
                "Усі вибрані файли всередині архіву. Одержувач може імпортувати ZIP у Modern MC без завантаження модів.",
                "Includes all selected files. The recipient can import this ZIP in Modern MC without downloading mods.",
            )
        else:
            text = tr(
                "Для Modrinth та сумісних лаунчерів. Розпізнані моди завантажаться при імпорті, локальні JAR увійдуть в архів. Потрібен інтернет.",
                "For Modrinth and compatible launchers. Recognized mods download on import. Local JARs are embedded. Requires internet access.",
            )
        self.description.setText(text)

    def choose(self):
        ext = self.format_box.currentData()
        folder = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
        default = Path(folder or Path.home(), self.data["name"] + ext)
        text, _ = QFileDialog.getSaveFileName(
            self,
            self.windowTitle(),
            str(default),
            "Modrinth (*.mrpack)" if ext == ".mrpack" else "Modern MC (*.zip)",
        )
        if not text:
            return
        path = Path(text)
        if path.suffix.lower() != ext:
            path = path.with_suffix(ext)
            if (
                path.exists()
                and QMessageBox.question(
                    self,
                    self.windowTitle(),
                    tr("Замінити файл?", "Replace file?") + "\n" + str(path),
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                return
        if path.resolve().is_relative_to(Path(self.data["path"]).resolve()):
            QMessageBox.warning(
                self,
                self.windowTitle(),
                tr(
                    "Виберіть місце за межами збірки.",
                    "Choose a location outside the instance.",
                ),
            )
            return
        self.filename = path
        self.folders = [
            directory
            for dirs, check in self.choices.items()
            if check.isChecked()
            for directory in dirs
        ]
        self.disabled = self.choices[()].isChecked()
        self.accept()


def show_export(parent, path):
    info = QMessageBox(parent)
    info.setWindowTitle(tr("Експорт завершено", "Export complete"))
    info.setTextFormat(Qt.PlainText)
    info.setText(
        tr("Архів готовий", "Archive ready")
        + f"  •  {path.stat().st_size / 1024:,.1f} KiB"
    )
    info.setInformativeText(str(path))
    info.setTextInteractionFlags(Qt.TextSelectableByMouse)
    folder = info.addButton(tr("Відкрити папку", "Open folder"), QMessageBox.ActionRole)
    copy = info.addButton(tr("Копіювати файл", "Copy file"), QMessageBox.ActionRole)
    info.addButton(QMessageBox.Close)
    info.exec()
    if info.clickedButton() == folder:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
    elif info.clickedButton() == copy:
        content = QMimeData()
        content.setUrls([QUrl.fromLocalFile(str(path))])
        QApplication.clipboard().setMimeData(content)
