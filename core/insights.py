import json
import re
import time
import zipfile
from pathlib import Path

import psutil

from core import modernfix
from core.mod_info import BUILTINS, READ_ERRORS, manifest, relations
from core.mods import digest, jars
from utils.i18n import tr
from utils.settings import DATA_DIR, save_json


def memory(data):
    ram = psutil.virtual_memory()
    count = len(jars(data)) if data else 0
    target = 3072 + min(9216, 512 * ((count + 14) // 15))
    limit = min(ram.total // 2, int(ram.available * 0.75)) // 1048576
    return max(1024, min(target, limit) // 256 * 256)


def metadata(path, loader_type=None):
    with zipfile.ZipFile(path) as jar:
        provided, required = relations(jar, manifest(jar, loader_type), loader_type)
        return list(provided), {
            next(iter(group)) for group in required if len(group) == 1
        }


def diagnose(data, log=""):
    issues = []
    ids = {}
    primary = {}
    deps = {}
    for path in jars(data):
        try:
            names, required = metadata(path, data.get("loader_type"))
            deps[path.name] = required
            for name in names:
                if not isinstance(name, str):
                    continue
                if name in primary and name == names[0]:
                    issues.append(
                        tr("Дублікат", "Duplicate")
                        + f" {name} • {primary[name]}, {path.name}"
                    )
                if name == names[0]:
                    primary[name] = path.name
                    ids[name] = path.name
                else:
                    ids.setdefault(name, path.name)
        except READ_ERRORS:
            issues.append(tr("Перевірте JAR", "Check JAR") + " • " + path.name)
    known = set(ids) | BUILTINS
    for file, required in deps.items():
        missing = required - known
        if missing:
            issues.append(
                tr("Перевірте залежності", "Check dependencies")
                + f" • {file} → "
                + ", ".join(sorted(missing))
            )
    if log:
        current = Path(data["path"])
        history = sorted(
            (current / ".mod-history").glob("*/after.json"),
            key=lambda p: p.stat().st_mtime_ns,
        )
        if history:
            previous = history[-1].parent / "mods"
            manifest = previous.parent / "before.json"
            if manifest.exists():
                try:
                    before = json.loads(manifest.read_text("utf8"))
                    after = json.loads(history[-1].read_text("utf8"))
                    added = sorted(after.keys() - before.keys())
                except (OSError, ValueError, AttributeError):
                    added = []
                    issues.append(
                        tr(
                            "Не вдалося прочитати історію модів.",
                            "Could not read mod history.",
                        )
                    )
            else:
                added = [p.name for p in jars(data) if not (previous / p.name).exists()]
            if added:
                issues.insert(
                    0,
                    tr("З останньої зміни", "New since last change")
                    + " • "
                    + ", ".join(added),
                )
    if modernfix.audit_failed(log):
        issues.append(
            tr(
                "ModernFix не зміг примусово завантажити класи. Перевірте параметр mixin.perf.clear_mixin_classinfo у config/modernfix-mixins.properties.",
                "ModernFix could not force-load classes. Check mixin.perf.clear_mixin_classinfo in config/modernfix-mixins.properties.",
            )
        )
    for line in log.splitlines():
        if (
            "[CHAT]" in line
            or "com.mojang.authlib" in line
            or "Realms authentication" in line
        ):
            continue
        mixin = re.search(r"Mixin apply for mod ([\w.-]+) failed ([\w.:-]+)", line)
        if mixin:
            owner, mixin_name = mixin.groups()
            related = [ids.get(owner, owner)]
            related.extend(
                ids[other] for other in re.split(r"[-.:]", mixin_name) if other in ids
            )
            issues.append(
                " • ".join(
                    (
                        tr("Перевірте сумісність модів", "Check mod compatibility"),
                        *dict.fromkeys(related),
                        mixin_name,
                    )
                )
            )
            continue
        if re.search(
            r"caused by:|incompatible mods|requires .*missing|suspected mods|provided by |mod file .* needs|failed to load mod|duplicate mods",
            line,
            re.IGNORECASE,
        ):
            hits = [
                file
                for key, file in ids.items()
                if re.search(r"\b" + re.escape(key) + r"\b", line, re.IGNORECASE)
            ]
            issues.append(" • ".join(hits + [line.strip()[:360]]))
    return "\n".join(dict.fromkeys(issues[:30])) or tr(
        "Явних проблем не виявлено.", "No obvious problems found."
    )


def compare(a, b):
    def files(data):
        result = {}
        for path in jars(data):
            try:
                ids, _ = metadata(path, data.get("loader_type"))
            except READ_ERRORS:
                ids = []
            key = ids[0] if ids and ids[0] not in result else path.name
            result[key] = path
        return result

    x, y = files(a), files(b)
    lines = [
        f"{d['name']}  •  {d['version']}  •  {d['loader_type']} {d.get('loader_version', '')}"
        for d in (a, b)
    ]
    for title, items in (
        (a["name"], x.keys() - y.keys()),
        (b["name"], y.keys() - x.keys()),
    ):
        lines.append("\n" + tr("Лише в ", "Only in ") + title + f" ({len(items)})")
        lines.extend((x.get(k) or y[k]).name for k in sorted(items))
    lines.append("\n" + tr("Різні файли", "Different files"))
    lines.extend(
        f"{x[k].name} → {y[k].name}"
        for k in sorted(x.keys() & y.keys())
        if digest(x[k]) != digest(y[k])
    )
    return "\n".join(lines)


class SessionClock:
    def __init__(self, data, start):
        self.path = Path(data["path"], "logs", "launcher.log")
        self.offset = 0
        self.last = start
        self.active = False
        self.played = 0
        self.pending = b""

    def sample(self):
        from core.world_check import JOINED, LEFT

        now = time.monotonic()
        if self.active:
            self.played += now - self.last
        self.last = now
        try:
            with self.path.open("rb") as f:
                f.seek(self.offset)
                raw = self.pending + f.read()
                self.offset = f.tell()
        except OSError:
            return
        *lines, self.pending = raw.split(b"\n")
        for line in lines:
            text = line.decode("utf8", "replace")
            if JOINED.search(text):
                self.active = True
            if LEFT.search(text):
                self.active = False


def sessions(data):
    history = stats(data).get("history", [])
    lines = [
        tr(
            "Дата • у світі / меню й запуск (с) • код",
            "Date • world / menu and loading (s) • exit",
        )
    ]
    for row in reversed(history):
        lines.append(f"{row[0]}   •   {row[1]} / {row[2]}   •   {row[3]}")
    return "\n".join(lines)


def stats(data, start=None, code=None, played=0):
    path = Path(DATA_DIR, "play-stats.json")
    try:
        records = json.loads(path.read_text("utf8"))
    except (OSError, ValueError):
        records = {}
    if not isinstance(records, dict):
        records = {}
    key = str(Path(data["path"]).resolve())
    entry = records.get(key)
    if not isinstance(entry, dict):
        entry = {}
    records[key] = entry
    for field in ("seconds", "sessions", "errors"):
        if type(entry.get(field)) is not int or entry[field] < 0:
            entry[field] = 0
    if not isinstance(entry.get("last"), str):
        entry.pop("last", None)
    if start is not None:
        entry["seconds"] += int(time.monotonic() - start)
        entry["sessions"] += 1
        entry["errors"] += int(bool(code))
        entry["last"] = time.strftime("%Y-%m-%d %H:%M")
        total = int(time.monotonic() - start)
        world = min(total, int(played))
        entry["history"] = (
            entry.get("history", []) + [[entry["last"], world, total - world, code]]
        )[-500:]
        save_json(path, records)
    return entry


def share(data, groups, export=False):
    if not groups:
        return
    file = Path(data["path"], "options.txt")
    common = Path(DATA_DIR, "shared-options.json")
    # Keep version-specific settings and other game options local.
    prefixes = {
        "keys": ("key_",),
        "sound": ("soundCategory_",),
        "mouse": ("mouseSensitivity", "invertYMouse", "invertMouse", "rawMouseInput"),
    }

    def selected(k):
        return any(k.startswith(prefixes[g]) for g in groups if g in prefixes)

    lines = file.read_text("utf8").splitlines() if file.exists() else []
    try:
        values = json.loads(common.read_text("utf8")) if common.exists() else {}
    except ValueError:
        values = {}
    if not isinstance(values, dict):
        values = {}
    if export:
        values.update(
            {
                k: v
                for line in lines
                for k, sep, v in [line.partition(":")]
                if sep and selected(k)
            }
        )
        save_json(common, values)
    else:
        changes = {
            k: v for k, v in values.items() if selected(k) and isinstance(v, str)
        }
        if not changes:
            return
        result = [line for line in lines if line.partition(":")[0] not in changes]
        result.extend(f"{k}:{v}" for k, v in changes.items())
        if file.exists() and not file.with_suffix(".before-share").exists():
            file.with_suffix(".before-share").write_bytes(file.read_bytes())
        temp = file.with_name(".modern-options.tmp")
        with temp.open("x", encoding="utf8") as f:
            f.write("\n".join(result) + "\n")
        temp.replace(file)
