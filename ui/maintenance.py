import zipfile
from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QInputDialog,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from core import storage
from utils.i18n import tr
from utils.settings import DATA_DIR


def choose(parent, title, items):
    if not items:
        raise ValueError(tr("Немає записів", "No entries"))
    text, ok = QInputDialog.getItem(parent, title, title, list(items), 0, False)
    return text if ok else None


def restore(b):
    data = b.data
    folder = Path(DATA_DIR, "backups", data["name"])
    try:
        archives = sorted((p.name for p in folder.glob("*.zip")), reverse=True)
        selected = choose(b, tr("Архів за датою", "Backup by date"), archives)
        if not selected:
            return
        path = folder / selected
        with zipfile.ZipFile(path) as z:
            version = z.comment.decode("utf8", "replace")[:40] or "?"
            names = [
                n.split("/")[1]
                for n in z.namelist()
                if n.startswith("saves/")
                and n.endswith("/level.dat")
                and n.count("/") == 2
            ]
        name = choose(b, tr("Світ", "World"), names)
        if name and b.confirm(
            f"Minecraft {version} → {data['version']}\n"
            + tr(
                "Інша версія може пошкодити світ. Відновити в окрему папку?",
                "A different version may damage this world. Restore into a separate folder?",
            )
        ):
            b.run(
                lambda _: storage.restore(data, path, name),
                lambda n: b.changed(tr("Відновлено • ", "Restored • ") + n),
            )
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        b.status.setText(str(exc))


def cleanup(b):
    root = Path(b.data["path"])

    def review(total):
        if b.confirm(
            f"{total / 1048576:.1f} MiB\n"
            + tr(
                "Очистити історію модів і збірки? Буде втрачено можливість відкату. Архіви світів залишаться.",
                "Clear mod and pack history? Rollbacks will be lost. World backups will stay.",
            )
        ):
            b.run(
                lambda _: storage.prune(b.data),
                lambda _: b.changed(tr("Історію очищено", "History cleared")),
            )

    b.run(
        lambda _: sum(
            storage.size(root / n) for n in (".pack-history", ".mod-history")
        ),
        review,
    )


def configs(b, plan):
    if not plan.configs:
        return True
    d = QDialog(b)
    d.setWindowTitle(tr("Зміни конфігурацій", "Configuration changes"))
    d.resize(760, 550)
    layout = QVBoxLayout(d)
    files = QComboBox()
    files.addItems(sorted(plan.configs))
    layout.addWidget(files)
    view = QPlainTextEdit()
    view.setReadOnly(True)
    layout.addWidget(view)
    choice = QComboBox()
    choice.addItems(
        [
            tr("Залишити мою версію", "Keep mine"),
            tr("Взяти нову версію", "Use incoming"),
        ]
    )
    layout.addWidget(choice)
    choices = {}

    def show():
        n = files.currentText()
        view.setPlainText(plan.configs[n])
        choice.setCurrentIndex(choices.get(n, 0))

    files.currentIndexChanged.connect(show)
    choice.activated.connect(lambda i: choices.update({files.currentText(): i}))
    show()
    button = QPushButton(tr("До перегляду змін", "Review changes"))
    button.clicked.connect(d.accept)
    layout.addWidget(button)
    if not d.exec():
        return False
    for n, use in choices.items():
        if use:
            plan.before[n] = plan.snapshot[n]
            plan.after[n] = plan.managed[n]
    return True
