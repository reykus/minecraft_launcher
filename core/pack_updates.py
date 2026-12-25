"""Update a Modrinth pack without replacing the instance or its user data."""

import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import requests

from core import mods
from core.instance_manager import InstanceManager
from core.mod_info import describe
from utils.i18n import tr
from utils.settings import save_json


def _read(path):
    value = json.loads(path.read_text("utf8"))
    if not isinstance(value, dict):
        raise TypeError(path.name)
    return value


def _history(data, receipt=None):
    root = Path(data["path"]).resolve()
    key = receipt or data["modrinth"]["receipt"]
    path = root / ".pack-history" / key
    if not re.fullmatch("[a-f0-9]{32}", key) or path.resolve() != path:
        raise ValueError(str(path))
    return path


def _file(root, name):
    # Never allow metadata from a pack to claim saves, options or internal files.
    path = mods.pack_path(root, name)
    if (
        name.partition("/")[0] not in mods.PACK_DIRS
        or "/" not in name
        or path.resolve() != path
    ):
        raise ValueError(name)
    return path


def _base(name):
    return name.removesuffix(".disabled").casefold()


def _jar(name):
    return _base(name).startswith("mods/") and _base(name).endswith(".jar")


def _inspect(data, names, check):
    """Include manual JARs, even if they were added after a preview."""
    root = Path(data["path"]).resolve()
    paths = set(names) | {"mods/" + p.name for p in mods.mod_files(data)}
    files = {}
    for name in sorted(paths):
        check()
        path = _file(root, name)
        if path.is_file():
            files[name] = mods.digest(path)
    return files


def _owned(files, recorded):
    expected = {_base(k): v for k, v in recorded.items()}
    return {k: v for k, v in files.items() if expected.get(_base(k)) == v}


def _same_runtime(a, b):
    return all(
        a.get(key) == b.get(key) for key in ("version", "loader_type", "loader_version")
    )


def _metadata(data):
    profile = _read(Path(data["path"], "instance.json"))
    if profile.get("modrinth") != data.get("modrinth") or not _same_runtime(
        profile, data
    ):
        raise ValueError(
            tr("Збірку змінено. Відкрийте її знову.", "Instance changed. Reopen it.")
        )
    return profile


def can_rollback(data):
    try:
        return bool(
            data
            and data.get("modrinth")
            and (_history(data) / "previous.json").is_file()
        )
    except (ValueError, TypeError, KeyError, OSError):
        return False


def _published(stamp):
    return datetime.fromisoformat(stamp).timestamp()


def _releases(data, project, *, same_game=False):
    filters = {"version": data["version"]} if same_game else {}
    if data["loader_type"] != "Vanilla":
        filters["loader_type"] = data["loader_type"]
        return mods.pack_versions(filters, project)
    loaders = {name.lower() for name in mods.LOADERS.values()}
    return [
        v
        for v in mods.pack_versions(filters, project)
        if loaders.isdisjoint(v["loaders"])
    ]


def newer_versions(data):
    source = data["modrinth"]
    project = source.get("project_id")
    current = source.get("version_id")
    date = source.get("date_published")
    if not project:
        sha = source["sha512"]
        if not re.fullmatch("[a-f0-9]{128}", sha):
            raise ValueError("SHA-512")
        try:
            found = mods.api("/version_file/" + sha, {"algorithm": "sha512"})
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code != 404:
                raise
            raise ValueError(
                tr(
                    "Архів не розпізнано. У меню «Інструменти» прив’яжіть його до проєкту Modrinth.",
                    "Unrecognized archive. Link it to a Modrinth project in Tools.",
                )
            ) from exc
        if not any(f["hashes"].get("sha512") == sha for f in found["files"]):
            raise ValueError("SHA-512")
        project, current, date = (
            found["project_id"],
            found["id"],
            found["date_published"],
        )
    if not re.fullmatch("[A-Za-z0-9]+", project) or not current or not date:
        raise ValueError("Modrinth")
    installed = _published(date)
    candidates = [
        v
        for v in _releases(data, project)
        if v["id"] != current and _published(v["date_published"]) > installed
    ]
    return sorted(
        candidates,
        key=lambda v: (
            data["version"] not in v["game_versions"],
            v["version_type"] != "release",
        ),
    )


