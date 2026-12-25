import os
import re
import subprocess
from pathlib import Path

from minecraft_launcher_lib import runtime

from utils.i18n import tr
from utils.settings import DATA_DIR

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class JavaManager:
    @staticmethod
    def requirement(version):
        info = runtime.get_version_runtime_information(version, DATA_DIR)
        if not info:
            return "jre-legacy", 8
        return info["name"], info["javaMajorVersion"]

    @staticmethod
    def compatible(path, major):
        if not path:
            return False
        try:
            result = subprocess.run(
                [path, "-version"],
                check=False,
                capture_output=True,
                timeout=10,
                creationflags=NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        match = re.search(rb'version "(?:1\.)?(\d+)', result.stderr + result.stdout)
        return bool(result.returncode == 0 and match and int(match[1]) == major)

    @classmethod
    def resolve(cls, version, callbacks, java_dir=None, java_path=None, repair=False):
        root_dir = java_dir or DATA_DIR
        component, major = cls.requirement(version)
        callbacks["setStatus"](tr(f"Перевірка Java {major}", f"Checking Java {major}"))
        if java_path:
            if not cls.compatible(java_path, major):
                raise ValueError(
                    tr(
                        f"Вибрана Java несумісна. Потрібна Java {major}. Змініть шлях у налаштуваннях.",
                        f"Incompatible Java. Select Java {major} in Settings.",
                    )
                )
            return java_path
        path = runtime.get_executable_path(component, root_dir)
        if not repair and cls.compatible(path, major):
            return path
        # Reuse Temurin from earlier launcher installations.
        root = Path(root_dir, "java", f"java-{major}")
        for candidate in root.rglob("bin/java.exe" if os.name == "nt" else "bin/java"):
            if cls.compatible(str(candidate), major):
                return str(candidate)
        callbacks["setStatus"](
            tr(f"Завантаження Java {major}", f"Downloading Java {major}")
        )
        runtime.install_jvm_runtime(component, root_dir, callback=callbacks)
        path = runtime.get_executable_path(component, root_dir)
        if not cls.compatible(path, major):
            raise RuntimeError(
                tr(
                    f"Java {major} ({component}) не запускається. Перевірте доступність для вашої ОС.",
                    f"Java {major} ({component}) could not start. Check platform support.",
                )
            )
        return path
