import os
from datetime import datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from PySide6.QtCore import QThread, Signal

from core import storage
from core.insights import share
from core.minecraft_runner import MinecraftRunner
from utils.i18n import tr
from utils.settings import DATA_DIR


def stages():
    return {
        "Download Libraries": tr("Бібліотеки гри", "Game libraries"),
        "Download Assets": tr("Ресурси гри", "Game assets"),
        "Install java runtime": tr("Встановлення Java", "Installing Java"),
        "Installation complete": tr("Завершення етапу", "Finishing installation"),
        "Running fabric installer": tr("Встановлення Fabric", "Installing Fabric"),
    }


def backup_worlds(data, report):
    source = Path(data["path"], "saves")
    files = [
        p
        for p in source.rglob("*")
        if p.is_file()
        and not p.is_symlink()
        and p.resolve().is_relative_to(source.resolve())
    ]
    if not files:
        raise ValueError(
            tr(
                "У цій збірці ще немає збережених світів.",
                "There are no saved worlds in this instance.",
            )
        )
    folder = Path(DATA_DIR) / "backups" / data["name"]
    folder.mkdir(exist_ok=True, parents=True)
    storage.require(folder, sum(p.stat().st_size for p in files) + len(files) * 512)
    target = folder / datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f.zip")
    partial = target.with_suffix(".part")
    try:
        with ZipFile(partial, "x", ZIP_DEFLATED) as archive:
            archive.comment = data["version"].encode()
            for index, path in enumerate(files, 1):
                archive.write(path, path.relative_to(source.parent))
                report(index * 100 // len(files))
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target


class InstallWorker(QThread):
    progress_signal = Signal(int)
    status_signal = Signal(str)

    def __init__(self, data, nickname, ram, action, shared=(), **java_options):
        self.shared = shared
        self.java_options = java_options
        super().__init__()
        self.data = data.copy()
        self.nickname = nickname
        self.ram = ram
        self.action = action
        self.error = None
        self.process = None
        self.backup = None
        self.total = 0
        self.last = None
        self.stage = ""

    def report(self, percent):
        if self.last != percent:
            self.last = percent
            self.progress_signal.emit(percent)

    def status(self, text):
        # Individual files arrive concurrently and would flood the GUI queue.
        if text.startswith("Download ") and text not in stages():
            if text == f"Download {self.data['version']}.jar":
                text = tr("Завантаження клієнта Minecraft", "Downloading Minecraft")
            else:
                return
        self.stage = text
        self.status_signal.emit(stages().get(text, text))
        if not text.startswith("Running processor"):
            self.total = 0
            self.report(-1)

    def maximum(self, value):
        # minecraft-launcher-lib 8 uses last index for these batches, but counts from one.
        self.total = value + int(
            self.stage
            in ("Download Libraries", "Download Assets", "Install java runtime")
            or self.stage.startswith(
                (tr("Завантаження Java", "Downloading Java"), "Downloading Java")
            )
        )
        self.report(0 if self.total > 0 else -1)

    def progress(self, value):
        if self.total > 0:
            self.report(max(0, min(100, value * 100 // self.total)))

    def run(self):
        try:
            if self.action == "backup":
                self.status(tr("Архівування світів", "Backing up worlds"))
                self.backup = backup_worlds(self.data, self.report)
                return
            callbacks = {
                "setStatus": self.status,
                "setMax": self.maximum,
                "setProgress": self.progress,
            }
            java = MinecraftRunner.prepare(
                self.data,
                callbacks,
                repair=self.action == "repair",
                **self.java_options,
            )
            if self.action == "play":
                self.status(tr("Запуск Minecraft", "Starting Minecraft"))
                share(self.data, self.shared)
                self.process = MinecraftRunner.launch_instance(
                    self.data, self.nickname, self.ram, java
                )
            self.report(100)
        except Exception as exc:  # noqa: BLE001 - report library failures across the Qt thread boundary
            self.error = tr(
                f"{self.stage or 'Підготовка'}\n{type(exc).__name__} • {exc}",
                f"{self.stage or 'Preparing'}\n{type(exc).__name__} • {exc}",
            )


def _log_excerpt(stream):
    # Keep early mixin failures even after a long session or a verbose stack trace.
    size = stream.seek(0, os.SEEK_END)
    tail = max(0, size - 16000)
    stream.seek(0)
    hints = []
    if tail:
        start = stream.read(min(size, 1024 * 1024))
        for line in start.splitlines():
            if b"[CHAT]" in line:
                continue
            if any(
                key in line
                for key in (
                    b"Mixin apply for mod ",
                    b"Could not force-load ",
                    b"org.embeddedt.modernfix.util.ClassInfoManager.doClear(",
                )
            ):
                hints.append(line[:380])
                if len(hints) >= 24:
                    break
    stream.seek(tail)
    return b"\n".join([*dict.fromkeys(hints), stream.read(16000)])


def crash_details(folder):
    logs = Path(folder, "logs")
    excerpts = []
    try:
        started = (logs / "launcher.log").stat().st_mtime
    except OSError:
        started = 0
    reports = Path(folder, "crash-reports")
    files = [
        logs / name for name in ("launcher.log", "latest.log", "fml-client-latest.log")
    ]
    if reports.is_dir():
        files.extend(sorted(reports.glob("crash-*.txt"), reverse=True)[:1])
    for path in files:
        name = path.name
        try:
            if path.stat().st_mtime + 2 < started:
                continue
            with path.open("rb") as stream:
                content = (
                    _log_excerpt(stream) if path.parent == logs else stream.read(16000)
                )
                excerpts.append(name + "\n" + content.decode("utf8", "replace"))
        except OSError:
            continue
    return "\n".join(excerpts)