def link_candidates(data, value):
    """Resolve a slug or project URL for instances installed by older launchers."""
    name = value.strip()
    if "://" in name:
        url = urlparse(name)
        parts = url.path.strip("/").split("/")
        if (
            url.hostname not in ("modrinth.com", "www.modrinth.com")
            or len(parts) < 2
            or parts[0] != "modpack"
        ):
            raise ValueError(name)
        name = parts[1]
    if not re.fullmatch("[A-Za-z0-9_-]+", name):
        raise ValueError(name)
    project = mods.api("/project/" + name)
    if project["project_type"] != "modpack":
        raise ValueError(tr("Потрібен проєкт збірки.", "Select a modpack project."))
    return _releases(data, project["id"], same_game=True)


def link(data, release, notify, check=lambda: None, *, preview=False):
    """Adopt only files that still match the selected original release."""
    source = data.get("modrinth")
    if (isinstance(source, dict) and source.get("project_id")) or can_rollback(data):
        raise ValueError(
            tr("Збірку вже прив’язано.", "The instance is already linked.")
        )
    profile = _metadata(data)
    file = mods.primary_file(release)
    expected = {}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "original.mrpack")
        notify(tr("Зіставлення файлів збірки…", "Matching pack files…"))
        mods.download(file["url"], path, file["hashes"]["sha512"])
        check()
        with zipfile.ZipFile(path) as archive:
            if sum(item.file_size for item in archive.infolist()) > mods.PACK_LIMIT:
                raise ValueError("Archive > 4 GiB")
            loader, game, _, items, layers = mods.read_manifest(archive)
            if (
                loader != data["loader_type"]
                or game != data["version"]
                or "modrinth.index.json" not in archive.namelist()
            ):
                raise ValueError(
                    tr("Інша версія гри або завантажувач.", "Different game or loader.")
                )
            for item in items:
                if (item.get("env") or {}).get("client") not in (
                    "unsupported",
                    "optional",
                ):
                    expected[item["path"]] = item["hashes"]["sha512"].lower()
            for prefix in layers:
                for member in archive.infolist():
                    check()
                    if not member.is_dir() and member.filename.startswith(prefix):
                        with archive.open(member) as stream:
                            expected[member.filename[len(prefix) :]] = (
                                hashlib.file_digest(stream, "sha512").hexdigest()
                            )
        source = mods.pack_source(path, release, "")
    expected = {
        n: h for n, h in expected.items() if n.partition("/")[0] in mods.PACK_DIRS
    }
    confirmed = _owned(_inspect(data, expected, check), expected)
    if not confirmed or (any(map(_jar, expected)) and not any(map(_jar, confirmed))):
        raise ValueError(
            tr(
                "Файли не збігаються з вибраним релізом.",
                "No matching files from this release.",
            )
        )
    if preview:
        matches = [n for n in confirmed if _jar(n)]
        libraries = all(
            any(
                t in n.casefold()
                for t in (
                    "api",
                    "library",
                    "lib-",
                    "cloth-config",
                    "architectury",
                    "kotlin",
                )
            )
            for n in matches
        )
        summary = f"{len(confirmed)} / {len(expected)} ({len(confirmed) * 100 // len(expected)}%)"
        if libraries:
            summary += " • " + tr(
                "Немає унікальних модів або збіглися лише типові бібліотеки. Перевірте реліз.",
                "Only common libraries or no distinctive mods matched. Verify release.",
            )
        return (
            summary,
            sorted(confirmed),
            lambda: finish_link(data, profile, source, confirmed, check),
        )
    return finish_link(data, profile, source, confirmed, check)


def finish_link(data, profile, source, confirmed, check):
    check()
    root = Path(data["path"]).resolve()
    if any(mods.digest(_file(root, n)) != h for n, h in confirmed.items()):
        raise ValueError("Files changed")
    if _metadata(data) != profile:
        raise ValueError(str(root))
    entry = _history(data, source["receipt"])
    entry.mkdir(parents=True)
    save_json(entry / "files.json", confirmed)
    save_json(root / "instance.json", {**profile, "modrinth": source})
    return tr(
        f"Прив’язано до Modrinth • збігів {len(confirmed)}",
        f"Linked to Modrinth • {len(confirmed)} matched files",
    )


