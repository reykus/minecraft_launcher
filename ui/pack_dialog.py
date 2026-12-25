from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ui.mod_list import FilterBox
from utils.i18n import tr


class PackDialog(QDialog):
    """Choose a release for a new or existing instance."""

    def __init__(self, parent, manager, title, releases, *, purpose="install"):
        super().__init__(parent)
        self.manager = manager
        self.purpose = purpose
        self.setWindowTitle(
            {
                "install": tr("Встановити збірку", "Install modpack"),
                "update": tr("Оновити збірку", "Update pack"),
                "link": tr("Прив’язати до Modrinth", "Link to Modrinth"),
            }[purpose]
        )
        self.setMinimumWidth(505)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(11)
        heading = QLabel()
        heading.setTextFormat(Qt.PlainText)
        heading.setWordWrap(True)
        heading.setObjectName("brand")
        heading.setText(title)
        layout.addWidget(heading)
        layout.addWidget(QLabel(tr("Версія збірки", "Pack version")))
        self.build = FilterBox()
        self.build.setMinimumContentsLength(32)
        self.build.setSizeAdjustPolicy(FilterBox.AdjustToMinimumContentsLengthWithIcon)
        for release in releases:
            label = f"{release['version_number']}   ·   {release['version_type']}   ·   {release['date_published'][:10]}"
            if purpose == "update" and len(release["game_versions"]) == 1:
                label = f"MC {release['game_versions'][0]}   ·   {label}"
            self.build.addItem(label, release)
        layout.addWidget(self.build)
        self.meta = QLabel()
        self.meta.setTextFormat(Qt.PlainText)
        self.meta.setWordWrap(True)
        self.meta.setObjectName("muted")
        layout.addWidget(self.meta)
        if purpose == "install":
            layout.addWidget(QLabel(tr("Назва у бібліотеці", "Library name")))
            try:
                base = manager.clean_name(title)[:80]
            except ValueError:
                base = "Modrinth"
            name = base
            i = 2
            while Path(manager.directory, name).exists():
                name = f"{base} {i}"
                i += 1
            self.name = QLineEdit(name)
            layout.addWidget(self.name)
            self.name.textChanged.connect(self.validate)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setObjectName("muted")
        layout.addWidget(self.note)
        self.trial = QCheckBox(
            tr(
                "Перевірити запуск на копії перед заміною",
                "Test launch on a copy before applying",
            )
        )
        self.trial.setVisible(purpose == "update")
        layout.addWidget(self.trial)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton(tr("Скасувати", "Cancel"))
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.install = QPushButton(
            {
                "install": tr("Встановити збірку", "Install modpack"),
                "update": tr("Переглянути зміни", "Preview changes"),
                "link": tr("Прив’язати", "Link release"),
            }[purpose]
        )
        self.install.setObjectName("findMods")
        self.install.clicked.connect(self.accept)
        buttons.addWidget(self.install)
        layout.addLayout(buttons)
        self.build.currentIndexChanged.connect(self.validate)
        self.validate()

    def validate(self):
        version = self.build.currentData()
        game = ", ".join(version["game_versions"])
        loader = ", ".join(version["loaders"])
        self.meta.setText(f"Minecraft {game}   ·   {loader}")
        if self.purpose == "link":
            self.note.setText(
                tr(
                    "Виберіть реліз, який встановлювали. Лаунчер звірить файли з оригіналом і збереже прив’язку без заміни модів.",
                    "Choose the release you originally installed. The launcher will match files and save the link without replacing mods.",
                )
            )
            return
        if self.purpose == "update":
            self.note.setText(
                tr(
                    "Лаунчер завантажить оновлення в тимчасову папку. Ви зможете переглянути зміни й скасувати їх до встановлення.",
                    "The update will download to a temporary folder. Review the changes before deciding whether to install.",
                )
            )
            return
        try:
            name = self.manager.clean_name(self.name.text().strip())
            valid = not Path(self.manager.directory, name).exists()
        except ValueError:
            valid = False
        self.install.setEnabled(valid)
        self.note.setText(
            tr(
                "Збірку буде встановлено в окрему папку. Встановлюйте моди лише з довірених джерел.",
                "This pack will use a separate folder. Only install mods from trusted sources.",
            )
            if valid
            else tr(
                "Введіть іншу назву для нової збірки.", "Enter a unique instance name."
            )
        )
