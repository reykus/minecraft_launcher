from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QSpinBox,
)

from utils.i18n import tr


def options(data, config):
    profiles = config.get("profiles", {})
    return profiles.get(data["path"], {}) if data and isinstance(profiles, dict) else {}


def configure(browser):
    data = browser.data
    config = browser.window.config
    profile = options(data, config)
    d = QDialog(browser)
    d.setWindowTitle(data["name"])
    layout = QFormLayout(d)
    java = QLineEdit(profile.get("java_path", ""))
    java.setPlaceholderText(tr("Загальна Java", "Global Java"))
    row = QHBoxLayout()
    row.addWidget(java)
    choose = QPushButton("…")

    def browse():
        path = QFileDialog.getOpenFileName(d, "Java")[0]
        if path:
            java.setText(path)

    choose.clicked.connect(browse)
    row.addWidget(choose)
    layout.addRow("Java", row)
    ram = QSpinBox()
    ram.setRange(0, 16384)
    ram.setSingleStep(1024)
    ram.setValue(profile.get("ram_mb", 0))
    ram.setSpecialValueText(tr("Загальний ліміт", "Global limit"))
    layout.addRow("RAM (MiB)", ram)
    override = QCheckBox(tr("Окремі групи синхронізації", "Override shared groups"))
    override.setChecked("shared" in profile)
    layout.addRow(override)
    groups = {}
    for key, title in (
        ("keys", tr("Клавіші", "Keys")),
        ("mouse", tr("Миша", "Mouse")),
        ("sound", tr("Гучність", "Sound")),
    ):
        box = QCheckBox(title)
        box.setChecked(key in profile.get("shared", config.get("shared", [])))
        layout.addRow(box)
        groups[key] = box
    save = QPushButton(tr("Зберегти", "Save"))
    save.clicked.connect(d.accept)
    layout.addRow(save)
    if not d.exec():
        return
    custom = {}
    if java.text().strip():
        path = Path(java.text().strip())
        if not path.is_file() or path.name.lower() not in ("java", "java.exe"):
            browser.status.setText(tr("Виберіть java.exe", "Select java.exe"))
            return
        custom["java_path"] = str(path.resolve())
    if ram.value():
        custom["ram_mb"] = max(1024, ram.value())
    if override.isChecked():
        custom["shared"] = [k for k, v in groups.items() if v.isChecked()]
    config.update(profiles={**config.get("profiles", {}), data["path"]: custom})
    browser.status.setText(tr("Параметри збірки збережено", "Instance settings saved"))
