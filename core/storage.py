"""Local backups, storage estimates and recovery of interrupted file swaps."""

import json
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

import psutil

from utils.i18n import tr
from utils.settings import save_json


def size(path):
    return sum(
        p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink()
    )


def require(path, amount):
    free = shutil.disk_usage(path).free
    if free < amount:
        raise OSError(
            tr("Недостатньо місця", "Not enough space")
            + f" • {path} • {free // 1048576} / {amount // 1048576 + 1} MiB"
        )


def restore(data, archive, name):
    from core.mods import safe_path

    root = Path(data["path"]).resolve()
    saves = root / "saves"
    if saves.resolve() != saves or "/" in name:
        raise ValueError(name)
    saves.mkdir(exist_ok=True)
    dest = safe_path(saves, name + " - restored")
    i = 1
    while dest.exists():
        i += 1
        dest = safe_path(saves, name + f" - restored {i}")
    with zipfile.ZipFile(archive) as z, tempfile.TemporaryDirectory(dir=root) as tmp:
        prefix = "saves/" + name + "/"
        files = [
            x for x in z.infolist() if x.filename.startswith(prefix) and not x.is_dir()
        ]
        if prefix + "level.dat" not in z.namelist():
            raise ValueError(name)
        total = sum(x.file_size for x in z.infolist())
        require(root, total)
        if z.testzip():
            raise ValueError("ZIP CRC")
        for item in files:
            target = safe_path(Path(tmp), item.filename[len(prefix) :])
            if target.name == "session.lock":
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(item) as src, target.open("xb") as out:
                shutil.copyfileobj(src, out)
        Path(tmp).rename(dest)
    return dest.name


def journal(base, backup, before, after, receipt, sources=None):
    root = base if receipt else base.parent
    if not backup.is_relative_to(root):
        return None
    file = root / ".pending-swap.json"
    if file.exists():
        raise ValueError(str(file))
    save_json(
        file,
        {
            "backup": backup.relative_to(root).as_posix(),
            "receipt": receipt,
            "owner": [os.getpid(), psutil.Process().create_time()],
            "sources": sources or {},
            "before": {k: v for k, v in before.items() if after.get(k) != v},
            "after": {k: v for k, v in after.items() if before.get(k) != v},
        },
    )
    return file


def recover(root):
    from core.mods import PACK_DIRS, digest, safe_path

    root = root.resolve()
    file = root / ".pending-swap.json"
    if not file.exists():
        return
    record = json.loads(file.read_text("utf8"))
    if record.get("owner"):
        pid, started = record["owner"]
        try:
            if psutil.Process(pid).create_time() == started:
                raise ValueError(tr("Оновлення ще виконується", "Update in progress"))
        except psutil.NoSuchProcess:
            pass
    receipt = record["receipt"]
    base = root if receipt else root / "mods"
    backup = safe_path(root, record["backup"])
    if (
        backup.resolve() != backup
        or base.resolve() != base
        or backup.relative_to(root).parts[0]
        != (".pack-history" if receipt else ".mod-history")
    ):
        raise ValueError(str(file))
    if receipt:
        committed = (
            json.loads((root / "instance.json").read_text("utf8"))["modrinth"][
                "receipt"
            ]
            == receipt
        )
    else:
        committed = (
            backup.parent / ("after.json" if backup.name == "mods" else "undone.json")
        ).exists()
    if not committed:
        for name in record["before"].keys() | record["after"].keys():
            if (
                receipt
                and name.split("/")[0] not in PACK_DIRS
                or not receipt
                and ("/" in name or not name.endswith((".jar", ".jar.disabled")))
            ):
                raise ValueError(name)
            live = safe_path(base, name)
            old = safe_path(backup, name)
            if live.resolve() != live or old.resolve() != old:
                raise ValueError(name)
            expected = record["before"].get(name)
            if live.is_file() and digest(live) == expected:
                continue
            if expected and (not old.is_file() or digest(old) != expected):
                raise ValueError(name)
            if live.exists():
                if digest(live) != record["after"].get(name):
                    raise ValueError(name)
                quarantine = backup / ".interrupted" / name
                if backup.name.startswith("reverted-"):
                    src = record.get("sources", {}).get(name, name)
                    quarantine = safe_path(
                        backup.parent / ("before" if receipt else "mods"), src
                    )
                if quarantine.resolve() != quarantine or quarantine.exists():
                    raise ValueError(name)
                quarantine.parent.mkdir(exist_ok=True, parents=True)
                live.rename(quarantine)
            if expected:
                old.rename(live)
    file.unlink()


def prune(data):
    root = Path(data["path"]).resolve()
    current = data.get("modrinth", {}).get("receipt")
    if (root / ".pending-swap.json").exists():
        raise ValueError(str(root))
    for kind in (".pack-history", ".mod-history"):
        folder = root / kind
        if folder.resolve() != folder:
            raise ValueError(str(folder))
        if not folder.exists():
            continue
        for entry in folder.iterdir():
            if entry.resolve() != entry or entry.is_symlink():
                raise ValueError(str(entry))
            if entry.name.startswith("modernfix-"):
                continue
            if entry.name == current:
                (entry / "previous.json").unlink(missing_ok=True)
                for child in entry.iterdir():
                    if child.is_dir() and child.name != "defaults":
                        shutil.rmtree(child)
            elif entry.is_dir():
                shutil.rmtree(entry)


def migrate(source, destination, java=False):
    from core.mods import digest

    source = Path(source).resolve()
    destination = Path(destination).resolve()
    if destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError(str(destination))
    items = [
        p
        for p in source.iterdir()
        if p.is_dir()
        and (p.name in ("runtime", "java") if java else (p / "instance.json").is_file())
    ]
    if not items:
        raise ValueError(tr("Немає даних для перенесення", "Nothing to transfer"))
    destination.mkdir(parents=True, exist_ok=True)
    require(destination, sum(size(p) for p in items))

    def hashes(folder):
        result = {}
        for path in folder.rglob("*"):
            if path.is_symlink() or path.is_junction():
                raise ValueError(str(path))
            if path.is_file():
                result[path.relative_to(folder)] = digest(path)
        return result

    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        for item in items:
            if item.resolve() != item or (destination / item.name).exists():
                raise FileExistsError(item.name)
            before = hashes(item)
            target = Path(tmp) / item.name
            shutil.copytree(item, target)
            if hashes(target) != before or hashes(item) != before:
                raise ValueError("SHA-512")
        for item in items:
            (Path(tmp) / item.name).rename(destination / item.name)
    return len(items)
