import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile


def get_app_data_dir():
    """Повертає стандартну директорію для даних додатку залежно від ОС"""
    app_name = "ModernMCLauncher"

    if sys.platform == "win32":
        # Windows: C:\Users\Користувач\AppData\Roaming\ModernMCLauncher
        base = os.getenv("APPDATA")
    elif sys.platform == "darwin":
        # macOS: ~/Library/Application Support/ModernMCLauncher
        base = os.path.expanduser("~/Library/Application Support")
    else:
        # Linux: ~/.local/share/ModernMCLauncher
        base = os.getenv("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))

    path = os.path.join(base, app_name)
    os.makedirs(path, exist_ok=True)
    return path


# Тепер DATA_DIR вказує на стандартну папку ОС
DATA_DIR = get_app_data_dir()
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")


def save_json(path, data):
    path = Path(path)
    temp = NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False)  # noqa: SIM115
    try:
        with temp:
            json.dump(data, temp, indent=2, ensure_ascii=False)
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


class ConfigManager:
    def __init__(self):
        self.config = {"nickname": "Player", "ram_mb": 2048}
        try:
            values = json.loads(Path(CONFIG_PATH).read_text("utf8"))
            if isinstance(values, dict):
                self.config.update(values)
        except (ValueError, OSError):
            pass
        if type(self.config["ram_mb"]) is not int:
            self.config["ram_mb"] = 2048
        for key in (
            "language",
            "background",
            "instances_dir",
            "java_dir",
            "java_path",
            "last",
            "accent",
        ):
            if not isinstance(self.config.get(key), str):
                self.config.pop(key, None)
        for key in ("smart", "dynamic", "compact_mods"):
            if not isinstance(self.config.get(key), bool):
                self.config.pop(key, None)
        groups = self.config.get("shared")
        if not isinstance(groups, list) or not all(isinstance(k, str) for k in groups):
            self.config.pop("shared", None)

    def get(self, key, default=None):
        return self.config.get(key, default)

    def update(self, **values):
        updated = {**self.config, **values}
        save_json(CONFIG_PATH, updated)
        self.config = updated
