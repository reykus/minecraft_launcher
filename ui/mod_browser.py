import threading
from dataclasses import replace
from functools import lru_cache
from html import escape
from pathlib import Path

from PySide6.QtCore import (
    QObject,
    QRect,
    QSize,
    Qt,
    QThread,
    QThreadPool,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core import activation, insights, isolation, modernfix, mods, transfers
from core.loaders import compatible_releases
from core.minecraft_runner import MinecraftRunner
from core.mod_info import ModInfo, dependency_impact, describe
from core.pack_export import export_pack
from ui import maintenance, profiles
from ui.export_dialog import ExportDialog, show_export
from ui.isolation_dialog import IsolationDialog
from ui.landscape import ROOT
from ui.mod_list import Entry, FilterBox, ModList, artwork, icon, size_text
from ui.pack_actions import PackActions
from ui.pack_dialog import PackDialog
from ui.workers import crash_details
from utils.i18n import tr

# A separate dialog result keeps Cancel as the default action.
WITH_DEPENDENTS = 2


class Status(QLabel):
    @Slot(str)
    def setText(self, message):
        super().setText(message)
        self.setVisible(bool(message))

    def clear(self):
        self.setText("")


class Inventory(QObject):
    ready = Signal(int, object)
    progress = Signal(int, int, int)
    requested = 0

    @staticmethod
    @lru_cache(maxsize=768)
    def read(path, size, modified_ns, created_ns, loader_type):
        # File attributes in the cache key invalidate replaced or updated JARs.
        info = describe(path, loader_type)
        thumbnail = None
        if info.icon:
            image = QImage.fromData(info.icon, "PNG")
            if not image.isNull():
                thumbnail = image.scaled(
                    96, 96, Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
            info = replace(info, icon=b"")
        return info, thumbnail

    def scan(self, revision, files, loader_type):
        result = []
        thumbnails = {}
        for i, path in enumerate(files, 1):
            if self.requested != revision:
                return
            if i % 25 == 0:
                self.progress.emit(revision, i, len(files))
            try:
                stat = path.stat()
            except OSError:
                continue
            info, thumbnail = self.read(
                path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, loader_type
            )
            if thumbnail:
                thumbnails[path.name.removesuffix(".disabled")] = thumbnail
            result.append(Entry(info, path, stat.st_size, stat.st_mtime))
        self.ready.emit(revision, (result, thumbnails))


class Task(QThread):
    optional = Signal(object)
    progress_bytes = Signal(str)
    message = Signal(str)
    confirmation = Signal(object)
    cannot_join = Signal(object)

    def __init__(self, job, done):
        super().__init__()
        self.pause = threading.Event()
        self.job, self.done = job, done
        self.error = None
        self.cancelled = False

    @staticmethod
    def check():
        if QThread.currentThread().isInterruptionRequested():
            raise InterruptedError(tr("Зупинено", "Cancelled"))

    def run(self):
        try:

            def choose(items):
                ready = threading.Event()
                answer = []
                self.optional.emit((items, answer, ready))
                while not ready.wait(0.1):
                    self.check()
                if not answer:
                    raise InterruptedError(tr("Зупинено", "Cancelled"))
                return answer[0]

            transfers.state.choose = choose
            transfers.state.report = self.progress_bytes.emit
            transfers.state.pause = self.pause
            transfers.state.check = self.check
            transfers.batch([])
            self.value = self.job(self.message.emit)
        except InterruptedError as exc:
            self.cancelled = True
            self.error = str(exc)
        except ValueError as exc:
            self.error = str(exc) or tr("Некоректні дані.", "Invalid data.")
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__} • {exc}"


def action(layout, title, callback, glyph=None):
    btn = QPushButton(title)
    btn.setCursor(Qt.PointingHandCursor)
    if glyph:
        btn.setIcon(icon(glyph))
        btn.setIconSize(QSize(17, 17))
    btn.clicked.connect(callback)
    layout.addWidget(btn)
    return btn


def row(layout):
    box = QHBoxLayout()
    layout.addLayout(box)
    return box


class ModBrowser(QWidget):
    def __init__(self, window):
        super().__init__()
        self.setObjectName("modBrowser")
        self.window = window
        self.task = None
        self.network = QNetworkAccessManager(self)
        self.network.setTransferTimeout(12000)
        self.icons = {}
        self.thumbnails = {}
        self.generation = self.revision = 0
        self.inventory = Inventory()
        self.inventory.ready.connect(self.scanned)
        self.inventory.progress.connect(self.scan_progress)
        self.data = None
        self.files = []
        self.known = {}
        self.history = None
        self.hits = []
        self.updates = []
        self.available = {}
        self.view = "local"
        self.page_number = 0
        self.params = None
        self.filters = {"local": "", "catalog": "", "packs": "", "updates": ""}
        accent = QColor(window.config.get("accent", "#a6dc69"))
        self.list = ModList(accent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(25, 18, 25, 12)
        layout.setSpacing(12)
        top = row(layout)
        top.setSpacing(9)
        cover = QLabel()
        cover.setObjectName("packCover")
        cover.setFixedSize(52, 52)
        art = (
            QPixmap(str(ROOT / "assets/valley.png"))
            .scaled(188, 104, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            .copy(76, 0, 104, 104)
        )
        thumbnail = QPixmap(104, 104)
        thumbnail.setDevicePixelRatio(2)
        thumbnail.fill(Qt.transparent)
        painter = QPainter(thumbnail)
        painter.setRenderHint(QPainter.Antialiasing)
        artwork(painter, QRect(0, 0, 52, 52), QIcon(art), "MC")
        painter.end()
        cover.setPixmap(thumbnail)
        top.addWidget(cover)
        top.addSpacing(3)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        top.addLayout(titles, 1)
        self.header = QLabel()
        self.header.setObjectName("packTitle")
        self.subtitle = QLabel()
        self.subtitle.setObjectName("packInfo")
        for label in (self.header, self.subtitle):
            label.setTextFormat(Qt.PlainText)
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            titles.addWidget(label)
        self.import_btn = action(
            top, tr("Імпорт", "Import"), self.import_pack, "import"
        )
        self.export_btn = action(top, tr("Експорт", "Export"), self.export, "export")
        for btn in (self.import_btn, self.export_btn):
            btn.setToolTip("Modern MC (.zip)  /  Modrinth (.mrpack)")
        self.tools_btn = action(top, tr("Інструменти", "Tools"), self.tools, "tools")
        self.area = QWidget()
        layout.addWidget(self.area, 1)
        box = QVBoxLayout(self.area)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        nav = row(box)
        nav.setSpacing(4)
        self.group = QButtonGroup(self)
        self.sections = {}
        for key, title, glyph in (
            ("local", tr("Мої моди", "My mods"), "layers"),
            ("catalog", tr("Каталог Modrinth", "Modrinth catalog"), "catalog"),
            ("packs", tr("Готові збірки", "Modpacks"), "folder"),
            ("updates", tr("Оновлення", "Updates"), "refresh"),
        ):
            btn = action(nav, title, lambda _, k=key: self.switch(k), glyph)
            btn.toggled.connect(
                lambda checked, g=glyph, widget=btn: widget.setIcon(
                    icon(g, self.list.highlight.name() if checked else "#b1bdc0")
                )
            )
            btn.setObjectName("section")
            btn.setCheckable(True)
            self.group.addButton(btn)
            self.sections[key] = btn
        self.sections["local"].setChecked(True)
        self.sections["catalog"].setToolTip(
            tr(
                "Щоб позначити встановлені моди, лаунчер звіряє хеші JAR із Modrinth.",
                "Matches JAR hashes on Modrinth to mark installed mods.",
            )
        )
        self.update_btn = self.sections["updates"]
        nav.addStretch()
        self.isolate_btn = action(
            nav,
            tr("Знайти проблемні моди", "Find faulty mods"),
            self.isolate,
            "activity",
        )
        self.isolate_btn.setObjectName("diagnose")
        self.isolate_btn.setIcon(icon("activity", self.list.highlight.name()))
        self.pack_actions = PackActions(self, Task.check)
        box.addWidget(self.pack_actions)
        search = row(box)
        search.setSpacing(8)
        self.query = QLineEdit()
        self.query.setClearButtonEnabled(True)
        self.query.setAccessibleName(tr("Пошук модів", "Search mods"))
        self.query.addAction(icon("search", "#9ba6ac"), QLineEdit.LeadingPosition)
        self.query.returnPressed.connect(self.enter_search)
        self.query.textChanged.connect(self.filter_items)
        search.addWidget(self.query, 1)
        self.focus_search = QShortcut(QKeySequence.Find, self)
        self.focus_search.setContext(Qt.WidgetWithChildrenShortcut)
        self.focus_search.activated.connect(self.focus_query)
        self.state = FilterBox()
        self.state.setAccessibleName(tr("Стан мода", "Mod status"))
        self.state.addItems(
            [
                tr("Усі моди", "All mods"),
                tr("Увімкнені", "Enabled"),
                tr("Вимкнені", "Disabled"),
            ]
        )
        self.sort = FilterBox()
        self.sort.setAccessibleName(tr("Сортування", "Sort order"))
        self.sort.addItems(
            [
                tr("За назвою", "Name A–Z"),
                tr("За розміром", "Largest first"),
                tr("Нещодавно змінені", "Recently changed"),
            ]
        )
        for control in (self.state, self.sort):
            search.addWidget(control)
            control.currentIndexChanged.connect(self.render)
        self.density = action(search, "", self.compact, "compact")
        self.density.setCheckable(True)
        self.density.setChecked(window.config.get("compact_mods", False))
        self.list.compact = self.density.isChecked()
        self.density.setIcon(icon("normal" if self.list.compact else "compact"))
        self.density.setToolTip(tr("Компактний список", "Compact list"))
        self.density.setAccessibleName(self.density.toolTip())
        self.refresh_btn = action(
            search, tr("Перевірити знову", "Check again"), self.check_updates, "refresh"
        )
        self.update_all_btn = action(
            search, tr("Оновити всі", "Update all"), self.update_all
        )
        self.update_all_btn.setObjectName("findMods")
        self.update_all_btn.setEnabled(False)
        self.update_selected_btn = action(
            search, tr("Оновити вибрані", "Update selected"), self.update_selected
        )
        self.update_selected_btn.setObjectName("findMods")
        self.search_btn = action(search, tr("Знайти", "Search"), self.search)
        self.search_btn.setObjectName("findMods")
        self.category = FilterBox()
        self.category.addItem(tr("Усі категорії", "All categories"), "")
        for key, title in zip(
            [
                "adventure",
                "cursed",
                "decoration",
                "economy",
                "equipment",
                "food",
                "game-mechanics",
                "library",
                "magic",
                "management",
                "minigame",
                "mobs",
                "optimization",
                "social",
                "storage",
                "technology",
                "transportation",
                "utility",
                "worldgen",
            ],
            [
                "Пригоди",
                "Незвичне",
                "Декор",
                "Економіка",
                "Спорядження",
                "Їжа",
                "Механіки",
                "Бібліотеки",
                "Магія",
                "Керування",
                "Мініігри",
                "Моби",
                "Оптимізація",
                "Спілкування",
                "Сховища",
                "Технології",
                "Транспорт",
                "Інструменти",
                "Генерація світу",
            ],
            strict=True,
        ):
            self.category.addItem(tr(title, key.replace("-", " ").title()), key)
        search.addWidget(self.category)
        self.pack_game = QLineEdit()
        self.pack_game.setPlaceholderText(tr("Версія гри", "Game version"))
        self.pack_game.setAccessibleName(self.pack_game.placeholderText())
        self.pack_game.setToolTip(
            tr(
                "Наприклад, 1.21.1. Залиште порожнім для всіх версій.",
                "For example, 1.21.1. Leave empty for all versions.",
            )
        )
        self.pack_game.setMaximumWidth(122)
        self.pack_game.setClearButtonEnabled(True)
        self.pack_game.returnPressed.connect(self.search)
        search.addWidget(self.pack_game)
        self.pack_loader = FilterBox()
        self.pack_loader.addItem(tr("Усі завантажувачі", "All loaders"), "")
        for loader in mods.LOADERS.values():
            self.pack_loader.addItem(loader, loader)
        self.pack_loader.activated.connect(self.search)
        search.addWidget(self.pack_loader)
        self.order = FilterBox()
        for code, title in [
            ("downloads", tr("За завантаженнями", "Most downloaded")),
            ("follows", tr("За підписками", "Most followed")),
            ("relevance", tr("За релевантністю", "Relevance")),
            ("newest", tr("Нові", "Newest")),
            ("updated", tr("Нещодавно оновлені", "Recently updated")),
        ]:
            self.order.addItem(title, code)
        search.addWidget(self.order)
        self.category.activated.connect(self.search)
        self.order.activated.connect(self.search)
        self.list.primary.connect(self.primary)
        self.list.details.connect(self.details)
        self.list.menu.connect(self.item_menu)
        self.stack = QStackedWidget()
        self.stack.setObjectName("modStack")
        self.stack.addWidget(self.list)
        empty = QWidget()
        panel = QVBoxLayout(empty)
        panel.addStretch()
        self.empty_title = QLabel()
        self.empty_title.setObjectName("brand")
        self.empty_note = QLabel()
        self.empty_note.setObjectName("muted")
        self.empty_note.setWordWrap(True)
        for label in (self.empty_title, self.empty_note):
            label.setAlignment(Qt.AlignCenter)
            panel.addWidget(label)
        self.browse_btn = QPushButton(
            icon("catalog", "#213526"), tr("Відкрити каталог", "Browse mods")
        )
        self.browse_btn.setObjectName("findMods")
        self.browse_btn.clicked.connect(lambda: self.switch("catalog"))
        panel.addSpacing(5)
        panel.addWidget(self.browse_btn, 0, Qt.AlignHCenter)
        panel.addStretch()
        self.stack.addWidget(empty)
        box.addWidget(self.stack, 1)
        bottom = row(box)
        self.count = QLabel()
        self.count.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.count.setObjectName("packInfo")
        bottom.addWidget(self.count, 1)
        self.prev = action(bottom, "", lambda: self.page(-1), "back")
        self.prev.setAccessibleName(tr("Попередня сторінка", "Previous page"))
        self.page_label = QLabel()
        bottom.addWidget(self.page_label)
        self.next = action(bottom, "", lambda: self.page(1), "forward")
        self.next.setAccessibleName(tr("Наступна сторінка", "Next page"))
        self.all_btn = action(
            bottom, tr("Вибрати всі", "Select all"), self.list.selectAll
        )
        self.all_btn.setObjectName("subtle")
        self.all_btn.setToolTip(
            tr("Вибрати всі видимі моди • Ctrl+A", "Select all visible mods • Ctrl+A")
        )
        self.local_update_btn = action(
            bottom, tr("Оновити…", "Update…"), self.update_selected, "refresh"
        )
        self.local_update_btn.setToolTip(
            tr("Перевірити оновлення вибраних модів", "Check selected mods for updates")
        )
        self.enable_btn = action(
            bottom, tr("Увімкнути", "Enable"), lambda: self.set_enabled(True)
        )
        self.disable_btn = action(
            bottom, tr("Вимкнути", "Disable"), lambda: self.set_enabled(False)
        )
        self.delete_btn = action(
            bottom, tr("Видалити", "Remove"), self.delete_selected, "trash"
        )
        self.delete_btn.setObjectName("removeMods")
        self.delete_btn.setIcon(icon("trash", "#ffb5a7"))
        self.clear_btn = action(bottom, "", self.list.clearSelection, "close")
        self.clear_btn.setAccessibleName(tr("Зняти вибір", "Clear selection"))
        self.clear_btn.setToolTip(self.clear_btn.accessibleName() + " • Esc")
        self.list.remove.connect(self.delete_selected)
        self.list.toggle_selection.connect(self.apply_selection)
        self.list.itemSelectionChanged.connect(self.selection_changed)
        self.folder = action(
            bottom, tr("Папка модів", "Mods folder"), self.open_folder, "folder"
        )
        self.undo_btn = action(
            bottom, tr("Скасувати зміни", "Undo changes"), self.undo, "undo"
        )
        self.folder.setObjectName("subtle")
        self.undo_btn.setObjectName("subtle")
        self.mode_widgets()
        self.status = Status()
        self.status.hide()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setObjectName("muted")
        footer = row(layout)
        footer.addWidget(self.status, 1)
        self.skippable = None
        self.skip_btn = action(
            footer, tr("Світ не відкривається", "World won't load"), self.skip_trial
        )
        self.skip_btn.setToolTip(
            tr(
                "Пропустити набір, якщо світ потребує вимкнених модів.",
                "Skip this set if the world requires disabled mods.",
            )
        )
        self.skip_btn.hide()
        self.trial = None
        self.confirm_btn = action(footer, tr("Без збою", "No crash"), self.no_crash)
        self.confirm_btn.setObjectName("playButton")
        self.confirm_btn.hide()
        self.pause_btn = action(footer, tr("Пауза", "Pause"), self.pause_download)
        self.pause_btn.hide()
        self.stop_btn = action(footer, tr("Зупинити", "Stop"), self.stop)
        self.stop_btn.hide()

    def select_optional(self, payload):
        items, answer, ready = payload
        try:
            dialog = QDialog(self)
            dialog.setWindowTitle(tr("Додаткові файли MRPACK", "Optional MRPACK files"))
            layout = QVBoxLayout(dialog)
            listing = QListWidget()
            for item in items:
                listing.addItem(item)
                listing.item(listing.count() - 1).setCheckState(Qt.Unchecked)
            layout.addWidget(listing)
            action(layout, tr("Продовжити", "Continue"), dialog.accept)
            dialog.resize(540, 370)
            if dialog.exec():
                answer.append(
                    {
                        name
                        for i, name in enumerate(items)
                        if listing.item(i).checkState() == Qt.Checked
                    }
                )
        finally:
            ready.set()

    def pause_download(self):
        if not self.task:
            return
        event = self.task.pause
        if event.is_set():
            event.clear()
        else:
            event.set()
        self.pause_btn.setText(
            tr("Продовжити", "Resume") if event.is_set() else tr("Пауза", "Pause")
        )

    def transfer_progress(self, msg):
        if self.task:
            self.pause_btn.show()
            self.stop_btn.show()
            self.stop_btn.setEnabled(True)
            self.status.setText(msg)

    def stop(self):
        if self.task:
            self.task.requestInterruption()
            self.wait_for_player(None)
            self.offer_skip(None)
            self.stop_btn.setEnabled(False)
            self.status.setText(tr("Зупиняю…", "Stopping…"))

    def offer_skip(self, event):
        self.skippable = event
        self.skip_btn.setVisible(event is not None)

    def skip_trial(self):
        if self.skippable is not None:
            self.skippable.set()
            self.offer_skip(None)

    def wait_for_player(self, event):
        self.trial = event
        self.confirm_btn.setVisible(event is not None)

    def no_crash(self):
        if self.trial is not None:
            self.trial.set()
            self.wait_for_player(None)

    def add_icon(self, item, url):
        if (
            not url
            or QUrl(url).host() not in ("cdn.modrinth.com", "cdn-raw.modrinth.com")
            or not url.startswith("https://")
        ):
            return
        if url in self.icons:
            item.setIcon(self.icons[url])
            return
        generation = self.generation
        request = QNetworkRequest(QUrl(url))
        request.setRawHeader(b"User-Agent", mods.HEADERS["User-Agent"].encode())
        reply = self.network.get(request)

        def loaded():
            image = QPixmap()
            if (
                generation == self.generation
                and reply.bytesAvailable() < 4_000_000
                and image.loadFromData(reply.readAll())
            ):
                if len(self.icons) > 180:
                    self.icons.clear()
                icon = QIcon(
                    image.scaled(104, 104, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                )
                self.icons[url] = icon
                item.setIcon(icon)
            reply.deleteLater()

        reply.finished.connect(loaded)

    def open_folder(self):
        if not self.data:
            return
        path = Path(self.data["path"], "mods")
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.status.setText(str(path))

    def tools(self):
        menu = QMenu(self)
        menu.addAction(
            tr("Java, RAM і синхронізація", "Java, RAM and sharing"),
            lambda: profiles.configure(self),
        )
        menu.addAction(
            tr("Історія сеансів", "Session history"),
            lambda: self.report(insights.sessions(self.data)),
        )
        self.pack_actions.add_menu(menu)
        menu.addAction(
            tr("Відновити світ із ZIP", "Restore world from ZIP"),
            lambda: maintenance.restore(self),
        )
        menu.addAction(
            tr("Розмір і очищення історії", "History size and cleanup"),
            lambda: maintenance.cleanup(self),
        )
        menu.addAction(icon("activity"), tr("Діагностика", "Diagnose"), self.diagnose)
        menu.addAction(
            icon("search"),
            tr("Розпізнати на Modrinth", "Identify on Modrinth"),
            self.local,
        ).setEnabled(bool(self.files))
        menu.addSeparator()
        menu.addAction(
            icon("refresh"), tr("Перевірити перехід", "Check migration"), self.migrate
        )
        menu.addAction(
            icon("layers"), tr("Порівняти збірки", "Compare instances"), self.compare
        )
        menu.addSeparator()
        menu.addAction(icon("undo"), tr("Скасувати зміни", "Undo changes"), self.undo)
        menu.exec(self.tools_btn.mapToGlobal(self.tools_btn.rect().bottomLeft()))
        menu.deleteLater()

    def focus_query(self):
        self.query.setFocus()
        self.query.selectAll()

    @property
    def browsing(self):
        return self.view in ("catalog", "packs")

    def enter_search(self):
        if self.browsing:
            self.search()
        elif self.list.count():
            self.list.setFocus()
            self.list.setCurrentRow(0)

    def filter_items(self, value):
        self.filters[self.view] = value
        if not self.browsing:
            self.render()

    def compact(self, checked):
        self.list.compact = checked
        self.density.setIcon(icon("normal" if checked else "compact"))
        self.list.doItemsLayout()
        try:
            self.window.config.update(compact_mods=checked)
        except OSError as exc:
            self.status.setText(str(exc))

    def mode_widgets(self):
        local = self.view == "local"
        catalog = self.browsing
        packs = self.view == "packs"
        self.update_header()
        self.pack_actions.refresh()
        self.query.setEnabled(bool(self.data) or packs)
        for control in (self.density, self.sort, self.state):
            control.setEnabled(bool(self.data))
        self.sections[self.view].setChecked(True)
        self.list.local = local
        self.list.selectable = not catalog
        self.list.setSelectionMode(
            QAbstractItemView.ExtendedSelection
            if not catalog
            else QAbstractItemView.SingleSelection
        )
        self.query.blockSignals(True)
        self.query.setText(self.filters[self.view])
        self.query.blockSignals(False)
        placeholder = (
            tr("Знайти мод на Modrinth", "Search Modrinth")
            if catalog
            else tr(
                "Пошук за назвою, автором або файлом", "Search by name, author or file"
            )
        )
        if packs:
            placeholder = tr("Знайти збірку на Modrinth", "Search Modrinth modpacks")
        self.query.setPlaceholderText(placeholder + "   ·   Ctrl+F")
        self.category.setVisible(self.view == "catalog")
        self.pack_game.setVisible(packs)
        self.pack_loader.setVisible(packs)
        self.isolate_btn.setVisible(not packs)
        for control in (self.state, self.sort, self.density, self.folder):
            control.setVisible(local)
        for control in (
            self.search_btn,
            self.order,
            self.prev,
            self.page_label,
            self.next,
        ):
            control.setVisible(catalog)
        self.refresh_btn.setVisible(self.view == "updates")
        self.selection_changed()

    def refresh(self):
        self.data = self.window.current_instance
        self.files = []
        self.hits = []
        self.updates = []
        self.available = {}
        self.known = {}
        self.page_number = 0
        self.history_button()
        self.status.clear()
        self.view = "local"
        self.filters = dict.fromkeys(self.filters, "")
        self.state.setCurrentIndex(0)
        self.mode_widgets()
        self.area.setEnabled(True)
        self.sections["local"].setEnabled(bool(self.data))
        self.export_btn.setEnabled(bool(self.data))
        self.tools_btn.setEnabled(bool(self.data))
        self.isolate_btn.setEnabled(False)
        d = self.data
        modded = bool(d and d["loader_type"] != "Vanilla")
        for control in (self.sections["catalog"], self.update_btn):
            control.setEnabled(modded)
        self.scan()
        if not d:
            self.empty(
                tr("Додайте першу збірку", "Add your first instance"),
                tr(
                    "Відкрийте «Готові збірки» для пошуку на Modrinth або імпортуйте власний архів.",
                    "Browse Modpacks on Modrinth or import a local archive.",
                ),
            )

    def update_header(self):
        if self.view == "packs":
            self.header.setText(tr("Збірки Modrinth", "Modrinth modpacks"))
            self.header.setToolTip(self.header.text())
            self.subtitle.setText(
                tr(
                    "Знайдіть збірку та виберіть версію для встановлення.",
                    "Find a pack and choose a version to install.",
                )
            )
            return
        d = self.data
        self.header.setText(
            d["name"] if d else tr("Виберіть збірку", "Select an instance")
        )
        self.header.setToolTip(self.header.text())
        self.subtitle.setText(
            f"Minecraft {d['version']}   ·   {d['loader_type']} {d.get('loader_version') or ''}"
            if d
            else tr(
                "Відкрийте бібліотеку або імпортуйте збірку",
                "Open the library or import a pack",
            )
        )

    def scan(self):
        self.revision += 1
        revision = self.revision
        self.inventory.requested = revision
        paths = mods.mod_files(self.data) if self.data else []
        self.isolate_btn.setEnabled(
            bool(
                paths
                and self.data["loader_type"] != "Vanilla"
                and any(p.suffix == ".jar" for p in paths)
            )
        )
        self.sections["local"].setText(
            tr("Мої моди", "My mods") + (f"   {len(paths)}" if paths else "")
        )
        if not paths:
            self.scanned(revision, ([], {}))
            return
        if not self.files and self.view == "local":
            self.generation += 1
            self.list.clear()
            self.count.clear()
            self.empty(tr("Зчитування модів…", "Reading mods…"))
        inventory = self.inventory
        loader_type = self.data["loader_type"]
        QThreadPool.globalInstance().start(
            lambda: inventory.scan(revision, paths, loader_type)
        )

    def scan_progress(self, revision, count, total):
        if revision == self.revision and self.view == "local" and not self.files:
            self.empty(tr("Зчитування модів…", "Reading mods…"), f"{count} / {total}")

    def scanned(self, revision, result):
        if revision != self.revision:
            return
        self.files, thumbnails = result
        self.thumbnails = {
            name: QIcon(QPixmap.fromImage(image)) for name, image in thumbnails.items()
        }
        if self.view == "local":
            self.render(preserve=True)

    def switch(self, view):
        if self.task or (not self.data and view != "packs"):
            return
        self.status.clear()
        if view in ("catalog", "packs") and view != self.view:
            self.hits = []
            self.page_number = 0
        self.view = view
        self.mode_widgets()
        self.render()
        if self.browsing and not self.hits:
            self.search()
        elif view == "updates":
            self.check_updates()

    def empty(self, title, note="", browse=False):
        self.empty_title.setText(title)
        self.empty_note.setText(note)
        self.browse_btn.setVisible(browse)
        self.stack.setCurrentIndex(1)

    def current(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def render(self, *_, preserve=False):
        before = self.current() if preserve else None
        scroll = self.list.verticalScrollBar().value() if preserve else 0
        chosen = (
            {e.path.name.removesuffix(".disabled") for e in self.selected() if e.path}
            if preserve
            else set()
        )
        self.generation += 1
        self.list.blockSignals(True)
        self.list.setUpdatesEnabled(False)
        self.list.clear()
        try:
            self.populate(before)
            if chosen:
                for i in range(self.list.count()):
                    item = self.list.item(i)
                    path = item.data(Qt.UserRole).path
                    item.setSelected(
                        bool(path and path.name.removesuffix(".disabled") in chosen)
                    )
        finally:
            self.list.setUpdatesEnabled(True)
            self.list.blockSignals(False)
        self.selection_changed()
        self.update_all_btn.setEnabled(bool(self.updates))
        self.update_all_btn.setText(
            tr("Оновити всі", "Update all")
            + (f"   {len(self.updates)}" if self.updates else "")
        )
        self.list.doItemsLayout()
        self.list.verticalScrollBar().setValue(scroll)

    def populate(self, before):
        query = self.query.text().casefold().strip()
        if self.browsing:
            packs = self.view == "packs"
            by_id = (
                {}
                if packs
                else {v["project_id"]: p for p, v in self.known.items() if v}
            )
            for h in self.hits:
                project = h["project_id"]
                info = ModInfo(h["title"], h["author"], description=h["description"])
                entry = Entry(
                    info,
                    by_id.get(project),
                    project=project,
                    downloads=h["downloads"],
                    pack=packs,
                )
                self.put(entry, before, h.get("icon_url"))
            self.prev.setEnabled(self.page_number > 0)
            self.next.setEnabled(len(self.hits) == 30)
            self.page_label.setText(str(self.page_number + 1))
            self.count.setText(
                tr(
                    "Modrinth   ·   Кожна збірка встановлюється в окрему папку.",
                    "Modrinth   ·   Each pack installs into a separate folder.",
                )
                if packs
                else tr(
                    "Обов’язкові залежності встановлюються разом із модом.",
                    "Required dependencies install with the mod.",
                )
            )
        else:
            local = self.view == "local"
            entries = self.files if local else self.updates
            if local:
                state = self.state.currentIndex()
                entries = [
                    e for e in entries if not state or e.disabled == (state == 2)
                ]
                keys = [
                    lambda e: e.info.name.casefold(),
                    lambda e: -e.size,
                    lambda e: -e.modified,
                ]
                entries.sort(key=keys[self.sort.currentIndex()])
            for entry in entries:
                if entry.matches(query):
                    if local and (release := self.known.get(entry.path)):
                        entry = replace(entry, project=release["project_id"])
                    self.put(entry, before)
        if self.list.count():
            self.stack.setCurrentIndex(0)
        elif not self.data and self.view != "packs":
            self.empty(tr("Збірку не вибрано", "No instance selected"))
        elif self.view == "local" and not self.files:
            if self.data["loader_type"] == "Vanilla":
                self.empty(
                    tr("Vanilla без модів", "Vanilla instance"),
                    tr(
                        "Для встановлення модів створіть збірку з Fabric, Forge, NeoForge або Quilt.",
                        "Create a Fabric, Forge, NeoForge or Quilt instance to install mods.",
                    ),
                )
            else:
                self.empty(
                    tr("Тут ще немає модів", "No mods yet"),
                    tr(
                        "У каталозі вже враховано версію гри та завантажувач.",
                        "The catalog is filtered for your game version and loader.",
                    ),
                    True,
                )
        elif self.view == "updates" and not self.updates:
            self.empty(
                tr("Немає доступних оновлень", "No updates available"),
                tr(
                    "Перевіряються моди, розпізнані на Modrinth.",
                    "Only mods identified on Modrinth can be checked.",
                ),
            )
        else:
            self.empty(
                tr("Збігів немає", "No matches"),
                tr("Змініть запит або фільтри.", "Try another search or filter."),
            )

    def put(self, entry, before, url=None):
        info = entry.info
        details = [
            info.name,
            info.author,
            info.version,
            info.description,
            entry.path.name if entry.path else "",
        ]
        item = QListWidgetItem()
        item.setData(Qt.UserRole, entry)
        item.setData(
            Qt.AccessibleTextRole,
            "  ".join(
                filter(None, [info.name, info.version, entry.summary(), entry.action()])
            ),
        )
        if entry.local and entry.project:
            details.append(tr("Розпізнано на Modrinth", "Identified on Modrinth"))
        item.setToolTip("<p>" + "<br>".join(escape(v) for v in details if v) + "</p>")
        if entry.path and (
            image := self.thumbnails.get(entry.path.name.removesuffix(".disabled"))
        ):
            item.setIcon(image)
        if url:
            self.add_icon(item, url)
        self.list.addItem(item)
        if before and (
            (
                entry.path
                and before.path
                and entry.path.name.removesuffix(".disabled")
                == before.path.name.removesuffix(".disabled")
            )
            or (entry.project and entry.project == before.project)
        ):
            self.list.setCurrentItem(item)

    def selected(self):
        if self.browsing:
            return []
        return [item.data(Qt.UserRole) for item in self.list.selectedItems()]

    def apply_selection(self):
        if self.view == "updates":
            self.update_selected()
        elif self.view == "local":
            self.set_enabled(all(e.disabled for e in self.selected()))

    def selection_changed(self):
        local = self.view == "local"
        updates = self.view == "updates"
        selected = self.selected()
        count = len(selected)
        self.all_btn.setVisible((local or updates) and self.list.count() > count)
        self.folder.setVisible(local and not count and bool(self.data))
        self.undo_btn.setVisible(
            not count and (updates or (local and bool(self.history)))
        )
        for btn in (self.enable_btn, self.disable_btn, self.delete_btn):
            btn.setVisible(local and bool(count))
        self.clear_btn.setVisible(bool(count))
        self.local_update_btn.setVisible(
            local
            and bool(count)
            and bool(self.data)
            and self.data["loader_type"] != "Vanilla"
        )
        self.update_all_btn.setVisible(updates and not count)
        self.update_selected_btn.setVisible(updates and bool(count))
        if updates and count:
            self.update_selected_btn.setText(
                tr("Оновити вибрані", "Update selected") + f"   {count}"
            )
        if count:
            self.enable_btn.setEnabled(any(e.disabled for e in selected))
            self.disable_btn.setEnabled(any(not e.disabled for e in selected))
            self.count.setText(
                tr(
                    f"Вибрано {count} з {self.list.count()}",
                    f"Selected {count} of {self.list.count()}",
                )
            )
        elif updates:
            self.count.setText(
                tr("Доступні оновлення", "Available updates")
                + f"   {self.list.count()}"
            )
        elif local:
            total = len(self.files)
            off = sum(e.disabled for e in self.files)
            self.count.setText(
                tr(
                    f"Показано {self.list.count()} з {total}     ·     Увімкнено {total - off}     ·     Вимкнено {off}",
                    f"Showing {self.list.count()} of {total}     ·     Enabled {total - off}     ·     Disabled {off}",
                )
                if total
                else ""
            )

    def history_button(self):
        self.history = mods.last_action(self.data) if self.data else None
        label = {
            "activate": tr("Відкотити встановлення", "Undo installation"),
            "remove": tr("Повернути видалені", "Restore removed mods"),
            "update_all": tr("Відкотити оновлення", "Roll back updates"),
            "update_selected": tr("Відкотити оновлення", "Roll back updates"),
        }.get(self.history, tr("Скасувати зміни", "Undo changes"))
        self.undo_btn.setText(label)
        self.undo_btn.setEnabled(bool(self.history))

    def toggle(self):
        entry = self.current()
        if entry and entry.path:
            self.set_enabled(entry.disabled, [entry])

    def set_enabled(self, enabled, entries=None):
        entries = self.selected() if entries is None else entries
        if not entries or self.task:
            return
        if enabled:
            self.review_enable(entries)
            return
        self.apply_toggle(self.review_removal(entries, delete=False), False)

    def review_enable(self, entries):
        chosen = {e.path for e in entries if e.disabled}
        if not chosen or not self.inventory_current():
            return
        files = {e.path: e.info for e in self.files}

        def inspect(notify):
            notify(tr("Перевірка залежностей…", "Checking dependencies…"))
            return activation.plan(self.data, files, chosen, self.known, Task.check)

        def reviewed(plan):
            self.known = plan.known
            others = plan.paths - chosen
            if others or plan.downloads or plan.unknown:
                details = [tr("Вибрані моди", "Selected mods")]
                details.extend(sorted(files[p].name for p in chosen))
                if others:
                    details.extend(["", tr("Також увімкнуться", "Also enable")])
                    details.extend(sorted(files[p].name for p in others))
                if plan.downloads:
                    details.extend(
                        ["", tr("Завантажити з Modrinth", "Download from Modrinth")]
                    )
                    details.extend(
                        sorted(mods.primary_file(v)["filename"] for v in plan.downloads)
                    )
                if plan.unknown:
                    details.extend(
                        [
                            "",
                            tr(
                                "Не вдалося перевірити залежності",
                                "Dependencies could not be verified",
                            ),
                        ]
                    )
                    details.extend(sorted(p.name for p in plan.unknown))
                if plan.downloads:
                    note = tr(
                        "Відсутні моди буде встановлено разом із вибраними. Перевірте список і довіряйте лише відомим джерелам. Усі зміни можна відкотити разом.",
                        "Missing mods will be installed with your selection. Review the list and only install trusted mods. You can undo the entire change.",
                    )
                    button = tr("Встановити й увімкнути", "Install and enable")
                else:
                    note = tr(
                        "Перевірте список модів, які будуть увімкнені.",
                        "Review the mods that will be enabled.",
                    )
                    button = (
                        tr("Увімкнути разом", "Enable together")
                        if others
                        else tr("Увімкнути", "Enable")
                    )
                if not self.confirm_batch(
                    tr("Залежності модів", "Mod dependencies"), note, details, button
                ):
                    return
            if not self.inventory_current():
                return
            if not plan.downloads:
                self.apply_toggle([p.name for p in plan.paths], True)
                return
            self.stop_btn.setEnabled(True)
            self.stop_btn.show()
            self.run(
                lambda notify: activation.install(
                    self.data, files, plan, notify, Task.check
                ),
                self.changed,
            )

        self.stop_btn.setEnabled(True)
        self.stop_btn.show()
        self.run(inspect, reviewed)

    def apply_toggle(self, names, enabled):
        if not names:
            return

        def toggled(changes):
            def renamed(path):
                return (
                    path.with_name(changes[path.name]) if path.name in changes else path
                )

            self.known = {
                renamed(path): release for path, release in self.known.items()
            }
            self.window.reload(self.data["name"])
            self.files = [replace(row, path=renamed(row.path)) for row in self.files]
            self.updates = [
                replace(row, path=renamed(row.path)) for row in self.updates
            ]
            self.isolate_btn.setEnabled(
                self.data["loader_type"] != "Vanilla"
                and any(not e.disabled for e in self.files)
            )
            self.render(preserve=True)
            self.list.setFocus()
            if len(names) > 1:
                self.status.setText(
                    (
                        tr("Увімкнено", "Enabled")
                        if enabled
                        else tr("Вимкнено", "Disabled")
                    )
                    + f"   ·   {len(changes)}"
                )

        self.run(lambda _: mods.set_enabled(self.data, names, enabled), toggled)

    def confirm_batch(
        self, title, summary, lines, button, *, danger=False, together=None
    ):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(620 if together else 530, 395 if together else 365)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        heading = QLabel(title)
        heading.setObjectName("brand")
        layout.addWidget(heading)
        note = QLabel(summary)
        note.setTextFormat(Qt.PlainText)
        note.setWordWrap(True)
        note.setObjectName("muted")
        layout.addWidget(note)
        details = QPlainTextEdit()
        details.setObjectName("modDetails")
        details.setReadOnly(True)
        details.setPlainText("\n".join(lines))
        layout.addWidget(details, 1)
        buttons = row(layout)
        buttons.addStretch()
        cancel = action(buttons, tr("Скасувати", "Cancel"), dialog.reject)
        cancel.setDefault(True)
        accept = action(buttons, button, dialog.accept)
        accept.setObjectName(
            "subtle" if together else ("removeMods" if danger else "findMods")
        )
        accept.setAutoDefault(False)
        if together:
            include = action(buttons, together, lambda: dialog.done(WITH_DEPENDENTS))
            include.setObjectName("removeMods" if danger else "findMods")
            include.setAutoDefault(False)
        return dialog.exec()

    def delete_selected(self):
        self.remove_entries(self.selected())

    def remove_entries(self, entries):
        if not entries or self.task:
            return
        names = self.review_removal(entries, delete=True)
        if names:
            self.run(lambda _: mods.remove_mods(self.data, names), self.changed)

    def inventory_current(self):
        # Never advise on a stale scan after manual file edits.
        try:
            stale = {e.path for e in self.files} != set(
                mods.mod_files(self.data)
            ) or any(
                (stat := e.path.stat()).st_mtime != e.modified or stat.st_size != e.size
                for e in self.files
            )
        except OSError:
            stale = True
        if stale:
            self.refresh()
            self.status.setText(
                tr(
                    "Список модів змінився. Перевірте вибір ще раз.",
                    "The mod list changed. Please review your selection again.",
                )
            )
            return False
        return True

    def review_removal(self, entries, *, delete):
        if not self.inventory_current():
            return []
        files = {e.path: e.info for e in self.files}
        selected = {e.path for e in entries if delete or not e.disabled}
        affected, unknown = dependency_impact(files, selected, self.known)
        if not delete and not affected and not unknown:
            return [p.name for p in selected]

        def display(path):
            return files[path].name or path.name

        lines = []
        if affected:
            lines.append(
                tr("Залежний мод  →  потрібні моди", "Dependent mod  →  required mods")
            )
            for path, sources in sorted(
                affected.items(), key=lambda item: display(item[0]).casefold()
            ):
                labels = ", ".join(sorted(map(display, sources), key=str.casefold))
                lines.append(f"{display(path)}  →  {labels}")
            lines.append("")
        if unknown:
            lines.append(
                tr("Немає даних про залежності", "Dependency data unavailable")
            )
            lines.extend(sorted(p.name for p in unknown))
            lines.append("")
        lines.append(tr("Вибрані файли", "Selected files"))
        lines.extend(sorted((p.name for p in selected), key=str.casefold))
        title = tr(f"Видалити моди • {len(selected)}", f"Remove mods • {len(selected)}")
        notes = []
        together = None
        if affected:
            title = tr(
                "Інші моди залежать від вибраних", "Other mods depend on your selection"
            )
            notes.append(
                tr(
                    "Без вибраних модів наведені нижче моди можуть завадити запуску гри. Ви можете видалити їх разом.",
                    "The mods below may prevent the game from starting without the selected mods. You can remove them together.",
                )
                if delete
                else tr(
                    "Якщо залишити наведені нижче моди активними без потрібних залежностей, гра може не запуститися.",
                    "Leaving the mods below enabled without their dependencies may prevent the game from starting.",
                )
            )
            total = len(selected) + len(affected)
            together = (
                tr("Видалити разом", "Remove together")
                if delete
                else tr("Вимкнути разом", "Disable together")
            ) + f"   ·   {total}"
        if unknown:
            if not affected:
                title = tr(
                    "Неповна перевірка залежностей", "Incomplete dependency check"
                )
            notes.append(
                tr(
                    "Частину файлів не вдалося перевірити.",
                    "Some files could not be checked.",
                )
            )
        if delete:
            notes.append(
                tr(
                    "Вибрані файли можна повернути з історії збірки.",
                    "Removed files can be restored from instance history.",
                )
            )
        if affected:
            button = tr("Лише вибрані", "Selected only") + f"   ·   {len(selected)}"
        elif not delete:
            button = tr("Усе одно вимкнути", "Disable anyway")
        elif unknown:
            button = tr("Усе одно видалити", "Remove anyway")
        else:
            button = tr("Видалити", "Remove")
        choice = self.confirm_batch(
            title,
            " ".join(notes),
            lines,
            button,
            danger=delete or not affected,
            together=together,
        )
        if not choice or not self.inventory_current():
            return []
        if choice == WITH_DEPENDENTS:
            selected.update(affected)
        return sorted((p.name for p in selected), key=str.casefold)

    def update_all(self):
        self.update_batch(self.updates, selected_only=False)

    def update_selected(self):
        entries = self.selected()
        if self.task or not entries:
            return
        if self.view == "local":
            self.check_updates(requested={e.path for e in entries})
        elif self.view == "updates":
            self.update_batch(entries, selected_only=True)

    def update_batch(self, entries, *, selected_only, skipped=()):
        if self.task or not entries:
            return
        items = list(entries)
        targets = {e.project: e.update_id for e in items}
        needs_check = selected_only and any(
            dep.get("dependency_type") == "required"
            for version in targets.values()
            for dep in self.available.get(version, {}).get("dependencies", [])
        )
        if not needs_check:
            self.review_updates(items, selected_only, skipped)
            return

        def preview(notify):
            notify(tr("Перевірка залежностей…", "Checking dependencies…"))
            return mods.update_dependencies(
                self.data, self.known, targets, self.available, Task.check
            )

        def resolved(extra):
            by_path = {e.path: e.info for e in self.files}
            additions = []
            new_files = []
            for path, version in extra:
                if path is None:
                    new_files.append(mods.primary_file(version)["filename"])
                else:
                    self.available[version["id"]] = version
                    additions.append(
                        self.update_entry(path, self.known[path], version, by_path)
                    )
            if additions:
                lines = [tr("Потрібно додати", "Required updates")]
                lines.extend(f"{e.info.name}    {e.summary()}" for e in additions)
                lines.extend(["", tr("Уже вибрано", "Already selected")])
                lines.extend(e.info.name for e in items)
                if not self.confirm_batch(
                    tr("Потрібні додаткові оновлення", "Additional updates required"),
                    tr(
                        "Для цього оновлення потрібні нові версії залежностей. Додайте їх до вибору й перегляньте зміни перед встановленням.",
                        "The selected versions require these updates. Add them to your selection to review all changes before updating.",
                    ),
                    lines,
                    tr("Додати до вибраних", "Add to selection")
                    + f"   ·   {len(additions)}",
                ):
                    return
                items.extend(additions)
                self.select_updates(items)
            self.review_updates(items, True, skipped, new_files)

        self.stop_btn.setEnabled(True)
        self.stop_btn.show()
        self.run(preview, resolved)

    def select_updates(self, items):
        if self.view == "catalog":
            self.switch("local")
        paths = {e.path for e in items}
        visible = {
            self.list.item(i).data(Qt.UserRole).path for i in range(self.list.count())
        }
        if not paths <= visible:
            self.query.clear()
            if self.view == "local":
                self.state.setCurrentIndex(0)
        if self.view == "updates":
            # A pinned dependency may differ from the latest release or be
            # absent from the previous combined update results.
            rows = {e.path: e for e in self.updates}
            rows.update({e.path: e for e in items})
            self.updates = list(rows.values())
            self.render(preserve=True)
        self.list.blockSignals(True)
        try:
            for i in range(self.list.count()):
                item = self.list.item(i)
                item.setSelected(item.data(Qt.UserRole).path in paths)
        finally:
            self.list.blockSignals(False)
        self.selection_changed()

    def review_updates(self, items, selected_only, skipped, new_files=()):
        if selected_only:
            title = tr(
                f"Оновити вибрані моди • {len(items)}",
                f"Update selected mods • {len(items)}",
            )
            summary = tr(
                "Оновляться лише вибрані моди. Нові обов’язкові залежності буде додано автоматично. Вимкнені моди залишаться вимкненими.",
                "Only selected mods will be updated. New required dependencies will be installed automatically. Disabled mods stay disabled.",
            )
        else:
            title = tr(
                f"Оновити всі моди • {len(items)}", f"Update all mods • {len(items)}"
            )
            summary = tr(
                "Буде застосовано всі знайдені оновлення разом із потрібними залежностями, навіть якщо список відфільтровано. Вимкнені моди залишаться вимкненими. Усі зміни можна відкотити разом.",
                "Applies all available updates and required dependencies, including filtered results. Disabled mods stay disabled. You can roll back this entire update.",
            )
        lines = [f"{e.info.name}    {e.summary()}" for e in items]
        if new_files:
            lines.extend(
                ["", tr("Нові обов’язкові залежності", "New required dependencies")]
            )
            lines.extend(sorted(new_files, key=str.casefold))
        remaining = set(skipped) - {i.path for i in items}
        skipped = [e.info.name for e in self.files if e.path in remaining]
        if skipped:
            lines.extend(["", tr("Без доступних оновлень", "No updates found")])
            lines.extend(sorted(skipped, key=str.casefold))
        if not self.confirm_batch(
            title,
            summary,
            lines,
            tr("Оновити вибрані", "Update selected")
            if selected_only
            else tr("Оновити всі", "Update all"),
        ):
            return
        targets = [
            (e.path.name, e.project, self.known[e.path]["id"], e.update_id)
            for e in items
        ]
        self.stop_btn.setEnabled(True)
        self.stop_btn.show()

        def updated(message):
            in_library = self.view != "updates"
            self.changed(message)
            if in_library:
                return
            self.view = "updates"
            self.mode_widgets()
            self.render()
            if selected_only:
                self.check_updates(completed=message)
                return
            self.empty(
                tr("Моди оновлено", "Mods updated"),
                tr(
                    "Усі попередні версії можна повернути кнопкою «Відкотити оновлення».",
                    "Use “Roll back updates” to restore all previous versions.",
                ),
            )

        self.run(
            lambda notify: mods.update_all(
                self.data, targets, notify, Task.check, selected_only=selected_only
            ),
            updated,
        )

    def update_entry(self, path, old, new, by_path):
        info = by_path.get(path) or describe(path, self.data["loader_type"])
        return Entry(
            replace(info, version=old["version_number"]),
            path,
            project=old["project_id"],
            update=new["version_number"],
            update_id=new["id"],
        )

    def check_updates(self, *, completed="", requested=None):
        if requested is None:
            self.empty(tr("Перевіряємо оновлення…", "Checking for updates…"))
        self.stop_btn.setEnabled(True)
        self.stop_btn.show()

        def job(notify):
            installed = mods.identify_paths(mods.mod_files(self.data), check=Task.check)

            def progress(message):
                Task.check()
                notify(message)

            result = mods.updates(
                self.data, progress, installed=installed, only=requested
            )
            Task.check()
            return installed, result

        def show(result):
            self.known, entries = result
            self.history_button()
            by_path = {e.path: e.info for e in self.files}
            self.available = {new["id"]: new for _, _, new in entries}
            updates = []
            for path, old, new in entries:
                if requested is not None and path not in requested:
                    continue
                updates.append(self.update_entry(path, old, new, by_path))
            if requested is not None:
                self.render(preserve=True)
                if updates:
                    skipped = requested - {e.path for e in updates}
                    self.update_batch(updates, selected_only=True, skipped=skipped)
                else:
                    self.status.setText(
                        tr(
                            "Modrinth не знайшов сумісних оновлень для вибраних модів.",
                            "Modrinth found no compatible updates for the selected mods.",
                        )
                    )
                return
            self.updates = updates
            self.render()
            if completed:
                self.status.setText(completed)

        self.run(job, show)

    def isolate(self, *, suggested="startup"):
        if self.task or not self.data:
            return
        try:
            dialog = IsolationDialog(self.data, self, suggested=suggested)
        except OSError as exc:
            self.status.setText(str(exc))
            return
        if dialog.exec() != QDialog.Accepted:
            return
        retries = dialog.retries.value()
        resume = dialog.resume.isChecked()
        world = dialog.selection(self.window.nick.text().strip())
        self.stop_btn.setEnabled(True)
        self.stop_btn.show()
        custom = profiles.options(self.data, self.window.config)
        ram = custom.get("ram_mb", self.window.ram.value())
        options = {
            k: custom.get(k, self.window.config.get(k))
            for k in ("java_path", "java_dir")
        }
        self.run(
            lambda notify: isolation.run(
                self.data,
                ram,
                options,
                notify,
                QThread.currentThread().isInterruptionRequested,
                world=world,
                retries=retries,
                resume=resume,
                confirm=QThread.currentThread().confirmation.emit,
                offer_skip=QThread.currentThread().cannot_join.emit,
            ),
            self.report,
        )

    def run(self, job, done):
        if self.task:
            return
        self.status.setToolTip("")
        self.area.setEnabled(False)
        self.import_btn.setEnabled(False)
        self.export_btn.setEnabled(False)
        self.tools_btn.setEnabled(False)
        self.window.tabs.setTabEnabled(0, False)
        self.window.tabs.setTabEnabled(2, False)
        self.status.setText(tr("Зачекайте…", "Working…"))
        self.task = Task(job, done)
        self.task.optional.connect(self.select_optional)
        self.task.progress_bytes.connect(self.transfer_progress)
        self.pause_btn.setText(tr("Пауза", "Pause"))
        self.task.message.connect(self.status.setText)
        self.task.confirmation.connect(self.wait_for_player)
        self.task.cannot_join.connect(self.offer_skip)
        self.task.finished.connect(self.finished)
        self.task.start()

    def finished(self):
        task, self.task = self.task, None
        task.deleteLater()
        self.pause_btn.hide()
        self.wait_for_player(None)
        self.offer_skip(None)
        self.stop_btn.hide()
        self.window.tabs.setTabEnabled(0, True)
        self.window.tabs.setTabEnabled(2, True)
        self.import_btn.setEnabled(True)
        self.area.setEnabled(True)
        self.export_btn.setEnabled(bool(self.data))
        self.tools_btn.setEnabled(bool(self.data))
        self.status.clear()
        if task.error:
            if task.cancelled:
                if self.view != "packs":
                    self.switch("local")
            elif self.stack.currentIndex() == 1 and (self.data or self.view == "packs"):
                self.empty(
                    tr("Операцію не завершено", "Operation incomplete"),
                    tr(
                        "Повторіть спробу або перевірте з’єднання.",
                        "Retry or check your connection.",
                    ),
                )
            self.status.setText(task.error[:240])
            self.status.setToolTip(task.error)
        else:
            task.done(task.value)

    def search(self):
        if self.task or not self.browsing:
            return
        self.pack_filters = {
            "version": self.pack_game.text().strip(),
            "loader_type": self.pack_loader.currentData(),
        }
        self.params = (
            self.query.text().strip(),
            "" if self.view == "packs" else self.category.currentData(),
            self.order.currentData(),
        )
        self.page(0, first=True)

    def page(self, step, *, first=False):
        number = 0 if first else self.page_number + step
        params = self.params

        def job(notify):
            if self.view == "packs":
                return mods.search(
                    self.pack_filters, *params, offset=number * 30, packs=True
                ), self.known
            hits = mods.search(self.data, *params, offset=number * 30)
            known = self.known
            if not known and hits:
                try:
                    known = mods.identify(self.data, True)
                except (OSError, ValueError):
                    known = {}
            return hits, known

        def show(result):
            hits, self.known = result
            if not hits and number > 0:
                self.render(preserve=True)
                self.next.setEnabled(False)
                return
            self.hits = hits
            self.page_number = number
            self.render()

        if not self.hits:
            self.empty(tr("Відкриваємо каталог…", "Loading the catalog…"))
        self.run(job, show)

    def local(self):
        def show(entries):
            self.known = entries
            self.switch("local")
            self.status.setText(
                f"Modrinth   •   {sum(bool(v) for v in entries.values())} / {len(entries)}"
            )

        self.run(lambda _: mods.identify(self.data, True), show)

    def primary(self):
        entry = self.current()
        if not entry or self.task:
            return
        if entry.pack:
            self.choose_pack(entry)
        elif entry.update:
            self.update_batch([entry], selected_only=True)
        elif entry.local or entry.disabled:
            self.toggle()
        elif entry.path:
            self.details()
        else:
            self.install_version(entry.project, None)

    def item_menu(self, pos):
        entry = self.current()
        if not entry:
            return
        menu = QMenu(self)
        menu.addAction(icon("details"), tr("Докладніше", "Details"), self.details)
        if entry.local or entry.disabled or entry.update or not entry.path:
            menu.addAction(entry.action(), self.primary)
        if (
            not entry.pack
            and not entry.disabled
            and self.data["loader_type"] != "Vanilla"
        ):
            menu.addAction(
                tr("Вибрати версію…", "Choose version…"), self.choose_version
            )
        if entry.path:
            menu.addSeparator()
            menu.addAction(
                icon("folder"), tr("Папка модів", "Mods folder"), self.open_folder
            )
            menu.addAction(
                tr("Копіювати назву файла", "Copy file name"),
                lambda: QApplication.clipboard().setText(entry.path.name),
            )
            if entry.local:
                menu.addSeparator()
                menu.addAction(
                    icon("trash"),
                    tr("Видалити мод…", "Remove mod…"),
                    lambda: self.remove_entries([entry]),
                )
        menu.exec(pos)
        menu.deleteLater()

    def details(self):
        entry = self.current()
        if not entry or self.task:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(
            tr("Про збірку", "Modpack details")
            if entry.pack
            else tr("Про мод", "Mod details")
        )
        dialog.resize(530, 380)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        top = row(layout)
        art = self.list.currentItem().icon()
        if not art.isNull():
            pic = QLabel()
            pic.setPixmap(art.pixmap(50, 50))
            top.addWidget(pic)
        title = QLabel()
        title.setTextFormat(Qt.PlainText)
        title.setText(entry.info.name)
        title.setWordWrap(True)
        title.setObjectName("brand")
        top.addWidget(title, 1)
        fields = [entry.info.description]
        if entry.info.author:
            fields.append(tr("Автори", "Authors") + "   ·   " + entry.info.author)
        if entry.info.version and not entry.update:
            fields.append(tr("Версія", "Version") + "   ·   " + entry.info.version)
        if entry.downloads is not None:
            fields.append(tr("Завантаження", "Downloads") + f"   {entry.downloads:,}")
        if entry.path:
            fields.extend(
                [entry.path.name, size_text(entry.size) if entry.size else ""]
            )
        if entry.update or entry.info.broken:
            fields.append(entry.summary())
        body = QPlainTextEdit()
        body.setObjectName("modDetails")
        body.setReadOnly(True)
        body.setPlainText("\n\n".join(filter(None, fields)))
        layout.addWidget(body, 1)
        buttons = row(layout)
        action(buttons, tr("Закрити", "Close"), dialog.reject)
        buttons.addStretch()
        if (
            not entry.pack
            and not entry.disabled
            and self.data["loader_type"] != "Vanilla"
        ):
            action(
                buttons, tr("Вибрати версію", "Choose version"), lambda: dialog.done(2)
            )
        if entry.local or entry.disabled or entry.update or not entry.path:
            action(buttons, entry.action(), dialog.accept).setObjectName("findMods")
        result = dialog.exec()
        if result == 2:
            self.choose_version()
        elif result == QDialog.Accepted:
            self.primary()

    def confirm(self, text):
        return (
            QMessageBox.question(
                self,
                "Modern MC",
                text,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        )

    def choose_version(self):
        entry = self.current()
        if not entry or entry.disabled:
            return

        def available(_):
            installed = self.known
            if entry.path and entry.path not in installed:
                installed = mods.identify(self.data, True)
            known = installed.get(entry.path)
            key = entry.project or (known and known["project_id"])
            return installed, key, mods.versions(self.data, key) if key else []

        def choose(result):
            self.known, key, items = result
            if not key:
                self.status.setText(
                    tr(
                        "Modrinth не розпізнав цей файл.",
                        "Modrinth could not identify this file.",
                    )
                )
                return
            if not items:
                self.status.setText(
                    tr("Немає сумісних версій", "No compatible versions")
                )
                return
            choices = {
                f"{v['version_number']}  •  {v['version_type']}  •  {v['date_published'][:10]}  [{v['id']}]": v
                for v in items
            }
            selected, ok = QInputDialog.getItem(
                self,
                "Modrinth",
                tr("Версія для встановлення", "Version to install"),
                list(choices),
                0,
                False,
            )
            if not ok:
                return
            version = choices[selected]
            old = self.known.get(entry.path)
            if old and version["date_published"] > old["date_published"]:
                self.available[version["id"]] = version
                update = self.update_entry(
                    entry.path, old, version, {entry.path: entry.info}
                )
                self.update_batch([update], selected_only=True)
            else:
                self.install_version(key, version["id"])

        self.run(available, choose)

    def install_version(self, key, version):
        def job(notify):
            changes, before = mods.plan(
                self.data, key, version, selected_only=self.view == "updates"
            )
            if not changes:
                return tr("Вже встановлено", "Already installed")
            message = mods.apply_mods(self.data, changes, before, notify)
            return message + f" • {len(changes)}"

        def installed(message):
            self.history_button()
            self.window.reload(self.data["name"])
            self.known = {}
            self.updates = []
            if self.view != "catalog":
                self.hits = []
            self.scan()
            if self.view == "catalog":

                def recognized(entries):
                    self.known = entries
                    self.render(preserve=True)
                    self.status.setText(message)

                self.run(lambda _: mods.identify(self.data, True), recognized)
            elif self.view == "updates":
                self.check_updates()
            else:
                self.status.setText(message)

        self.run(job, installed)

    def changed(self, message):
        self.window.reload(self.data["name"])
        self.refresh()
        self.status.setText(message)

    def undo(self):
        if self.confirm(
            tr("Повернути попередній набір модів?", "Restore the previous set of mods?")
        ):
            self.run(lambda _: mods.undo(self.data), self.changed)

    def export(self):
        dialog = ExportDialog(self.data, self)
        if dialog.exec() != QDialog.Accepted:
            return
        path, folders, disabled = dialog.filename, dialog.folders, dialog.disabled
        self.stop_btn.setEnabled(True)
        self.stop_btn.show()

        def job(notify):
            return export_pack(
                self.data,
                path,
                notify,
                folders=folders,
                disabled=disabled,
                cancelled=QThread.currentThread().isInterruptionRequested,
            )

        self.run(job, lambda result: show_export(self, result))

    def choose_pack(self, entry):
        def loaded(versions):
            if not versions:
                self.status.setText(
                    tr(
                        "Для цих фільтрів немає доступних .mrpack.",
                        "No .mrpack files match these filters.",
                    )
                )
                return
            versions.sort(key=lambda v: v["version_type"] != "release")
            dialog = PackDialog(self, self.window.instances, entry.info.name, versions)
            if dialog.exec() != QDialog.Accepted:
                return
            version, name = dialog.build.currentData(), dialog.name.text().strip()
            self.stop_btn.setEnabled(True)
            self.stop_btn.show()
            self.run(
                lambda notify: mods.install_pack(
                    self.window.instances, version, name, notify, Task.check
                ),
                self.imported,
            )

        self.run(lambda _: mods.pack_versions(self.pack_filters, entry.project), loaded)

    def imported(self, value):
        self.window.reload(value)
        self.window.tabs.setCurrentIndex(0)

    def import_pack(self):
        file = QFileDialog.getOpenFileName(
            self,
            tr("Імпорт збірки", "Import instance"),
            "",
            tr("Збірки (*.mrpack *.zip)", "Instances (*.mrpack *.zip)"),
        )[0]
        if not file:
            return
        name, ok = QInputDialog.getText(
            self,
            tr("Імпорт збірки", "Import instance"),
            tr(
                "Назва нової збірки. Імпортуйте лише з довірених джерел.",
                "New instance name. Only import from trusted sources.",
            ),
            text=Path(file).stem,
        )
        if ok and name.strip():
            self.stop_btn.setEnabled(True)
            self.stop_btn.show()
            self.run(
                lambda notify: mods.import_pack(
                    self.window.instances, file, name, notify, check=Task.check
                ),
                self.imported,
            )

    def report(self, text, *, action_label=None):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.header.text())
        dialog.resize(740, 480)
        box = QVBoxLayout(dialog)
        output = QPlainTextEdit()
        output.setReadOnly(True)
        output.setPlainText(text)
        box.addWidget(output)
        buttons = row(box)
        buttons.addStretch()
        action(buttons, tr("Закрити", "Close"), dialog.reject).setDefault(True)
        if action_label:
            button = action(buttons, action_label, dialog.accept)
            button.setAutoDefault(False)
            button.setObjectName("findMods")
        return dialog.exec() == QDialog.Accepted

    def diagnose(self):
        data = self.data

        def scan(_):
            log = crash_details(data["path"])
            return insights.diagnose(data, log), modernfix.offer(data, log)

        def show(result):
            text, fix = result
            label = tr("Виправити ModernFix…", "Repair ModernFix…") if fix else None
            if not self.report(text, action_label=label) or not fix:
                return
            if not self.confirm(
                tr(
                    "Повернути mixin.perf.clear_mixin_classinfo до стандартного значення false? Лаунчер збереже копію modernfix-mixins.properties у .mod-history. Зміна діятиме з наступного запуску.",
                    "Reset mixin.perf.clear_mixin_classinfo to its default value of false? A copy of modernfix-mixins.properties will be saved in .mod-history. The change takes effect on the next launch.",
                )
            ):
                return
            self.run(
                lambda _: modernfix.repair(data, fix),
                lambda backup: self.report(
                    tr(
                        "Параметр ModernFix відновлено. Резервна копія файлу",
                        "ModernFix setting restored. Backup file",
                    )
                    + "\n"
                    + str(backup)
                ),
            )

        self.run(scan, show)

    def migrate(self):
        def choose(items):
            version, ok = QInputDialog.getItem(
                self,
                "Minecraft",
                tr(
                    "Перевірити сумісність без зміни файлів",
                    "Check compatibility without modifying files",
                ),
                items,
                0,
                False,
            )
            if ok and version:
                self.run(lambda _: mods.migration(self.data, version), self.report)

        self.run(
            lambda _: compatible_releases(
                self.data["loader_type"], MinecraftRunner.get_vanilla_versions()
            ),
            choose,
        )

    def compare(self):
        others = {
            d["name"]: d
            for d in self.window.instances.get_all_instances()
            if d["path"] != self.data["path"]
        }
        if not others:
            self.status.setText(
                tr("Потрібна ще одна збірка", "Another instance is required")
            )
            return
        name, ok = QInputDialog.getItem(
            self, "Modern MC", tr("Порівняти з", "Compare with"), list(others), 0, False
        )
        if ok:
            self.run(lambda _: insights.compare(self.data, others[name]), self.report)
