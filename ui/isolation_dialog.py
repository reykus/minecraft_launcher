from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core.world_check import WorldCheck, worlds
from utils.i18n import tr


class IsolationDialog(QDialog):
    def __init__(self, data, parent=None, *, suggested="startup"):
        super().__init__(parent)
        self.setWindowTitle(tr("Знайти проблемні моди", "Find faulty mods"))
        self.setMinimumWidth(495)
        self.resize(550, 478)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)
        title = QLabel(tr("Коли гра вилітає?", "When does the game crash?"))
        title.setObjectName("brand")
        layout.addWidget(title)
        self.mode = QComboBox()
        self.mode.addItem(tr("Під час запуску", "On startup"), "startup")
        self.mode.addItem(tr("При вході у світ", "When joining a world"), "entry")
        self.mode.addItem(tr("Під час гри", "While playing"), "play")
        layout.addWidget(self.mode)

        self.settings = QWidget()
        form = QVBoxLayout(self.settings)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(10)
        form.addWidget(QLabel(tr("Світ для перевірки", "World to test")))
        self.world = QComboBox()
        self.world.addItems(worlds(data["path"]))
        form.addWidget(self.world)
        self.duration = QComboBox()
        self.duration.addItem(tr("До мого підтвердження", "Until I confirm"), 0)
        for seconds in (30, 60, 120, 300, 600, 900):
            duration = (
                tr("30 с", "30 s")
                if seconds == 30
                else tr(f"{seconds // 60} хв", f"{seconds // 60} min")
            )
            self.duration.addItem(
                tr("Після входу", "After joining") + " • " + duration, seconds
            )
        form.addWidget(self.duration)
        layout.addWidget(self.settings)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setMinimumHeight(4 * self.hint.fontMetrics().lineSpacing() + 8)
        self.hint.setObjectName("accent")
        layout.addWidget(self.hint)
        self.retries = QSpinBox()
        self.retries.setRange(1, 10)
        self.retries.setPrefix(tr("Спроб на набір • ", "Trials per set • "))
        layout.addWidget(self.retries)
        self.resume = QCheckBox(
            tr(
                "Продовжити сумісну попередню перевірку",
                "Resume matching previous check",
            )
        )
        layout.addWidget(self.resume)
        layout.addStretch()
        note = QLabel(
            tr(
                "Лаунчер перезапускатиме гру з різними наборами модів без ліміту спроб. Зупинити перевірку можна будь-коли.",
                "Minecraft will close and restart with different mod sets. There is no launch limit. You can stop the check at any time.",
            )
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton(tr("Скасувати", "Cancel"))
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self.start = QPushButton(tr("Почати перевірку", "Start check"))
        self.start.setObjectName("playButton")
        self.start.clicked.connect(self.accept)
        self.start.setDefault(True)
        row.addWidget(self.start)
        layout.addLayout(row)
        self.mode.currentIndexChanged.connect(self.explain)
        self.duration.currentIndexChanged.connect(self.explain)
        if self.world.count():
            self.mode.setCurrentIndex(self.mode.findData(suggested))
        self.explain()

    def explain(self):
        mode = self.mode.currentData()
        use_world = mode != "startup"
        available = self.world.count() > 0
        self.settings.setVisible(use_world and available)
        self.duration.setVisible(mode == "play")
        self.start.setEnabled(not use_world or available)
        if not use_world:
            hint = tr(
                "Перевіримо запуск до меню на копії збірки без світів. Вікна гри закриються автоматично.",
                "We’ll test startup in a temporary instance without worlds. Test windows close automatically.",
            )
        elif not available:
            hint = tr(
                "У цій збірці немає локальних світів із файлом level.dat. Виберіть збірку зі збереженим світом.",
                "No local worlds with a level.dat file here. Choose an instance with a saved world.",
            )
        else:
            hint = tr(
                "Кожна спроба починається з нової копії світу. ",
                "Each trial uses a fresh world copy. Changes will be discarded. ",
            )
            if mode == "entry":
                hint += tr(
                    "Після входу гра залишиться відкритою ще 15 секунд.",
                    "Each trial runs for 15 seconds after joining.",
                )
            elif self.duration.currentData():
                hint += tr(
                    "Повторюйте потрібну дію в кожній спробі до завершення таймера.",
                    "Repeat the action in each trial before the timer ends.",
                )
            else:
                hint += tr(
                    "Повторіть дію. Якщо гра працює, не виходьте зі світу й натисніть «Без збою» в лаунчері.",
                    "Repeat the action. If the game keeps running, return to the launcher and click “No crash” without leaving the world.",
                )
        self.hint.setText(hint)

    def selection(self, nickname):
        mode = self.mode.currentData()
        if mode == "startup":
            return None
        seconds = self.duration.currentData() if mode == "play" else 15
        return WorldCheck(self.world.currentText(), seconds, nickname)
