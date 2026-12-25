import json
import os
import subprocess
import uuid
from collections import defaultdict
from pathlib import Path
from threading import Lock

import requests
from minecraft_launcher_lib import command, install
from minecraft_launcher_lib.exceptions import InvalidChecksum

from core.java_manager import NO_WINDOW, JavaManager
from core.loaders import manager_for, retry_connection
from core.mod_info import describe
from utils.i18n import tr
from utils.settings import DATA_DIR, save_json

INSTALL_LOCK = Lock()
VERSIONS = Path(DATA_DIR, "versions")


def adapt_controlify(data):
    """Controlify 2.1 reads the lower-case v3 enum as null on world entry."""
    root = Path(data["path"]).resolve()
    path = root / "config/controlify.json"
    if data["loader_type"] != "Fabric" or not path.is_file() or path.resolve() != path:
        return
    raw = path.read_bytes()
    try:
        config = json.loads(raw)
    except ValueError:
        return
    if not isinstance(config, dict) or not isinstance(config.get("global"), dict):
        return
    mode = config["global"].get("reach_around")
    if mode not in ("off", "singleplayer_only", "singleplayer_and_lan", "everywhere"):
        return
    for jar in (root / "mods").glob("controlify*.jar"):
        mod = describe(jar, "Fabric")
        if "controlify" in mod.provides and mod.version.startswith("2.1."):
            backup = path.with_name(f"controlify-{uuid.uuid4().hex}.json.bak")
            with backup.open("xb") as stream:
                stream.write(raw)
            config["global"]["reach_around"] = mode.upper()
            save_json(path, config)
            return


def valid_metadata(path):
    try:
        return isinstance(json.loads(path.read_text("utf8")), dict)
    except (ValueError, OSError):
        return False


def library_downloader(download):
    """Keep simultaneous loader requests from truncating the same JAR."""
    locks = defaultdict(Lock)

    def fetch(url, path, *args, **kwargs):
        if not str(path).lower().endswith(".jar"):
            return download(url, path, *args, **kwargs)
        key = os.path.normcase(os.path.abspath(path))
        with locks[key]:
            try:
                return download(url, path, *args, **kwargs)
            except (InvalidChecksum, requests.RequestException):
                # Retry a partial transfer once with the original expected hash.
                if download(url, path, *args, **kwargs):
                    return True
                raise

    return fetch


class MinecraftRunner:
    @staticmethod
    def get_vanilla_versions():
        response = requests.get(
            "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json",
            timeout=(5, 12),
        )
        response.raise_for_status()
        return [v["id"] for v in response.json()["versions"] if v["type"] == "release"]

    @staticmethod
    def is_version_installed(version):
        folder = VERSIONS / version
        if (folder / ".incomplete").exists() or not (
            folder / f"{version}.jar"
        ).is_file():
            return False
        return valid_metadata(folder / f"{version}.json")

    @classmethod
    def ready(cls, data):
        version = data["version"]
        if not cls.is_version_installed(version):
            return False
        if data["loader_type"] == "Vanilla":
            return True
        target = data.get("launch_version_id")
        if not target:
            return False
        build = data.get("loader_version")
        if build and target != manager_for(data["loader_type"]).get_installed_version(
            version, build
        ):
            return False
        try:
            profile = json.loads(
                (VERSIONS / target / f"{target}.json").read_text("utf8")
            )
            loader = data["loader_type"].lower()
            return (
                profile.get("inheritsFrom") == version
                and loader in target.lower()
                and not (loader == "forge" and "neoforge" in target.lower())
            )
        except (ValueError, OSError, AttributeError):
            return False

    @classmethod
    def prepare(cls, data, callbacks, repair=False, java_dir=None, java_path=None):
        # Library 8 installs the bundled JVM under the game root even with
        # executablePath. Defer that step to resolve(), including nested loader installs.
        with INSTALL_LOCK:
            original = install.install_jvm_runtime
            downloader = install.download_file
            try:
                install.install_jvm_runtime = lambda *args, **kwargs: None
                install.download_file = library_downloader(downloader)
                return cls._prepare(data, callbacks, repair, java_dir, java_path)
            finally:
                install.install_jvm_runtime = original
                install.download_file = downloader

    @classmethod
    def _prepare(cls, data, callbacks, repair, java_dir, java_path):
        version = data["version"]
        loader = data["loader_type"]
        needed = repair or not cls.ready(data)
        if not cls.is_version_installed(version) or (repair and loader == "Vanilla"):
            callbacks["setStatus"](
                tr(f"Підготовка Minecraft {version}", f"Preparing Minecraft {version}")
            )
            folder = VERSIONS / version
            folder.mkdir(parents=True, exist_ok=True)
            marker = folder / ".incomplete"
            marker.touch()
            metadata = folder / f"{version}.json"
            if metadata.exists() and not valid_metadata(metadata):
                metadata.rename(folder / f"{version}.{uuid.uuid4().hex}.invalid")
            install.install_minecraft_version(version, DATA_DIR, callback=callbacks)
            if not (folder / f"{version}.jar").is_file():
                raise RuntimeError(
                    tr(
                        "Не вдалося завантажити файл гри. Перевірте з’єднання.",
                        "Could not download Minecraft. Check your connection.",
                    )
                )
            marker.unlink(missing_ok=True)
        java = JavaManager.resolve(version, callbacks, java_dir, java_path, repair)
        target = version
        if loader != "Vanilla":
            target = data.get("launch_version_id")
            if needed:
                callbacks["setStatus"](
                    tr(f"Встановлення {loader}", f"Installing {loader}")
                )
                manager = manager_for(loader)
                build = data.get("loader_version") or retry_connection(
                    manager.get_latest_loader_version, version
                )
                target = retry_connection(
                    manager.install,
                    version,
                    DATA_DIR,
                    loader_version=build,
                    callback=callbacks,
                    java=java,
                )
                data["loader_version"] = build
        if needed or data.get("launch_version_id") != target:
            data["launch_version_id"] = target
            save_json(
                Path(data["path"], "instance.json"),
                {k: v for k, v in data.items() if not k.startswith("_")},
            )
        return java

    @staticmethod
    def build_command(data, nickname, ram_mb, java):
        options = {
            "username": nickname,
            "uuid": str(uuid.uuid3(uuid.NAMESPACE_DNS, nickname)),
            "token": "0",
            "executablePath": java,
            "jvmArguments": [f"-Xmx{ram_mb}M"],
            "gameDirectory": data["path"],
        }
        if data.get("_diagnostic"):
            options["jvmArguments"].append("-Dfabric.noGui=true")
            if data.get("_world"):
                options["quickPlaySingleplayer"] = data["_world"]
        return command.get_minecraft_command(
            data["launch_version_id"], DATA_DIR, options
        )

    @classmethod
    def launch_instance(cls, data, nickname, ram_mb, java):
        args = cls.build_command(data, nickname, ram_mb, java)
        adapt_controlify(data)
        logs = Path(data["path"], "logs")
        logs.mkdir(exist_ok=True)
        with (logs / "launcher.log").open("wb") as output:
            return subprocess.Popen(
                args,
                cwd=data["path"],
                creationflags=NO_WINDOW,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
