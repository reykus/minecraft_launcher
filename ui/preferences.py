from pathlib import Path
from tempfile import NamedTemporaryFile

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import release, storage
from core.instance_manager import INSTANCES_DIR
from utils.i18n import tr
from utils.settings import DATA_DIR


class Preferences(QWidget):
    def __init__(self, config, apply):
        super().__init__()
        self.config = config
        self.apply = apply
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 24, 40, 28)
        layout.setSpacing(7)
        self.language = QComboBox()
        self.language.addItem("Українська", "uk")
        self.language.addItem("English", "en")
        self.language.setCurrentIndex(int(config.get("language") == "en"))
        layout.addWidget(QLabel("Мова / Language"))
        layout.addWidget(self.language)
        self.fields = {}
        for key, title, default in [
            ("instances_dir", tr("Папка збірок", "Instances folder"), INSTANCES_DIR),
            (
                "java_dir",
                tr(
                    "Папка для завантаження Java (підпапка runtime)",
                    "Java downloads (runtime subfolder)",
                ),
                DATA_DIR,
            ),
            (
                "java_path",
                tr("Власна Java для запуску гри", "Custom Java executable"),
                "",
            ),
        ]:
            layout.addSpacing(4)
            layout.addWidget(QLabel(title))
            row = QHBoxLayout()
            field = QLineEdit(config.get(key) or "")
            field.setPlaceholderText(
                default or tr("Автоматичний вибір", "Automatic selection")
            )
            field.setClearButtonEnabled(True)
            self.fields[key] = field
            row.addWidget(field)
            browse = QPushButton(tr("Огляд…", "Browse…"))
            browse.clicked.connect(lambda _, k=key: self.browse(k))
            row.addWidget(browse)
            layout.addLayout(row)
        hint = QLabel(
            tr(
                "Зміна папки не переносить файли. Щоб повернути стандартні шляхи або автоматичний вибір Java, очистьте відповідне поле.",
                "Changing folders leaves existing files in place. Clear a field to restore the default location or automatic Java selection.",
            )
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        layout.addWidget(hint)
        layout.addWidget(
            QLabel(
                tr(
                    "Спільні налаштування гри для всіх збірок",
                    "Shared game settings across instances",
                )
            )
        )
        row = QHBoxLayout()
        self.share = {}
        for key, title in [
            ("keys", tr("Клавіші", "Keys")),
            ("mouse", tr("Миша", "Mouse")),
            ("sound", tr("Гучність", "Volume")),
        ]:
            box = QCheckBox(title)
            box.setChecked(key in config.get("shared", []))
            self.share[key] = box
            row.addWidget(box)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.dynamic = QCheckBox(tr("Фон за часом доби", "Time of day lighting"))
        self.dynamic.setChecked(config.get("dynamic", True))
        row.addWidget(self.dynamic)
        self.accent = QPushButton()
        self.color = config.get("accent", "#a6dc69")
        self.show_color()
        self.accent.clicked.connect(self.pick_color)
        row.addWidget(self.accent)
        self.background = config.get("background", "")
        art = QPushButton(tr("Вибрати фон", "Choose image"))
        art.clicked.connect(self.pick_image)
        row.addWidget(art)
        reset = QPushButton(tr("Стандартна тема", "Default theme"))
        reset.clicked.connect(self.reset_theme)
        row.addWidget(reset)
        layout.addLayout(row)
        layout.addStretch()
        row = QHBoxLayout()
        move = QPushButton(tr("Перенесення", "Transfer"))
        move.clicked.connect(self.transfer)
        row.addWidget(move)
        update = QPushButton(tr("Оновлення", "Updates") + " • " + release.VERSION)
        update.clicked.connect(self.updater)
        row.addWidget(update)
        row.addStretch()
        save = QPushButton(tr("Зберегти зміни", "Save changes"))
        save.setObjectName("playButton")
        save.clicked.connect(self.save)
        row.addWidget(save)
        layout.addLayout(row)

    def background_job(self, job):
        from PySide6.QtWidgets import QProgressDialog

        from ui.mod_browser import Task

        dialog = QProgressDialog(tr("Триває перевірка…", "Working…"), "", 0, 0, self)
        dialog.setCancelButton(None)
        dialog.setMinimumDuration(0)
        task = Task(lambda _: job(), None)
        task.finished.connect(dialog.accept)
        task.start()
        dialog.exec()
        task.wait()
        if task.error:
            raise ValueError(task.error)
        return task.value

    def transfer(self):
        from PySide6.QtWidgets import QInputDialog

        choices = [tr("Збірки", "Instances"), "Java"]
        value, ok = QInputDialog.getItem(
            self,
            tr("Копіювання з перевіркою SHA-512", "Verified transfer"),
            tr("Оригінали залишаться на місці", "Originals will be retained"),
            choices,
            0,
            False,
        )
        if not ok:
            return
        java = value == "Java"
        key = "java_dir" if java else "instances_dir"
        src = self.config.get(key) or (DATA_DIR if java else INSTANCES_DIR)
        dest = QFileDialog.getExistingDirectory(
            self, tr("Папка призначення", "Destination")
        )
        if not dest:
            return
        try:
            self.background_job(lambda: storage.migrate(src, dest, java))
            if not java:
                profiles = self.config.get("profiles", {}).copy()
                for path, options in list(profiles.items()):
                    if Path(path).parent == Path(src):
                        profiles[str(Path(dest) / Path(path).name)] = options
                self.config.update(profiles=profiles)
            self.fields[key].setText(dest)
            QMessageBox.information(
                self,
                "Modern MC",
                tr(
                    "Копії перевірено. Збережіть зміни для переходу.",
                    "Copies verified. Save settings to switch.",
                ),
            )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Modern MC", str(exc))

    def updater(self):
        from PySide6.QtWidgets import QInputDialog

        actions = [
            tr("Перевірити GitHub Releases", "Check GitHub Releases"),
            tr("Повернути попередній EXE", "Restore previous EXE"),
        ]
        action, ok = QInputDialog.getItem(
            self, "Modern MC " + release.VERSION, "Modern MC", actions, 0, False
        )
        if not ok:
            return
        try:
            item = None
            title = action
            if action == actions[0]:
                found = self.background_job(release.check)
                if not found:
                    QMessageBox.information(
                        self, "Modern MC", tr("Оновлень немає", "Up to date")
                    )
                    return
                title, item = found
            if (
                QMessageBox.question(
                    self,
                    "Modern MC",
                    title
                    + "\n"
                    + tr(
                        "Замінити EXE та закрити лаунчер? Відкрийте його знову за кілька секунд.",
                        "Replace the EXE and exit? Reopen in a few seconds.",
                    ),
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                == QMessageBox.Yes
            ):
                self.background_job(lambda: release.schedule(item))
                self.window().close()
        except (OSError, ValueError, KeyError) as exc:
            QMessageBox.warning(self, "Modern MC", str(exc))

    def show_color(self):
        self.accent.setText(tr("Колір ", "Accent ") + self.color)
        self.accent.setStyleSheet(
            "border-bottom:4px solid " + QColor(self.color).name()
        )

    def pick_color(self):
        value = QColorDialog.getColor(QColor(self.color), self)
        if value.isValid():
            self.color = value.name()
            self.show_color()

    def pick_image(self):
        file = QFileDialog.getOpenFileName(
            self, tr("Фон", "Background"), "", "Images (*.jpg *.jpeg *.png *.webp)"
        )[0]
        if file:
            self.background = file

    def reset_theme(self):
        self.color = "#a6dc69"
        self.background = ""
        self.dynamic.setChecked(True)
        self.show_color()

    def browse(self, key):
        field = self.fields[key]
        start = field.text() or DATA_DIR
        if key == "java_path":
            value = QFileDialog.getOpenFileName(
                self, "Java", start, "Java (java.exe javaw.exe java)"
            )[0]
        else:
            value = QFileDialog.getExistingDirectory(
                self, tr("Виберіть папку", "Select folder"), start
            )
        if value:
            field.setText(value)

    def save(self):
        values = {}
        try:
            for key, field in self.fields.items():
                text = field.text().strip().strip('"')
                if not text:
                    values[key] = ""
                    continue
                path = Path(text).expanduser()
                if not path.is_absolute():
                    raise ValueError(
                        tr("Вкажіть повний шлях", "Enter an absolute path")
                    )
                if key == "java_path":
                    if path.name.lower() == "javaw.exe":
                        path = path.with_name("java.exe")
                    if (
                        path.name.lower() not in ("java", "java.exe")
                        or not path.is_file()
                    ):
                        raise ValueError(
                            tr(
                                "Виберіть файл java.exe або java",
                                "Select java.exe or java",
                            )
                        )
                else:
                    path.mkdir(parents=True, exist_ok=True)
                    with NamedTemporaryFile(dir=path):
                        pass
                values[key] = str(path)
            self.apply(
                language=self.language.currentData(),
                shared=[k for k, v in self.share.items() if v.isChecked()],
                accent=self.color,
                background=self.background,
                dynamic=self.dynamic.isChecked(),
                **values,
            )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(
                self, tr("Перевірте налаштування", "Check settings"), str(exc)
            )