@dataclass
class Plan:
    data: dict
    profile: dict
    target: dict
    stage: Path
    before: dict
    after: dict
    managed: dict
    snapshot: dict
    preserved: list
    conflicts: list
    temporary: tempfile.TemporaryDirectory | None = None
    configs: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    sources: dict = field(default_factory=dict)

    def close(self):
        if self.temporary:
            self.temporary.cleanup()

    @property
    def rollback(self):
        return self.temporary is None


def _mod_id(root, name, loader):
    if not _jar(name):
        return None
    provided = describe(_file(root, name), loader).provides
    return provided[0] if provided else None


def prepare(data, release, notify, check=lambda: None):
    """Stage an independently verified installation and build a selective file diff."""
    root = Path(data["path"]).resolve()
    profile = _metadata(data)
    current = data["modrinth"]
    if current.get("project_id") and (
        release["project_id"] != current["project_id"]
        or _published(release["date_published"])
        <= _published(current["date_published"])
        or release["id"] == current["version_id"]
    ):
        raise ValueError(
            tr(
                "Виберіть новіший реліз цієї збірки.",
                "Choose a newer release of this modpack.",
            )
        )
    recorded = _read(_history(data) / "files.json")
    notify(tr("Перевірка локальних файлів…", "Checking local files…"))
    snapshot = _inspect(data, recorded, check)
    owned = _owned(snapshot, recorded)
    temp = tempfile.TemporaryDirectory(
        dir=root, prefix=".pack-stage-", ignore_cleanup_errors=True
    )
    try:
        stage_name = mods.install_pack(
            InstanceManager(temp.name),
            release,
            "Update",
            notify,
            check,
            reuse={sha: _file(root, n) for n, sha in owned.items()},
        )
        stage = Path(temp.name, stage_name)
        target = _read(stage / "instance.json")
        if target["loader_type"] != data["loader_type"]:
            raise ValueError(
                tr(
                    "Реліз використовує інший завантажувач.",
                    "The release uses a different loader.",
                )
            )
        incoming = _read(_history(target) / "files.json")
        snapshot = _inspect(data, incoming.keys() | recorded.keys(), check)
        owned = _owned(snapshot, recorded)
        # Existing settings are always local. Only unchanged pack assets can be removed.
        original = {
            n: h
            for n, h in owned.items()
            if n.split("/")[0] not in ("config", "defaultconfigs")
        }
        protected = snapshot.keys() - original.keys()
        protected_names = {_base(n) for n in protected}
        manual_hashes = {snapshot[n] for n in protected if _jar(n)}
        manual = {
            _mod_id(root, n, data["loader_type"]) for n in protected if _jar(n)
        } - {None}
        disabled = {_base(n) for n in original if n.endswith(".jar.disabled")}
        off_ids = {
            _mod_id(root, n, data["loader_type"])
            for n in original
            if n.endswith(".jar.disabled")
        } - {None}
        managed = {}
        conflicts = []
        for name, sha in incoming.items():
            check()
            path = _file(stage, name)
            key = _mod_id(stage, name, data["loader_type"])
            if (
                _base(name) in protected_names
                or key in manual
                or (_jar(name) and sha in manual_hashes)
            ):
                if _jar(name):
                    conflicts.append(name)
                continue
            if name.endswith(".jar") and (_base(name) in disabled or key in off_ids):
                name += ".disabled"
                path.rename(_file(stage, name))
            managed[name] = sha
        configs = {}
        for n, h in incoming.items():
            if not n.startswith(("config/", "defaultconfigs/")):
                continue
            managed[n] = h
            if n not in snapshot or snapshot[n] == h or recorded.get(n) == h:
                continue
            parts = []
            for title, p in (
                (tr("Попередня", "Previous"), _history(data) / "defaults" / n),
                (tr("Ваша", "Local"), root / n),
                (tr("Нова", "Incoming"), stage / n),
            ):
                value = tr("Немає копії", "No snapshot")
                if p.is_file() and p.resolve() == p:
                    with p.open("rb") as stream:
                        value = stream.read(32000).decode("utf8", "replace") + (
                            "…" if p.stat().st_size > 32000 else ""
                        )
                parts.append(title + "\n" + value)
            configs[n] = "\n\n".join(parts)
        before = {n: h for n, h in original.items() if managed.get(n) != h}
        after = {
            n: h
            for n, h in managed.items()
            if original.get(n) != h and n not in protected
        }
        updated = dict(
            profile,
            modrinth=target["modrinth"],
            version=target["version"],
            loader_version=target["loader_version"],
        )
        if not _same_runtime(profile, updated):
            updated.pop("launch_version_id", None)
        from core.activation import matches
        from core.mod_info import BUILTINS

        provided = set(BUILTINS)
        for n in managed:
            if _jar(n) and not n.endswith(".disabled"):
                provided.update(describe(stage / n, data["loader_type"]).provides)
        local = {
            n: describe(root / n, data["loader_type"])
            for n in protected
            if _jar(n) and not n.endswith(".disabled")
        }
        for info in local.values():
            provided.update(info.provides)
        warnings = []
        for n, info in local.items():
            missing = [
                " / ".join(sorted(g)) for g in info.requirements if not g & provided
            ]
            rules = dict(info.version_rules).get("minecraft")
            if rules and not matches(target["version"], rules, target["version"]):
                missing.append("Minecraft " + target["version"])
            if missing or (not rules and target["version"] != profile["version"]):
                warnings.append(n + " → " + (", ".join(missing) or "?"))
        check()
        return Plan(
            data,
            profile,
            updated,
            stage,
            before,
            after,
            managed,
            snapshot,
            sorted(n for n in protected if _jar(n)),
            sorted(conflicts),
            temp,
            configs=configs,
            warnings=warnings,
        )
    except BaseException:
        temp.cleanup()
        raise


