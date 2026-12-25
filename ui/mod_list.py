"""A single delegate for local files, catalog results and available updates."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QEvent, QItemSelectionModel, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QListWidget,
    QStyle,
    QStyledItemDelegate,
    QToolTip,
)

from core.mod_info import ModInfo
from utils.i18n import tr

# Outline icons share the same 24 px grid and inherit the selected accent.
PATHS = {
    "import": "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
    "export": "M12 15V3m-5 5 5-5 5 5M4 15v5h16v-5",
    "layers": "m3 7 9-5 9 5-9 5zM3 12l9 5 9-5M3 17l9 5 9-5",
    "catalog": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM16 8l-2.5 5.5L8 16l2.5-5.5z",
    "refresh": "M20 5v5h-5M4 19v-5h5M4.6 9a8 8 0 0 1 15-1l.4 2M4 14l.4 2a8 8 0 0 0 15-1",
    "search": "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6",
    "folder": "M3 6a1 1 0 0 1 1-1h5l2 3h9a1 1 0 0 1 1 1v10H3z",
    "tools": "M3 6h4m4 0h10M3 12h10m4 0h4M3 18h4m4 0h10M7 4h4v4H7zm6 6h4v4h-4zm-6 6h4v4H7z",
    "activity": "M2 12h5l3-9 4 18 3-9h5",
    "down": "m6 9 6 6 6-6",
    "back": "m15 6-6 6 6 6",
    "forward": "m9 6 6 6-6 6",
    "compact": "M4 5h16M4 10h16M4 15h16M4 20h16",
    "normal": "M4 4h16v6H4zM4 14h16v6H4z",
    "undo": "M4 4v7h7M4 11l4-4a7 7 0 1 1 1 11",
    "details": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v5m0-9v.5",
    "check": "M4 12l5 5L20 6",
    "trash": "M3 6h18M9 6V3h6v3m4 0-1 15H6L5 6m5 4v7m4-7v7",
    "close": "m6 6 12 12M6 18 18 6",
}


@lru_cache(maxsize=96)
def icon(key, color="#ccd4d5"):
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path d="{PATHS[key]}" stroke="{color}" stroke-width="1.85" '
        'stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>'
    )
    image = QPixmap(48, 48)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    return QIcon(image)


def size_text(size):
    if size < 1024**2:
        return f"{max(1, round(size / 1024))} " + tr("КБ", "KB")
    return f"{size / 1024**2:.1f} " + tr("МБ", "MB")


class FilterBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        icon("down").paint(
            painter, self.width() - 24, (self.height() - 16) // 2, 16, 16
        )
        painter.end()


@dataclass(frozen=True)
class Entry:
    info: ModInfo
    path: Path | None = None
    size: int = 0
    modified: float = 0
    project: str = ""
    downloads: int | None = None
    update: str = ""
    update_id: str = ""
    pack: bool = False

    @property
    def disabled(self):
        return bool(self.path and self.path.name.endswith(".disabled"))

    @property
    def local(self):
        return self.downloads is None and not self.update

    def summary(self):
        if self.info.broken:
            return tr("Не вдалося прочитати JAR", "Could not read JAR")
        if self.update:
            suffix = "   ·   " + tr("Вимкнено", "Disabled") if self.disabled else ""
            return f"{self.info.version}   →   {self.update}{suffix}"
        if self.downloads is not None:
            return self.info.description
        return self.info.author or self.path.name

    def action(self):
        if self.pack:
            return tr("Вибрати", "Choose")
        if self.update:
            return tr("Оновити", "Update")
        if self.disabled:
            return tr("Увімкнути", "Enable")
        if self.local:
            return tr("Вимкнути", "Disable")
        if self.path:
            return tr("Встановлено", "Installed")
        return tr("Встановити", "Install")

    def matches(self, query):
        return (
            query
            in " ".join(
                (
                    self.info.name,
                    self.info.author,
                    self.info.version,
                    self.path.name if self.path else "",
                )
            ).casefold()
        )


def targets(rect, entry):
    more = QRect(rect.right() - 44, rect.center().y() - 16, 32, 32)
    width = 52 if entry.local else 120
    return QRect(more.left() - width - 8, more.top(), width, 32), more


def checkbox(rect):
    return QRect(rect.left() + 15, rect.center().y() - 8, 16, 16)


def text(painter, rect, value, color, size=13, bold=False, align=Qt.AlignLeft):
    font = QFont("Segoe UI")
    font.setPixelSize(size)
    if bold:
        font.setWeight(QFont.DemiBold)
    painter.setFont(font)
    painter.setPen(QColor(color))
    label = painter.fontMetrics().elidedText(value, Qt.ElideRight, max(0, rect.width()))
    painter.drawText(rect, align | Qt.AlignVCenter, label)


def box(painter, rect, fill, radius=7):
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(fill))
    painter.drawRoundedRect(rect, radius, radius)


def artwork(painter, rect, image, name):
    clip = QPainterPath()
    clip.addRoundedRect(rect.toRectF(), 8, 8)
    painter.save()
    painter.setClipPath(clip, Qt.IntersectClip)
    if image and not image.isNull():
        painter.fillRect(rect, QColor("#343b3c"))
        image.paint(painter, rect)
    else:
        palette = ["#514678", "#305f60", "#395884", "#704552", "#765335"]
        painter.fillRect(rect, QColor(palette[sum(map(ord, name)) % len(palette)]))
        initials = "".join(word[:1] for word in name.split()[:2]).upper()
        text(painter, rect, initials or "?", "#f8fafc", 16, True, Qt.AlignCenter)
    painter.restore()


class ModDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        view = self.parent()
        return QSize(1, (48 if view.compact else 68) if view.local else 78)

    def paint(self, painter, option, index):
        entry = index.data(Qt.UserRole)
        view = self.parent()
        r = option.rect
        cursor = view.viewport().mapFromGlobal(view.cursor().pos())
        accent = view.accent
        selected = option.state & QStyle.State_Selected
        compact = view.compact and entry.local
        center = r.center().y()
        painter.save()
        painter.setClipRect(r)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        if selected:
            painter.fillRect(r, QColor(accent.red(), accent.green(), accent.blue(), 26))
            box(painter, QRect(r.x(), center - 16, 3, 32), accent, 1)
        elif option.state & QStyle.State_MouseOver:
            painter.fillRect(r, QColor("#2a3031"))
        painter.setPen(QColor("#323839"))
        painter.drawLine(r.left() + 15, r.bottom(), r.right() - 15, r.bottom())
        side = 32 if compact else (42 if entry.local else 48)
        if view.selectable:
            check = checkbox(r)
            if selected:
                box(painter, check, accent, 4)
                ink = "#203122" if accent.lightness() >= 145 else "#ffffff"
                icon("check", ink).paint(painter, check)
            else:
                painter.setBrush(QColor("#1a1e20"))
                painter.setPen(accent if check.contains(cursor) else QColor("#607073"))
                painter.drawRoundedRect(check, 4, 4)
        tile = QRect(
            r.x() + (46 if view.selectable else 16), center - side // 2, side, side
        )
        action, more = targets(r, entry)
        left = tile.right() + 14
        right = action.left() - 18
        if entry.disabled:
            painter.setOpacity(0.69)
        artwork(painter, tile, index.data(Qt.DecorationRole), entry.info.name)
        if entry.local:
            if r.width() >= 630:
                text(
                    painter,
                    QRect(right - 80, center - 13, 80, 26),
                    size_text(entry.size),
                    "#a1adaf",
                    13,
                    align=Qt.AlignRight,
                )
                right -= 100
            versions = min(210, r.width() // 4)
            version = (
                tr("Вимкнено", "Disabled") if entry.disabled else entry.info.version
            )
            text(
                painter,
                QRect(right - versions, center - 13, versions, 26),
                version,
                "#c5ced1",
            )
            right -= versions + 12
        if entry.downloads is not None:
            count = f"{entry.downloads:,}".replace(",", " ")
            text(
                painter,
                QRect(right - 124, center - 23, 124, 21),
                "↓  " + count,
                "#bec8cd",
                13,
                align=Qt.AlignRight,
            )
        title = QRect(left, center - (12 if compact else 23), right - left, 24)
        if entry.downloads is not None:
            title.setWidth(title.width() - 125)
        text(painter, title, entry.info.name, "#f1f5f6", 15, True)
        if entry.local and entry.project:
            x = left + painter.fontMetrics().horizontalAdvance(entry.info.name) + 7
            if x + 16 <= title.right():
                icon("check", view.highlight.name()).paint(
                    painter, x, title.center().y() - 8, 16, 16
                )
        if entry.downloads is not None:
            start = left + painter.fontMetrics().horizontalAdvance(entry.info.name) + 12
            if title.right() - start > 40:
                text(
                    painter,
                    QRect(start, title.y(), title.right() - start, 24),
                    entry.info.author,
                    "#a4b0b3",
                )
        if not compact:
            subtitle = QRect(left, center + 1, right - left, 21)
            color = (
                "#ffa489"
                if entry.info.broken
                else ("#bee497" if entry.update else "#a5b1b6")
            )
            text(painter, subtitle, entry.summary(), color)
        painter.setOpacity(1)
        hover = action.contains(cursor)
        if entry.local:
            switch = QRect(action.left() + 7, center - 11, 38, 22)
            fill = QColor("#50595c") if entry.disabled else accent
            box(painter, switch, fill.lighter(115) if hover else fill, 11)
            painter.setBrush(
                QColor(
                    "#eaf1f1" if entry.disabled or fill.lightness() < 145 else "#203122"
                )
            )
            painter.drawEllipse(
                switch.left() + (3 if entry.disabled else 19), center - 8, 16, 16
            )
        else:
            installed = entry.path and not entry.update and not entry.disabled
            if not installed:
                fill = QColor(accent)
                fill.setAlpha(63 if hover else 30)
                box(painter, action, fill)
            text(
                painter,
                action,
                entry.action(),
                "#abb7ba" if installed else view.highlight,
                13,
                True,
                Qt.AlignCenter,
            )
        if more.contains(cursor):
            box(painter, more, "#404849")
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#bec8cc"))
        for dx in (-6, 0, 6):
            painter.drawEllipse(more.center().x() + dx - 2, center - 2, 4, 4)
        painter.restore()


class ModList(QListWidget):
    primary = Signal()
    toggle_selection = Signal()
    remove = Signal()
    menu = Signal(object)
    details = Signal()

    def __init__(self, accent):
        super().__init__()
        self.setObjectName("modList")
        self.accent = accent
        self.highlight = accent if accent.lightness() >= 145 else accent.lighter(170)
        self.compact = False
        self.local = True
        self.selectable = True
        self.pressed_action = None
        self.setItemDelegate(ModDelegate(self))
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.context_menu)
        self.itemDoubleClicked.connect(lambda: self.details.emit())

    def viewportEvent(self, event):
        if event.type() == QEvent.ToolTip:
            control = self.control(event.pos())
            if control:
                item, which = control
                if which == "select":
                    label = tr("Вибрати мод", "Select mod")
                elif which == "menu":
                    label = tr("Дії з модом", "Mod actions")
                else:
                    label = item.data(Qt.UserRole).action()
                QToolTip.showText(event.globalPos(), label, self.viewport())
                return True
        return super().viewportEvent(event)

    def context_menu(self, pos):
        item = self.itemAt(pos)
        if item:
            self.setCurrentItem(item)
            self.menu.emit(self.viewport().mapToGlobal(pos))

    def control(self, pos):
        item = self.itemAt(pos)
        if item:
            if self.selectable and checkbox(self.visualItemRect(item)).adjusted(
                -6, -6, 6, 6
            ).contains(pos):
                return item, "select"
            action, more = targets(self.visualItemRect(item), item.data(Qt.UserRole))
            if action.contains(pos):
                return item, "primary"
            if more.contains(pos):
                return item, "menu"
        return None

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        self.viewport().setCursor(
            Qt.PointingHandCursor
            if self.control(event.position().toPoint())
            else Qt.ArrowCursor
        )
        self.viewport().update(
            self.visualRect(self.indexAt(event.position().toPoint()))
        )

    def mousePressEvent(self, event):
        self.pressed_action = (
            self.control(event.position().toPoint())
            if event.button() == Qt.LeftButton
            else None
        )
        if (
            self.pressed_action
            and self.pressed_action[1] == "select"
            and not event.modifiers() & Qt.ShiftModifier
        ):
            item = self.pressed_action[0]
            self.setCurrentItem(item, QItemSelectionModel.Toggle)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        target, self.pressed_action = self.pressed_action, None
        super().mouseReleaseEvent(event)
        if target and target == self.control(event.position().toPoint()):
            if target[1] == "primary":
                self.primary.emit()
            elif target[1] == "menu":
                self.menu.emit(event.globalPosition().toPoint())

    def keyPressEvent(self, event):
        if self.selectable and event.key() == Qt.Key_Escape:
            self.clearSelection()
            return
        if self.local and event.key() == Qt.Key_Delete and self.selectedItems():
            if not event.isAutoRepeat():
                self.remove.emit()
            return
        if self.selectable and event.key() == Qt.Key_Space and self.selectedItems():
            if not event.isAutoRepeat():
                self.toggle_selection.emit()
            return
        if self.currentItem():
            if event.key() == Qt.Key_Space:
                if not event.isAutoRepeat():
                    self.primary.emit()
                return
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self.details.emit()
                return
            if event.key() == Qt.Key_Menu or (
                event.key() == Qt.Key_F10 and event.modifiers() & Qt.ShiftModifier
            ):
                self.menu.emit(
                    self.viewport().mapToGlobal(
                        self.visualItemRect(self.currentItem()).center()
                    )
                )
                return
        super().keyPressEvent(event)
