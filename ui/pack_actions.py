from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from core import pack_updates
from ui import maintenance
from ui.mod_list import icon
from ui.pack_dialog import PackDialog
from ui.workers import backup_worlds
from utils.i18n import tr


def describe_changes(plan):
    a, b = plan.profile, plan.target
    old, new = (v["modrinth"]["version_number"] for v in (a, b))
    lines = [f"Modrinth   {old}  →  {new}"]
    for label, key in (("Minecraft", "version"), (a["loader_type"], "loader_version")):
        if a.get(key) != b.get(key):
            lines.append(f"{label}   {a.get(key) or '—'}  →  {b.get(key) or '—'}")
    if plan.warnings:
        lines.extend([tr("Перевірте власні моди", "Check local mods"), *plan.warnings])
    before, after = plan.before.keys(), plan.after.keys()
    for label, paths in (
        (
            tr(
                "Пропущено через збіг із власними модами",
                "Skipped to avoid local duplicates",
            ),
            plan.conflicts,
        ),
        (tr("Збережено локальні моди", "Keeping local mods"), plan.preserved),
        (tr("Заміна", "Replace"), before & after),
        (tr("Додавання", "Add"), after - before),
        (tr("Вилучення", "Remove"), before - after),
    ):
        if paths:
            lines.extend(("", f"{label}  ·  {len(paths)}", *sorted(paths)))
    return lines


class PackActions(QWidget):
    def __init__(self, browser, check):
        super().__init__(browser)
        self.browser, self.check = browser, check
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel()
        self.label.setTextFormat(Qt.PlainText)
        self.label.setObjectName("muted")
        self.label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.label, 1)
        self.undo = QPushButton(icon("undo"), tr("Відкотити збірку", "Roll back pack"))
        self.update_pack = QPushButton(
            icon("refresh"), tr("Оновити збірку", "Update pack")
        )
        self.link = QPushButton(
            icon("layers"), tr("Прив’язати до Modrinth", "Link to Modrinth")
        )
        for button, callback in (
            (self.undo, self.rollback),
            (self.update_pack, self.search),
            (self.link, self.connect_pack),
        ):
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(callback)
            layout.addWidget(button)

    def source(self):
        source = (self.browser.data or {}).get("modrinth")
        return (
            source
            if isinstance(source, dict)
            and isinstance(source.get("version_number"), str)
            else {}
        )

    def refresh(self):
        data = self.browser.data
        source = self.source()
        self.setVisible(
            bool(
                data
                and (
                    self.browser.view == "updates"
                    or (source and self.browser.view == "local")
                )
            )
        )
        self.undo.setVisible(pack_updates.can_rollback(data))
        self.update_pack.setVisible(bool(source))
        self.link.setVisible(not source)
        text = tr("Оновлення збірки", "Pack updates")
        if source:
            text = "Modrinth   ·   " + (source.get("version_number") or ".mrpack")
        self.label.setText(text)
        self.label.setToolTip(text)

    def add_menu(self, menu):
        source = self.source()
        if source:
            menu.addAction(
                self.update_pack.icon(), self.update_pack.text(), self.search
            )
        if pack_updates.can_rollback(self.browser.data):
            menu.addAction(self.undo.icon(), self.undo.text(), self.rollback)
        if not source.get("project_id"):
            menu.addAction(self.link.icon(), self.link.text(), self.connect_pack)
        menu.addSeparator()

    def run(self, job, done):
        b = self.browser
        b.stop_btn.setEnabled(True)
        b.stop_btn.show()
        b.run(job, done)

    def connect_pack(self):
        value, ok = QInputDialog.getText(
            self,
            self.link.text(),
            tr(
                "Посилання на збірку або її ID на Modrinth",
                "Modrinth pack URL or project ID",
            ),
        )
        if ok and value.strip():
            data = self.browser.data
            self.browser.run(
                lambda _: pack_updates.link_candidates(data, value),
                lambda versions: self.choose(versions, "link"),
            )

    def search(self):
        data = self.browser.data
        self.browser.run(
            lambda _: pack_updates.newer_versions(data),
            lambda versions: self.choose(versions, "update"),
        )

    def choose(self, versions, purpose):
        b = self.browser
        data = b.data
        if not versions:
            b.status.setText(
                tr(
                    "Немає релізів для цієї версії гри та завантажувача.",
                    "No releases for this game and loader.",
                )
                if purpose == "link"
                else tr(
                    "Новіших релізів для цього завантажувача немає.",
                    "No newer releases for this loader.",
                )
            )
            return
        title = data["name"]
        if purpose == "update":
            title += "   ·   " + data["modrinth"]["version_number"]
        dialog = PackDialog(b, b.window.instances, title, versions, purpose=purpose)
        if dialog.exec() != QDialog.Accepted:
            return
        release = dialog.build.currentData()
        if purpose == "link":
            self.run(
                lambda notify: pack_updates.link(
                    data, release, notify, self.check, preview=True
                ),
                self.link_review,
            )
        else:
            self.run(
                lambda notify: pack_updates.prepare(data, release, notify, self.check),
                lambda plan: self.preview(plan, trial=dialog.trial.isChecked()),
            )

    def link_review(self, result):
        summary, lines, commit = result
        if self.browser.confirm_batch(
            tr("Збіги файлів", "Matching files"),
            summary,
            lines,
            tr("Прив’язати", "Link"),
        ):
            self.run(lambda _: commit(), self.browser.changed)

    def rollback(self):
        data = self.browser.data
        self.run(
            lambda _: pack_updates.prepare_rollback(data, self.check), self.preview
        )

    def preview(self, plan, trial=False):
        b = self.browser
        if not maintenance.configs(b, plan):
            plan.close()
            return
        if trial:
            from core.pack_updates import trial_launch
            from ui.profiles import options

            config = b.window.config
            params = {**config.config, **options(plan.data, config)}
            self.run(
                lambda notify: trial_launch(plan, notify, self.check, params),
                self.preview_confirm,
            )
            return
        self.preview_confirm(plan)

    def preview_confirm(self, plan):
        b = self.browser
        migrating = plan.profile["version"] != plan.target["version"]
        note = tr(
            "Світи, наявні налаштування й власні моди залишаться у збірці.",
            "Your worlds, existing settings and local mods will stay in this instance.",
        )
        if migrating:
            note += " " + tr(
                "Версія Minecraft зміниться. Лаунчер створить копію світів. Перевірте сумісність власних модів. Відкат не повертає світ до старої версії.",
                "Minecraft will change. Worlds will be backed up. Check local mod compatibility. Rolling back does not downgrade worlds.",
            )
        if plan.conflicts:
            note += " " + tr(
                f"Пропущено модів через збіги з вашими файлами — {len(plan.conflicts)}.",
                f"Skipped {len(plan.conflicts)} mods that conflict with your files.",
            )
        if not b.confirm_batch(
            tr("Відкат збірки", "Roll back pack")
            if plan.rollback
            else tr("Оновлення збірки", "Pack update"),
            note,
            describe_changes(plan),
            self.undo.text() if plan.rollback else self.update_pack.text(),
        ):
            plan.close()
            return

        def job(notify):
            def progress(percent):
                self.check()
                notify(
                    tr("Резервна копія світів", "Backing up worlds") + f"   {percent}%"
                )

            try:
                self.check()
                if migrating and any(
                    p.is_file() for p in Path(plan.data["path"], "saves").rglob("*")
                ):
                    backup_worlds(plan.data, progress)
                return pack_updates.apply(plan, notify, self.check)
            finally:
                plan.close()

        self.run(job, b.changed)