def prepare_rollback(data, check=lambda: None):
    """Roll back only the last pack transaction. Never rewind saves or settings."""
    current = _metadata(data)
    entry = _history(data)
    previous = _read(entry / "previous.json")
    delta = _read(entry / "changes.json")
    before, removed = delta["added"], delta["removed"]
    snapshot = _inspect(data, before.keys() | removed.keys(), check)
    root = Path(data["path"]).resolve()
    toggles = {}
    for name in list(before):
        if snapshot.get(name) == before[name]:
            continue
        if _jar(name) and name not in snapshot:
            # A switch in the mod list changes only the suffix, never the bytes.
            other = (
                name.removesuffix(".disabled")
                if name.endswith(".disabled")
                else name + ".disabled"
            )
            if snapshot.get(other) == before[name] and other not in before:
                before[other] = before.pop(name)
                mod_id = _mod_id(root, other, data["loader_type"])
                toggles[mod_id or _base(name)] = other.endswith(".disabled")
                continue
        if name.split("/")[0] in ("config", "defaultconfigs") and name not in removed:
            del before[name]
            continue
        raise ValueError(
            tr("Після оновлення змінено файл", "File changed since the update")
            + " • "
            + name
        )
    stage = entry / "before"
    if stage.resolve() != stage:
        raise ValueError(str(stage))
    # Refuse to silently introduce a duplicate of a mod added after this update.
    protected = snapshot.keys() - before.keys()
    ids = {_mod_id(root, n, data["loader_type"]) for n in protected if _jar(n)} - {None}
    protected_names = {_base(n) for n in protected}
    after, sources = {}, {}
    for name, sha in removed.items():
        check()
        key = _mod_id(stage, name, data["loader_type"])
        if key in ids or _base(name) in protected_names:
            raise ValueError(
                tr("Збіг з локальним модом", "Conflicting local mod") + " • " + name
            )
        target = name
        if _jar(name) and (key or _base(name)) in toggles:
            target = name.removesuffix(".disabled")
            if toggles[key or _base(name)]:
                target += ".disabled"
        if target in after:
            raise FileExistsError(target)
        after[target] = sha
        sources[target] = name
    pack_fields = {
        "version",
        "loader_type",
        "loader_version",
        "launch_version_id",
        "modrinth",
    }
    restored = {k: v for k, v in previous.items() if k in pack_fields or k in current}
    restored.update({k: v for k, v in current.items() if k not in pack_fields})
    restored.update(name=data["name"], path=data["path"])
    # A pack may have been launched for the first time only after the update.
    # Keep that installed profile when rolling back just the pack contents.
    if current.get("launch_version_id") and _same_runtime(current, restored):
        restored["launch_version_id"] = current["launch_version_id"]
    return Plan(
        data,
        current,
        restored,
        stage,
        before,
        after,
        {},
        snapshot,
        [],
        [],
        sources=sources,
    )


