import re
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core import insights
from core.instance_manager import InstanceManager
from core.java_manager import JavaManager
from core.minecraft_runner import MinecraftRunner
from core.world_check import JOINED
from ui.add_instance_dialog import AddInstanceDialog
from ui.crash_dialog import CrashReportDialog
from ui.instance_card import InstanceCard
from ui.landscape import ROOT, Landscape
from ui.mod_browser import ModBrowser
from ui.preferences import Preferences
from ui.profiles import options
from ui.styles import DARK_STYLE
from ui.workers import InstallWorker, crash_details
from utils import i18n
from utils.i18n import tr
from utils.settings import ConfigManager


def label(layout, text, style=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    widget.setObjectName(style)
    layout.addWidget(widget)
    return widget


def button(layout, text, callback, style="", stretch=0):
    widget = QPushButton(text)
    widget.setObjectName(style)
    widget.setCursor(Qt.PointingHandCursor)
    widget.clicked.connect(callback)
    layout.addWidget(widget, stretch)
    return widget


def panel(layout, name, margin):
    widget = Landscape() if name == "hero" else QWidget()
    widget.setObjectName(name)
    box = QVBoxLayout(widget)
    box.setContentsMargins(margin, margin, margin, margin)
    box.setSpacing(12)
    layout.addWidget(widget)
    return box


def open_folder(path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowIcon(QIcon(str(ROOT / "icon.ico")))
        self.resize(1020, 680)
        self.config = ConfigManager()

        self.current_instance = self.worker = self.process = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll_game)

        self.rebuild()

    def apply_settings(self, **values):
        self.save()
        self.config.update(**values)
        self.rebuild()
        self.status.setText(tr("Зміни збережено", "Settings saved"))

    def rebuild(self):
        i18n.language = self.config.get("language", "uk")
        self.setWindowTitle("Modern MC")
        try:
            self.instances = InstanceManager(self.config.get("instances_dir"))
        except OSError as exc:
            QMessageBox.warning(
                self,
                tr("Папка збірок недоступна", "Instances folder unavailable"),
                str(exc),
            )
            self.instances = InstanceManager()
        self.current_instance = None
        color = QColor(self.config.get("accent", "#a6dc69"))
        style = DARK_STYLE.replace("#a6dc69", color.name())
        if color.lightness() < 145:
            style = style.replace("#0b2526", "#ffffff")
        self.setStyleSheet(style)
        self.init_ui()
        self.reload(self.config.get("last"))
        if self.instances.recovery_errors:
            self.status.setText(
                tr("Відновлення зупинено • ", "Recovery blocked • ")
                + ", ".join(self.instances.recovery_errors)
            )

    def init_ui(self):
        central = QWidget()
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self.tabs.addTab(central, tr("Бібліотека", "Library"))
        self.browser = ModBrowser(self)
        self.tabs.addTab(self.browser, tr("Моди та збірки", "Mods && packs"))
        self.tabs.currentChanged.connect(self.tab_changed)
        self.tabs.addTab(
            Preferences(self.config, self.apply_settings),
            tr("Налаштування", "Settings"),
        )
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        side = panel(root, "sidebar", 18)
        side.parentWidget().setFixedWidth(278)
        brand = QHBoxLayout()
        side.addLayout(brand)
        logo = label(brand, "")
        logo.setPixmap(self.windowIcon().pixmap(46, 46))
        label(brand, "Modern MC", "brand")
        brand.addStretch()
        label(side, tr("Збірки", "Instances"), "accent")
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Пошук збірок", "Search instances"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        side.addWidget(self.search)
        self.instance_list = QListWidget()
        self.instance_list.setSpacing(3)
        self.instance_list.currentItemChanged.connect(self.select)
        self.instance_list.itemDoubleClicked.connect(
            lambda *_: self.play_button.click()
        )
        side.addWidget(self.instance_list, 1)
        self.add = button(
            side, tr("＋   Нова збірка", "＋   New instance"), self.create
        )

        body = QVBoxLayout()
        root.addLayout(body, 1)
        body.setContentsMargins(16, 16, 24, 16)
        body.setSpacing(18)
        hero = panel(body, "hero", 26)
        hero.parentWidget().theme(self.config)
        body.setStretch(0, 1)
        hero.addStretch()
        self.info = label(hero, "", "accent")
        self.title = label(hero, "", "title")
        self.title.setMinimumWidth(1)
        self.details = label(hero, "")
        self.playtime = label(hero, "")
        hero.addSpacing(4)
        row = QHBoxLayout()
        hero.addLayout(row)
        self.play_button = button(
            row, tr("Грати", "Play"), lambda: self.start("play"), "playButton", 1
        )
        row.addStretch(2)
        tools = QHBoxLayout()
        body.addLayout(tools)
        self.folder = button(
            tools,
            tr("Папка збірки", "Open folder"),
            lambda: open_folder(self.current_instance["path"]),
        )
        settings = panel(body, "panel", 20)
        header = QHBoxLayout()
        settings.addLayout(header)
        label(header, tr("Нікнейм", "Username"))
        header.addStretch()
        self.smart = QCheckBox("Smart RAM")
        self.smart.setToolTip(
            tr(
                "Автоматичний ліміт за кількістю модів і вільною пам’яттю",
                "Limit based on mod count and available memory",
            )
        )
        self.smart.setChecked(self.config.get("smart", False))
        self.smart.toggled.connect(self.smart_ram)
        header.addWidget(self.smart)
        self.ram_value = label(header, "", "accent")
        row = QHBoxLayout()
        settings.addLayout(row)
        self.nick = QLineEdit(str(self.config.get("nickname")))
        self.nick.setMaxLength(16)
        row.addWidget(self.nick, 1)
        self.ram = QSlider(Qt.Horizontal)
        self.ram.setRange(1024, 16384)
        self.ram.setSingleStep(256)
        self.ram.setPageStep(512)
        self.ram.setValue(max(1024, min(16384, self.config.get("ram_mb"))))
        self.ram.valueChanged.connect(self.show_ram)
        self.show_ram()
        row.addWidget(self.ram, 2)
        row = tools
        self.repair = button(
            row, tr("Відновити", "Repair files"), lambda: self.start("repair")
        )
        self.repair.setToolTip(
            tr(
                "Перевірити гру та завантажити відсутні файли через інтернет",
                "Check the game and download missing files",
            )
        )
        self.backup = button(
            row, tr("Копія світів", "Back up worlds"), lambda: self.start("backup")
        )
        row.addStretch()
        self.delete = button(row, tr("Видалити", "Delete"), self.remove, "deleteButton")

        row = QHBoxLayout()
        body.addLayout(row)
        self.status = label(row, "", "muted")
        self.status.setWordWrap(True)
        row.addStretch()
        self.percent = label(row, "", "accent")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        body.addWidget(self.bar)
        self.progress(-1)
        self.bar.hide()

    def tab_changed(self, index):
        if index == 1:
            self.browser.refresh()

    def smart_ram(self):
        self.ram.setEnabled(
            not self.smart.isChecked() and self.worker is None and self.process is None
        )
        if self.smart.isChecked():
            self.ram.setValue(insights.memory(self.current_instance))

    def show_ram(self):
        self.ram_value.setText(
            tr(
                f"Пам’ять гри   {self.ram.value()} МБ",
                f"Memory   {self.ram.value()} MB",
            )
        )

    def reload(self, preferred=None):
        self.search.clear()
        view = self.instance_list
        view.clear()
        selected = 0
        for data in sorted(
            self.instances.get_all_instances(), key=lambda d: d["name"].casefold()
        ):
            if data["name"] == preferred:
                selected = view.count()
            item = QListWidgetItem(view)
            card = InstanceCard(data, MinecraftRunner.ready(data), view)
            item.setSizeHint(card.sizeHint())
            item.setData(Qt.UserRole, data)
            item.setToolTip(data["name"])
            view.setItemWidget(item, card)
        view.setCurrentRow(selected)
        self.select(view.currentItem())

    def filter(self, text):
        view = self.instance_list
        first = -1
        for i in range(view.count()):
            item = view.item(i)
            data = item.data(Qt.UserRole)
            visible = (
                text.strip().casefold()
                in " ".join(
                    data[k] for k in ("name", "version", "loader_type")
                ).casefold()
            )
            item.setHidden(not visible)
            if visible and first == -1:
                first = i
        if not view.currentItem() or view.currentItem().isHidden():
            view.setCurrentRow(first)

    def select(self, item):
        data = item.data(Qt.UserRole) if item else None
        self.current_instance = data
        self.status.clear()
        self.playtime.clear()
        self.controls()
        if not data:
            self.info.setText(tr("БІБЛІОТЕКА", "Library"))
            self.title.setText(
                tr("Нічого не знайдено", "No matches")
                if self.search.text()
                else tr("Створіть першу збірку", "Create your first instance")
            )
            self.details.setText(
                tr(
                    "Натисніть «Нова збірка», щоб вибрати версію Minecraft.",
                    "Choose New instance to select a Minecraft version.",
                )
            )
            self.play_button.setText(tr("Грати", "Play"))
            return
        st = insights.stats(data)
        minutes = st["seconds"] // 60
        self.playtime.setText(
            tr(
                f"Час гри  {minutes // 60} год {minutes % 60} хв    •    Сеансів  {st['sessions']}",
                f"Played  {minutes // 60} h {minutes % 60} min    •    Sessions  {st['sessions']}",
            )
        )
        self.playtime.setToolTip(
            tr("Остання гра", "Last played") + "   " + st.get("last", "—")
        )
        version = data["version"]
        self.title.setText(
            self.title.fontMetrics().elidedText(data["name"], Qt.ElideRight, 490)
        )
        self.title.setToolTip(data["name"])
        self.info.setText(
            f"Minecraft  {version}     •     {data['loader_type']} {data.get('loader_version', '')}"
        )
        path = Path(data["path"])
        worlds = sum(1 for _ in (path / "saves").glob("*/level.dat"))
        mods = sum(1 for _ in (path / "mods").glob("*.jar"))
        java = tr("Java автоматично", "Automatic Java")
        if MinecraftRunner.is_version_installed(version):
            try:
                java = f"Java {JavaManager.requirement(version)[1]}"
            except (OSError, ValueError, KeyError, TypeError):
                java = tr("Перевірте файли", "Check files")
        self.details.setText(
            tr(
                f"{java}      •      Світів  {worlds}      •      Модів  {mods}",
                f"{java}      •      Worlds  {worlds}      •      Mods  {mods}",
            )
        )
        self.play_button.setText(
            tr("Грати", "Play")
            if MinecraftRunner.ready(data)
            else tr("Встановити й грати", "Download & play")
        )

    def controls(self):
        idle = self.worker is None and self.process is None
        self.tabs.setTabEnabled(1, idle)
        self.tabs.setTabEnabled(2, idle)
        self.smart.setEnabled(idle)
        for w in (self.search, self.instance_list, self.add, self.ram, self.nick):
            w.setEnabled(idle)
        for w in (self.play_button, self.repair, self.backup, self.delete):
            w.setEnabled(idle and bool(self.current_instance))
        self.folder.setEnabled(bool(self.current_instance))
        self.smart_ram()

    def remove(self):
        name = self.current_instance["name"]
        if (
            QMessageBox.question(
                self,
                tr("Видалення", "Delete instance"),
                tr(
                    f"Видалити «{name}» разом із модами та світами?",
                    f"Delete {name} and all its mods and worlds?",
                ),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            try:
                self.instances.delete_instance(name)
                self.reload()
            except OSError as exc:
                QMessageBox.warning(self, tr("Помилка", "Error"), str(exc))

    def create(self):
        dialog = AddInstanceDialog(self)
        if dialog.exec() == QDialog.Accepted:
            try:
                self.reload(
                    self.instances.create_instance(**dialog.selected_data)["name"]
                )
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, tr("Помилка", "Error"), str(exc))

    def progress(self, value):
        self.bar.setRange(0, 100 if value >= 0 else 0)
        self.bar.setValue(max(0, value))
        self.percent.setText(f"{value}%" if value >= 0 else "")

    def save(self):
        self.config.update(
            nickname=self.nick.text().strip(),
            ram_mb=self.ram.value(),
            smart=self.smart.isChecked(),
            last=self.current_instance["name"]
            if self.current_instance
            else self.config.get("last"),
        )

    def start(self, action):
        nickname = self.nick.text().strip()
        if action == "play" and not re.fullmatch(r"[a-zA-Z0-9_]{1,16}", nickname):
            self.status.setText(
                tr(
                    "Нікнейм має містити 1–16 латинських літер, цифр або _",
                    "Use 1–16 letters (A–Z), digits or underscores.",
                )
            )
            self.nick.setFocus()
            return
        self.smart_ram()
        self.save()
        custom = options(self.current_instance, self.config)
        self.worker = InstallWorker(
            self.current_instance,
            nickname,
            custom.get("ram_mb", self.ram.value()),
            action,
            shared=custom.get("shared", self.config.get("shared", [])),
            java_dir=self.config.get("java_dir"),
            java_path=custom.get("java_path", self.config.get("java_path")),
        )
        self.controls()
        self.status.setText(tr("Підготовка…", "Preparing…"))
        self.progress(-1)
        self.bar.show()
        self.worker.progress_signal.connect(self.progress)
        self.worker.status_signal.connect(self.status.setText)
        self.worker.finished.connect(self.finished)
        self.worker.start()

    def finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.process = worker.process
        self.bar.hide()
        self.percent.clear()
        self.reload(worker.data["name"])
        if worker.error:
            self.status.setText(tr("Не вдалося завершити дію", "Operation failed"))
            CrashReportDialog(worker.error, worker.data["path"], self).exec()
        elif self.process:
            self.started = time.monotonic()
            self.clock = insights.SessionClock(worker.data, self.started)
            self.status.setText(
                tr(
                    "Minecraft працює   •   Очікуємо завершення гри",
                    "Minecraft is running",
                )
            )
            self.timer.start(1000)
        elif worker.backup:
            self.status.setText(
                tr(
                    f"Копію збережено   •   {worker.backup.name}",
                    f"Backup saved   •   {worker.backup.name}",
                )
            )
            open_folder(worker.backup.parent)
        else:
            self.status.setText(
                tr("Файли перевірено. Можна грати.", "Files checked. Ready to play.")
            )

    def poll_game(self):
        if not hasattr(self, "clock"):
            self.clock = insights.SessionClock(self.current_instance, self.started)
        self.clock.sample()
        code = self.process.poll()
        if code is None:
            return
        self.timer.stop()
        self.process = None
        data = self.current_instance
        try:
            insights.stats(data, self.started, code, self.clock.played)
            if code == 0:
                insights.share(
                    data,
                    options(data, self.config).get(
                        "shared", self.config.get("shared", [])
                    ),
                    export=True,
                )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Modern MC", str(exc))
        self.reload(data["name"])
        self.status.setText(
            tr("Гру завершено", "Game closed")
            if not code
            else tr(f"Помилка гри • Код {code}", f"Game error • Code {code}")
        )
        if code:
            log = crash_details(data["path"])
            dialog = CrashReportDialog(
                tr(f"Код {code}\n", f"Exit code {code}\n")
                + insights.diagnose(data, log)
                + "\n\n"
                + log,
                data["path"],
                self,
                allow_isolation=data["loader_type"] != "Vanilla"
                and any(Path(data["path"], "mods").glob("*.jar")),
            )
            if dialog.exec() == QDialog.Accepted:
                self.tabs.setCurrentIndex(1)
                suggested = "startup"
                if JOINED.search(log):
                    suggested = "play"
                elif "Starting integrated minecraft server" in log:
                    suggested = "entry"
                self.browser.isolate(suggested=suggested)

    def closeEvent(self, event):
        if self.worker or self.browser.task:
            event.ignore()
            self.status.setText(
                tr(
                    "Дочекайтеся завершення операції перед закриттям",
                    "Wait for this task to finish before closing.",
                )
            )
            return
        self.save()
        event.accept()
