import json
import os
import shutil
from pathlib import Path

from utils.i18n import tr
from utils.settings import DATA_DIR, save_json

INSTANCES_DIR = os.path.join(DATA_DIR, "instances")


class InstanceManager:
    def __init__(self, directory=None):
        self.directory = directory or INSTANCES_DIR
        os.makedirs(self.directory, exist_ok=True)
        from core.storage import recover

        self.recovery_errors = []
        for marker in Path(self.directory).glob("*/.pending-swap.json"):
            try:
                recover(marker.parent)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                self.recovery_errors.append(f"{marker.parent.name} • {exc}")

    def get_all_instances(self):
        instances = []
        for dir_name in os.listdir(self.directory):
            instance_path = os.path.join(self.directory, dir_name)
            json_path = os.path.join(instance_path, "instance.json")
            if (
                Path(instance_path) / ".pending-swap.json"
            ).exists() or not os.path.isfile(json_path):
                continue
            try:
                data = json.loads(Path(json_path).read_text("utf-8-sig"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("loader_type") not in (
                "Vanilla",
                "Fabric",
                "Forge",
                "NeoForge",
                "Quilt",
            ):
                continue
            if not all(
                isinstance(v, str)
                and v
                and v not in (".", "..")
                and os.path.basename(v) == v
                for v in (data.get("version"), data.get("launch_version_id", "default"))
            ):
                continue
            data.update(name=dir_name, path=instance_path)
            instances.append(data)
        return instances

    @staticmethod
    def clean_name(name):
        # Очищуємо назву від небезпечних символів для папки
        safe_name = "".join(
            c for c in name if c.isalnum() or c in (" ", "_", "-")
        ).rstrip()
        if not safe_name:
            raise ValueError(
                tr("Назва інстансу не може бути порожньою", "Enter an instance name")
            )

        return safe_name

    def create_instance(self, name, version, loader_type="Vanilla", loader_version=""):
        safe_name = self.clean_name(name)
        instance_path = os.path.join(self.directory, safe_name)
        if os.path.exists(instance_path):
            raise FileExistsError(
                tr(
                    f"Інстанс з назвою '{safe_name}' вже існує",
                    f"An instance named '{safe_name}' already exists",
                )
            )

        os.makedirs(instance_path)

        # Створюємо стандартні підпапки для модів та збережень
        os.makedirs(os.path.join(instance_path, "mods"), exist_ok=True)
        os.makedirs(os.path.join(instance_path, "saves"), exist_ok=True)

        instance_data = {
            "name": safe_name,
            "version": version,
            "loader_type": loader_type,  # Vanilla, Forge, Fabric
            "loader_version": loader_version,
            "path": instance_path,
        }

        json_path = os.path.join(instance_path, "instance.json")
        save_json(json_path, instance_data)
        return instance_data

    def delete_instance(self, name):
        if not name or name in (".", "..") or os.path.basename(name) != name:
            raise ValueError(tr("Некоректна назва", "Invalid name"))
        shutil.rmtree(os.path.join(self.directory, name))