class StalePlan(ValueError):
    """Files changed before the first write. A fresh preview is required."""


def apply(plan, notify, check=lambda: None):
    data = plan.data
    root = Path(data["path"]).resolve()
    notify(tr("Перевірка перед заміною…", "Verifying files before applying changes…"))
    paths = plan.snapshot.keys() | plan.after.keys() | plan.before.keys()
    current = _inspect(data, paths, check)
    changed = {
        name
        for name in paths | current.keys()
        if current.get(name) != plan.snapshot.get(name)
    }
    before = plan.before
    if plan.rollback:
        # Helpers such as Crash Assistant may still localize newly introduced
        # configs after the client exits. Preserve them as local edits.
        keep = {
            n
            for n in changed
            if n.startswith(("config/", "defaultconfigs/")) and n not in plan.after
        }
        before = {n: h for n, h in before.items() if n not in keep}
        changed -= keep
    if _metadata(data) != plan.profile or changed:
        raise StalePlan(
            tr("Файли змінилися. Повторіть перевірку.", "Files changed. Check again.")
            + " • "
            + (", ".join(sorted(changed)[:5]) or "instance.json")
        )
    for name, sha in plan.after.items():
        check()
        if mods.digest(_file(plan.stage, plan.sources.get(name, name))) != sha:
            raise ValueError("SHA-512 • " + name)
    check()
    if plan.rollback:
        backup = _history(data) / ("reverted-" + uuid4().hex)
    else:
        entry = _history(data, plan.target["modrinth"]["receipt"])
        entry.mkdir(parents=True)
        for n in plan.managed:
            if n.startswith(("config/", "defaultconfigs/")):
                dest = entry / "defaults" / n
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(plan.stage / n, dest)
        save_json(entry / "files.json", plan.managed)
        save_json(entry / "previous.json", plan.profile)
        save_json(entry / "changes.json", {"removed": plan.before, "added": plan.after})
        backup = entry / "before"
    # No cancellation between the first move and the final atomic profile write.
    mods._switch(
        root,
        plan.stage,
        before,
        plan.after,
        backup,
        lambda: save_json(root / "instance.json", plan.target),
        sources=plan.sources,
        receipt=plan.target["modrinth"]["receipt"],
    )
    number = plan.target["modrinth"]["version_number"]
    return (
        (
            tr("Збірку відновлено", "Modpack restored")
            if plan.rollback
            else tr("Збірку оновлено", "Modpack updated")
        )
        + " • "
        + number
    )


def trial_launch(plan, notify, check, config):
    from core import isolation, storage
    from core.minecraft_runner import MinecraftRunner

    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(plan.data["path"])
            dest = Path(tmp)
            storage.require(
                dest,
                sum(storage.size(root / n) for n in mods.PACK_DIRS)
                + storage.size(plan.stage),
            )
            isolation.copy_settings(root, dest)
            (dest / "mods").mkdir()
            for jar in mods.jars(plan.data):
                check()
                shutil.copyfile(jar, dest / "mods" / jar.name)
            for n in plan.before:
                (dest / n).unlink(missing_ok=True)
            for n in plan.after:
                check()
                (dest / n).parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(plan.stage / n, dest / n)
            trial = dict(plan.target, path=tmp, _diagnostic=True)
            notify(tr("Тестовий запуск", "Trial launch"))
            java = MinecraftRunner.prepare(
                trial,
                {"setStatus": notify},
                java_path=config.get("java_path"),
                java_dir=config.get("java_dir"),
            )
            check()
            process = MinecraftRunner.launch_instance(
                trial, "ModCheck", config.get("ram_mb", 2048), java
            )

            def cancelled():
                check()
                return False

            error = isolation.monitor(process, dest, cancelled)
            if error:
                raise ValueError(str(error))
        return plan
    except BaseException:
        plan.close()
        raise
