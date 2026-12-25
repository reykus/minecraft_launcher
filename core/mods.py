import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import requests

from core import storage, transfers
from core.loaders import compatible_releases
from core.minecraft_runner import MinecraftRunner
from utils.i18n import tr
from utils.settings import save_json

API = "https://api.modrinth.com/v2"
HEADERS = {"User-Agent": "reykus/ModernMC/1.1 (github.com/reykus/minecraft_launcher)"}
LOADERS = {
    "fabric-loader": "Fabric",
    "forge": "Forge",
    "quilt-loader": "Quilt",
    "neoforge": "NeoForge",
}


def api(route, params=None, body=None):
    r = requests.request(
        "GET" if body is None else "POST",
        API + route,
        params=params,
        json=body,
        headers=HEADERS,
        timeout=(6, 20),
    )
    r.raise_for_status()
    return r.json()


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha512").hexdigest()


def jars(data):
    return sorted(Path(data["path"], "mods").glob("*.jar"))


def safe_path(root, name):
    parts = name.split("/")
    if any(
        not p
        or p in (".", "..")
        or p.endswith((" ", "."))
        or "\\" in p
        or ":" in p
        or (hasattr(os.path, "isreserved") and os.path.isreserved(p))
        for p in parts
    ):
        raise ValueError(name)
    path = root.joinpath(*parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(name)
    return path


def download(url, path, expected):
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in (
        "cdn.modrinth.com",
        "cdn-raw.modrinth.com",
        "github.com",
        "raw.githubusercontent.com",
        "gitlab.com",
    ):
        raise ValueError(tr("Недозволене джерело", "Unsupported source") + " " + url)
    path.parent.mkdir(parents=True, exist_ok=True)
    transfers.fetch(url, path, expected, HEADERS)


def search(data, query, category="", order="downloads", offset=0, *, packs=False):
    kind = "modpack" if packs else "mod"
    facets = [["project_type:" + kind], ["client_side!=unsupported"]]
    if data.get("version"):
        facets.append(["versions:" + data["version"]])
    if data.get("loader_type"):
        facets.append(["categories:" + data["loader_type"].lower()])
    if category:
        facets.append(["categories:" + category])
    return api(
        "/search",
        {
            "query": query,
            "facets": json.dumps(facets),
            "limit": 30,
            "index": order,
            "offset": offset,
        },
    )["hits"]


def versions(data, project):
    params = {}
    if data.get("loader_type"):
        params["loaders"] = json.dumps([data["loader_type"].lower()])
    if data.get("version"):
        params["game_versions"] = json.dumps([data["version"]])
    results = api(f"/project/{project}/version", params)
    return sorted(results, key=lambda v: v["date_published"], reverse=True)


def pack_versions(filters, project):
    """Keep the exact game/loader pairing and only installable Modrinth packs."""
    result = []
    for version in versions(filters, project):
        if version["project_id"] != project:
            continue
        if (
            filters.get("version")
            and filters["version"] not in version["game_versions"]
        ):
            continue
        if (
            filters.get("loader_type")
            and filters["loader_type"].lower() not in version["loaders"]
        ):
            continue
        files = [
            f
            for f in version["files"]
            if f["filename"].lower().endswith(".mrpack")
            and f.get("hashes", {}).get("sha512")
        ]
        if files:
            result.append(dict(version, files=files))
    return result


def install_pack(manager, version, name, notify, check=lambda: None, *, reuse=None):
    file = primary_file(version)
    if not file["filename"].lower().endswith(".mrpack"):
        raise ValueError(file["filename"])
    destination = Path(manager.directory, manager.clean_name(name))
    if destination.exists():
        raise FileExistsError(str(destination))
    with tempfile.TemporaryDirectory(dir=manager.directory) as tmp:
        target = Path(tmp, "download.mrpack")
        check()
        transfers.batch([file])
        storage.require(manager.directory, file.get("size", 0))
        notify(tr("Завантаження збірки", "Downloading pack") + " • " + file["filename"])
        download(file["url"], target, file["hashes"]["sha512"])
        check()
        return import_pack(
            manager, target, name, notify, check=check, release=version, reuse=reuse
        )


def mod_files(data):
    return sorted(
        [*jars(data), *Path(data["path"], "mods").glob("*.jar.disabled")],
        key=lambda p: p.name.casefold(),
    )


def _selection(data, names):
    root = Path(data["path"]).resolve() / "mods"
    if root.is_symlink() or root.resolve() != root:
        raise ValueError(str(root))
    result = []
    for name in dict.fromkeys(names):
        path = safe_path(root, name)
        if (
            path.parent != root
            or not path.is_file()
            or path.is_symlink()
            or not name.endswith((".jar", ".jar.disabled"))
        ):
            raise ValueError(name)
        result.append(path)
    if not result:
        raise ValueError(tr("Виберіть моди", "Select mods"))
    return result


def set_enabled(data, names, enabled):
    """Preflight the whole selection. Undo completed renames on any later error."""
    changes = {}
    for path in _selection(data, names):
        if path.name.endswith(".disabled") != enabled:
            continue
        target = path.with_name(
            path.name.removesuffix(".disabled") if enabled else path.name + ".disabled"
        )
        if target.exists() or target.is_symlink():
            raise FileExistsError(target.name)
        changes[path] = target
    done = []
    try:
        for path, target in changes.items():
            if target.exists() or target.is_symlink():
                raise FileExistsError(target.name)
            move_path(path, target)
            done.append((path, target))
    except Exception:
        for path, target in reversed(done):
            move_path(target, path)
        raise
    return {path.name: target.name for path, target in changes.items()}


def toggle(data, name):
    return set_enabled(data, [name], name.endswith(".disabled"))[name]


def remove_mods(data, names):
    paths = _selection(data, names)
    folder = paths[0].parent
    before = fingerprint(folder)
    after = before.copy()
    for path in paths:
        del after[path.name]
    _commit(folder, None, before, after, "remove")
    return tr(f"Видалено модів • {len(paths)}", f"Mods removed • {len(paths)}")


def identify(data, include_disabled=False):
    return identify_paths(mod_files(data) if include_disabled else jars(data))


def identify_paths(files, check=lambda: None):
    paths = {}
    for path in files:
        check()
        paths[path] = digest(path)
    found = {}
    hashes = list(paths.values())
    for i in range(0, len(hashes), 100):
        check()
        batch = hashes[i : i + 100]
        try:
            found.update(
                api("/version_files", body={"hashes": batch, "algorithm": "sha512"})
            )
        except requests.RequestException:
            for h in batch:
                check()
                try:
                    found[h] = api("/version_file/" + h, {"algorithm": "sha512"})
                except requests.HTTPError as exc:
                    if exc.response.status_code != 404:
                        raise
    return {path: found.get(h) for path, h in paths.items()}


def supports(data, v):
    return (
        data["version"] in v["game_versions"]
        and data["loader_type"].lower() in v["loaders"]
    )


def migration(data, target):
    if target not in compatible_releases(
        data["loader_type"], MinecraftRunner.get_vanilla_versions()
    ):
        raise ValueError(
            tr(
                "Завантажувач не підтримує цю версію",
                "Loader does not support this version",
            )
        )
    dest = {**data, "version": target}
    lines = [f"{data['version']} → {target}  •  {data['loader_type']}"]
    for path, current in identify(data).items():
        if not current:
            state = tr("Невідомий", "Unknown")
        elif supports(dest, current):
            state = tr("Сумісний", "Compatible")
        elif choices := versions(dest, current["project_id"]):
            state = "→ " + choices[0]["version_number"]
        else:
            state = tr("Немає версії", "Unavailable")
        lines.append(f"{state}    {path.name}")
    return "\n".join(lines)


def latest(choices):
    return next((v for v in choices if v["version_type"] == "release"), choices[0])


def updates(data, notify, *, installed=None, only=None):
    entries = identify(data, True) if installed is None else installed
    current = {}
    choices_by_id = {}
    newest = {}
    for i, (path, v) in enumerate(entries.items(), 1):
        notify(f"{i}/{len(entries)}   {path.name}")
        if not v:
            continue
        pid = v["project_id"]
        current[pid] = v
        if only is not None and path not in only:
            continue
        choices = versions(data, pid)
        if choices:
            candidate = latest(choices)
            if candidate["date_published"] > v["date_published"]:
                newest[pid] = candidate
                choices_by_id[pid] = {choice["id"]: choice for choice in choices}

    # A new release may require an exact build of another installed mod.
    # Re-evaluate the whole set when a pin changes a transitive dependency.
    selected = newest.copy()
    seen = set()
    while True:
        state = frozenset((pid, v["id"]) for pid, v in selected.items())
        if state in seen:
            raise ValueError(
                tr(
                    "Циклічний конфлікт версій модів.",
                    "Conflicting mod version requirements.",
                )
            )
        seen.add(state)
        pins = {}
        for release in (current | selected).values():
            for dep in release["dependencies"]:
                if dep["dependency_type"] != "required" or not dep["version_id"]:
                    continue
                pid = dep["project_id"]
                if pid in newest:
                    pins.setdefault(pid, set()).add(dep["version_id"])
        compatible = newest.copy()
        for pid, ids in pins.items():
            if len(ids) > 1:
                # The combined plan will explain the conflict. Keep separate
                # releases visible so the user can still review them.
                continue
            pinned = choices_by_id[pid].get(next(iter(ids)))
            if pinned and pinned["date_published"] > current[pid]["date_published"]:
                compatible[pid] = pinned
            else:
                compatible.pop(pid)
        if compatible == selected:
            break
        selected = compatible
    return [
        (path, old, selected[old["project_id"]])
        for path, old in entries.items()
        if old and old["project_id"] in selected
    ]


def plan(data, project, version_id=None, *, selected_only=False):
    installed = identify(data, True)
    changes = _resolve(
        data, installed, {project: version_id}, selected_only=selected_only
    )
    return changes, {p.name: digest(p) for p in installed}


def _resolve_releases(
    data,
    installed,
    targets,
    *,
    bulk=False,
    selected_only=False,
    check=lambda: None,
    available=None,
    activating=False,
):
    """Resolve the same dependency tree for selection previews and installations."""
    local = {v["project_id"]: (p, v) for p, v in installed.items() if v}
    if len(local) != sum(bool(v) for v in installed.values()):
        raise ValueError(
            tr(
                "Знайдено кілька JAR одного проєкту. Перевірте папку mods.",
                "Multiple JARs of one project. Check the mods folder.",
            )
        )
    selected = {}
    required = {}
    cached = dict(available or {})

    def release(version):
        if version not in cached:
            cached[version] = api("/version/" + version)
        return cached[version]

    # Resolve exact requirements before generic ones, including those from
    # other selected roots. A shared library should only appear once.
    unpinned = []

    def add(pid, exact=None):
        check()
        requested = targets.get(pid)
        if exact and requested and requested != exact:
            name = local[pid][0].name if pid in local else pid
            raise ValueError(tr("Конфлікт версій", "Version conflict") + f" • {name}")
        exact = requested or exact
        if pid in selected:
            if exact and selected[pid]["id"] != exact:
                raise ValueError("Conflict: " + pid)
            return
        old = local.get(pid)
        if exact:
            v = release(exact)
            if v["id"] != exact:
                raise ValueError("Conflict: " + pid)
        elif old and pid not in targets and supports(data, old[1]):
            v = old[1]
        else:
            choices = versions(data, pid)
            if not choices:
                raise ValueError(
                    tr("Немає сумісного файла", "No compatible file") + " • " + pid
                )
            v = latest(choices)
            if (
                old
                and supports(data, old[1])
                and old[1]["date_published"] > v["date_published"]
            ):
                v = old[1]
        if v["project_id"] != pid or not supports(data, v):
            raise ValueError("Conflict: " + pid)
        if selected_only and old and pid not in targets and v["id"] != old[1]["id"]:
            name = old[0].name
            raise ValueError(
                tr(
                    f"Потрібно також оновити {name}. Додайте мод до вибраних і повторіть спробу.",
                    f"Also select {name} to meet a required dependency, then try again.",
                )
            )
        if (
            bulk
            and old
            and v["id"] != old[1]["id"]
            and v["date_published"] <= old[1]["date_published"]
        ):
            raise ValueError(
                tr(
                    "Залежність вимагає старішої версії",
                    "Dependency requires a downgrade",
                )
                + " • "
                + old[0].name
            )
        selected[pid] = v
        required[pid] = set()
        for dep in v["dependencies"]:
            if dep["dependency_type"] == "required":
                pin = dep.get("version_id")
                key = dep.get("project_id")
                if not key:
                    if not pin:
                        raise ValueError(
                            tr("Невідома залежність", "Unknown dependency")
                            + " • "
                            + pid
                        )
                    key = release(pin)["project_id"]
                required[pid].add(key)
                if pin:
                    add(key, pin)
                else:
                    unpinned.append(key)

    for project, version in targets.items():
        add(project, version)
    while unpinned:
        add(unpinned.pop())

    # Disabled roots and their new private dependencies must stay inactive.
    inactive = {
        pid for pid, (path, _) in local.items() if path.name.endswith(".disabled")
    }
    todo = list(targets.keys() - inactive if bulk else targets)
    active = set()
    while todo:
        pid = todo.pop()
        if pid in active:
            continue
        if pid in inactive and not activating:
            raise ValueError(
                tr("Спочатку увімкніть мод", "Enable the mod first")
                + " • "
                + local[pid][0].name
            )
        active.add(pid)
        todo.extend(required[pid])

    # Also inspect constraints declared by unmodified dependents. Some
    # incompatibility declarations only apply to one release of a project.
    enabled = {k: v for k, (_, v) in local.items() if k not in inactive}
    enabled.update({k: v for k, v in selected.items() if k in active or k in enabled})
    for pid, build in enabled.items():
        for dep in build.get("dependencies", []):
            key = dep.get("project_id")
            if key not in enabled or (pid not in selected and key not in selected):
                continue
            if pid not in selected and not (bulk or selected_only):
                continue
            pinned = dep.get("version_id")
            matches = not pinned or pinned == enabled[key]["id"]
            if (dep["dependency_type"] == "incompatible" and matches) or (
                dep["dependency_type"] == "required" and not matches
            ):
                name = local[pid][0].name if pid in local else pid
                raise ValueError(
                    tr("Конфлікт версій", "Version conflict") + " • " + name
                )

    resolved = []
    for pid, v in selected.items():
        old = local.get(pid)
        if (
            old
            and old[1]["id"] == v["id"]
            and not (activating and pid in inactive and pid in active)
        ):
            continue
        disabled = pid in inactive if old else pid not in active
        resolved.append((old[0] if old else None, v, disabled))
    return resolved


def update_dependencies(data, installed, targets, available, check=lambda: None):
    """Preview additional upgrades and new installs, without downloading JARs."""
    resolved = _resolve_releases(
        data, installed, targets, bulk=True, check=check, available=available
    )
    return [
        (path, version)
        for path, version, _ in resolved
        if version["project_id"] not in targets
    ]


def primary_file(version):
    files = version["files"]
    return next((f for f in files if f["primary"]), files[0])


def _resolve(
    data, installed, targets, *, bulk=False, selected_only=False, check=lambda: None
):
    releases = _resolve_releases(
        data, installed, targets, bulk=bulk, selected_only=selected_only, check=check
    )
    changes = []
    for path, v, disabled in releases:
        file = primary_file(v)
        if "/" in file["filename"] or not file["filename"].endswith(".jar"):
            raise ValueError(file["filename"])
        if disabled:
            file = dict(file, filename=file["filename"] + ".disabled")
        changes.append((path.name if path else None, file))
    return changes


def update_all(data, releases, notify, check=lambda: None, *, selected_only=False):
    """Pin the displayed releases. Stale results never replace newer local files."""
    if not releases:
        raise ValueError(tr("Немає оновлень", "No updates available"))
    check()
    notify(tr("Перевірка файлів та залежностей…", "Checking files and dependencies…"))
    folder = Path(data["path"], "mods")
    before = fingerprint(folder)
    installed = identify_paths([folder / name for name in before], check=check)
    targets = {}
    for name, project, old_id, new_id in releases:
        current = installed.get(folder / name)
        if not current or current["project_id"] != project or current["id"] != old_id:
            raise ValueError(
                tr(
                    "Файли змінилися. Перевірте оновлення ще раз.",
                    "Files changed. Check for updates again.",
                )
            )
        targets[project] = new_id
    changes = _resolve(
        data, installed, targets, bulk=True, selected_only=selected_only, check=check
    )
    if not changes:
        return tr("Моди вже оновлені", "Already up to date")
    kind = "update_selected" if selected_only else "update_all"
    apply_mods(data, changes, before, notify, kind=kind, check=check)
    return tr(f"Оновлено модів • {len(targets)}", f"Mods updated • {len(targets)}")


def fingerprint(root):
    return {
        p.name: digest(p)
        for suffix in ("*.jar", "*.jar.disabled")
        for p in root.glob(suffix)
    }


def _switch(mods, source, before, after, backup, commit, *, sources=None, receipt=None):
    """Replace changed files. Roll back each completed move on failure."""
    backup.mkdir()
    marker = storage.journal(mods, backup, before, after, receipt, sources)
    removed = []
    added = []
    try:
        for name, value in before.items():
            if after.get(name) != value:
                previous = safe_path(backup, name)
                previous.parent.mkdir(exist_ok=True, parents=True)
                move_path(safe_path(mods, name), previous)
                removed.append(name)
        for name, value in after.items():
            if before.get(name) != value:
                target = safe_path(mods, name)
                if target.exists():
                    raise FileExistsError(name)
                target.parent.mkdir(exist_ok=True, parents=True)
                original = safe_path(source, (sources or {}).get(name, name))
                move_path(original, target)
                added.append((target, original))
        commit()
    except Exception:
        for target, original in reversed(added):
            move_path(target, original)
        for name in removed:
            move_path(backup / name, mods / name)
        if marker:
            marker.unlink()
        raise
    if marker:
        marker.unlink()


def _commit(mods, stage, before, after, kind, check=lambda: None):
    root = mods.parent.resolve()
    history = root / ".mod-history"
    if mods.resolve() != root / "mods" or history.resolve() != history:
        raise ValueError(str(root))
    if fingerprint(mods) != before:
        raise ValueError(
            tr("Папка модів змінилася", "Mods changed during installation")
        )
    check()
    entry = history / uuid4().hex
    entry.mkdir(parents=True)
    save_json(entry / "before.json", before)
    save_json(entry / "action.json", kind)
    _switch(
        mods,
        stage,
        before,
        after,
        entry / "mods",
        lambda: save_json(entry / "after.json", after),
    )


def apply_mods(
    data,
    changes,
    before,
    notify,
    *,
    kind="install",
    check=lambda: None,
    enable=(),
    validate=None,
):
    root = Path(data["path"]).resolve()
    mods = root / "mods"
    mods.mkdir(exist_ok=True)
    transfers.batch([f for _, f in changes])
    storage.require(root, sum(f.get("size", 0) for _, f in changes))
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        after = dict(before)
        for old, _ in changes:
            if old:
                del after[old]
        for path in enable:
            check()
            name = path.name.removesuffix(".disabled")
            if (
                name == path.name
                or name in after
                or path.parent.resolve() != mods
                or path.is_symlink()
            ):
                raise ValueError(path.name)
            shutil.copyfile(path, safe_path(stage, name))
            after[name] = after.pop(path.name)
            if digest(stage / name) != after[name]:
                raise ValueError(path.name)
        existing = {n.removesuffix(".disabled").casefold() for n in after}
        for index, (_, file) in enumerate(changes, 1):
            check()
            name = file["filename"]
            stem = name.removesuffix(".disabled").casefold()
            if (
                stem in existing
                or not name.endswith((".jar", ".jar.disabled"))
                or "/" in name
            ):
                raise FileExistsError(name)
            existing.add(stem)
            notify(f"{index}/{len(changes)}   {name}")
            target = safe_path(stage, name)
            download(file["url"], target, file["hashes"]["sha512"])
            if not zipfile.is_zipfile(target):
                raise ValueError(name)
            after[name] = digest(target)
        if validate:
            validate(stage)
        check()
        _commit(mods, stage, before, after, kind, check)
    return tr("Моди встановлено", "Mods installed")


def _last_change(data):
    history = Path(data["path"]).resolve() / ".mod-history"
    if history.resolve() != history:
        raise ValueError(str(history))
    return max(
        history.glob("*/after.json"), key=lambda p: p.stat().st_mtime_ns, default=None
    )


def last_action(data):
    try:
        last = _last_change(data)
        if not last:
            return None
        kind = last.with_name("action.json")
        return json.loads(kind.read_text("utf8")) if kind.is_file() else "install"
    except (ValueError, OSError):
        return None


def undo(data):
    root = Path(data["path"]).resolve()
    last = _last_change(data)
    if not last:
        raise ValueError(tr("Історія порожня", "No changes to undo"))
    entry = last.parent
    mods = root / "mods"
    saved = entry / "mods"
    if saved.resolve() != saved or mods.resolve() != mods:
        raise ValueError(str(saved))
    current = fingerprint(mods)
    if current != json.loads(last.read_text("utf8")):
        raise ValueError(
            tr(
                "Моди змінено вручну. Відкат зупинено.",
                "Local mods changed. Undo stopped.",
            )
        )
    manifest = entry / "before.json"
    before = (
        json.loads(manifest.read_text("utf8"))
        if manifest.exists()
        else fingerprint(saved)
    )
    for name, value in before.items():
        path = safe_path(saved, name)
        if (
            path.parent != saved
            or not name.endswith((".jar", ".jar.disabled"))
            or (current.get(name) != value and digest(path) != value)
        ):
            raise ValueError(name)
    _switch(
        mods,
        saved,
        current,
        before,
        entry / ("reverted-" + uuid4().hex),
        lambda: last.rename(entry / "undone.json"),
    )
    return tr("Попередні моди відновлено", "Previous mods restored")


def pack_path(root, name):
    if name.split("/")[0].lower() in (
        ".pending-swap.json",
        ".mod-history",
        ".pack-history",
        "instance.json",
        ".modern-options.tmp",
    ) or name.startswith(".reverted-"):
        raise ValueError(name)
    return safe_path(root, name)


def move_path(source, target):
    # Windows scanners sometimes keep newly written jars open briefly.
    for delay in (0.1, 0.2, 0.4, 0.8, 1.6, None):
        try:
            return source.rename(target)
        except PermissionError:
            if delay is None or target.exists():
                raise
            time.sleep(delay)


PACK_DIRS = {
    "mods",
    "config",
    "defaultconfigs",
    "scripts",
    "kubejs",
    "resourcepacks",
    "shaderpacks",
}
PACK_LIMIT = 4 * 1024**3


def read_manifest(archive):
    """Return loader, game, pinned build, downloads and extraction layers."""
    if "modrinth.index.json" in archive.namelist():
        index = json.loads(archive.read("modrinth.index.json"))
        if index["game"] != "minecraft" or index["formatVersion"] != 1:
            raise ValueError("Unsupported mrpack")
        deps = index["dependencies"]
        version = deps["minecraft"]
        keys = set(deps) - {"minecraft"}
        if len(keys) > 1 or not keys <= LOADERS.keys():
            raise ValueError(str(deps))
        key = next(iter(keys), None)
        loader = LOADERS.get(key, "Vanilla")
        build = deps.get(key, "")
        files = index["files"]
        layers = ("overrides/", "client-overrides/")
    elif "instance.json" in archive.namelist():
        instance = json.loads(archive.read("instance.json"))
        if instance.get("modern_mc_format") != 1:
            raise ValueError(
                tr(
                    "Потрібен ZIP, експортований з Modern MC.",
                    "Use a ZIP exported from Modern MC.",
                )
            )
        loader = instance["loader_type"]
        version = instance["version"]
        build = instance.get("loader_version", "")
        files = []
        layers = ("",)
    else:
        raise ValueError(
            tr(
                "Немає опису збірки Modern MC або Modrinth.",
                "Missing Modern MC or Modrinth manifest.",
            )
        )
    if (
        loader not in ("Vanilla", *LOADERS.values())
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", version)
        or not re.fullmatch(r"[a-zA-Z0-9._+-]*", build)
        or build.startswith(".")
    ):
        raise ValueError(
            tr("Неправильна версія або завантажувач.", "Invalid version or mod loader.")
        )
    return loader, version, build, files, layers


def pack_source(filename, release, version_number):
    source = {
        "sha512": digest(Path(filename)),
        "version_number": str(version_number),
        "receipt": uuid4().hex,
    }
    if release:
        source.update(
            project_id=release["project_id"],
            version_id=release["id"],
            version_number=release["version_number"],
            date_published=release["date_published"],
        )
    return source


def import_pack(
    manager, filename, name, notify, *, check=lambda: None, release=None, reuse=None
):
    with zipfile.ZipFile(filename) as archive:
        check()
        if sum(x.file_size for x in archive.infolist()) > PACK_LIMIT:
            raise ValueError("Archive > 4 GiB")
        loader, version, build, files, layers = read_manifest(archive)
        if release and (
            "modrinth.index.json" not in archive.namelist()
            or version not in release["game_versions"]
            or (loader != "Vanilla" and loader.lower() not in release["loaders"])
        ):
            raise ValueError(
                tr(
                    "Версія або завантажувач архіву не збігаються з описом.",
                    "The archive does not match the advertised game or loader.",
                )
            )
        safe_name = manager.clean_name(name)
        dest = Path(manager.directory, safe_name)
        if dest.exists():
            raise FileExistsError(str(dest))
        with tempfile.TemporaryDirectory(dir=manager.directory) as tmp:
            stage = Path(tmp) / "client"
            stage.mkdir()
            files = transfers.selected(files)
            transfers.batch(files)
            storage.require(
                stage,
                sum(
                    x.get("fileSize", 0)
                    * (2 if x["path"].startswith(("config/", "defaultconfigs/")) else 1)
                    for x in files
                )
                + sum(
                    x.file_size
                    * (
                        2
                        if "/config/" in x.filename or "/defaultconfigs/" in x.filename
                        else 1
                    )
                    for x in archive.infolist()
                ),
            )
            for i, item in enumerate(files, 1):
                check()
                path = pack_path(stage, item["path"])
                notify(f"{i}/{len(files)}   {path.name}")
                sha = item["hashes"]["sha512"].lower()
                existing = (reuse or {}).get(sha)
                if existing:
                    transfers.tick(item.get("fileSize", 0), False)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with existing.open("rb") as src, path.open("xb") as out:
                        shutil.copyfileobj(src, out)
                    if digest(path) != sha:
                        raise ValueError("SHA-512 • " + path.name)
                else:
                    download(item["downloads"][0], path, sha)
            for prefix in layers:
                for member in archive.infolist():
                    check()
                    if member.is_dir() or not member.filename.startswith(prefix):
                        continue
                    if not prefix:
                        if member.filename == "instance.json":
                            continue
                        if member.filename.partition("/")[0] not in PACK_DIRS:
                            raise ValueError(member.filename)
                        notify(member.filename)
                    target = pack_path(stage, member.filename[len(prefix) :])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as src, target.open("wb") as out:
                        shutil.copyfileobj(src, out)
            for folder in ("mods", "saves"):
                (stage / folder).mkdir(exist_ok=True)
            data = {
                "name": safe_name,
                "path": str(dest),
                "version": version,
                "loader_type": loader,
                "loader_version": build,
            }
            if "modrinth.index.json" in archive.namelist():
                number = json.loads(archive.read("modrinth.index.json")).get(
                    "versionId", ""
                )
                source = pack_source(filename, release, number)
                managed = {}
                for directory in PACK_DIRS:
                    for file in (stage / directory).rglob("*"):
                        check()
                        if file.is_file():
                            managed[file.relative_to(stage).as_posix()] = digest(file)
                entry = stage / ".pack-history" / source["receipt"]
                entry.mkdir(parents=True)
                for n in managed:
                    if n.startswith(("config/", "defaultconfigs/")):
                        copy = entry / "defaults" / n
                        copy.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(stage / n, copy)
                save_json(entry / "files.json", managed)
                data["modrinth"] = source
            save_json(stage / "instance.json", data)
            check()
            try:
                move_path(stage, dest)
            except PermissionError:
                # A scanner may still hold one of the downloaded JARs. Publish
                # instance.json last so partially copied packs remain invisible.
                dest.mkdir()
                try:
                    (stage / "instance.json").unlink()
                    shutil.copytree(stage, dest, dirs_exist_ok=True)
                    save_json(dest / "instance.json", data)
                except Exception:
                    shutil.rmtree(dest, ignore_errors=True)
                    raise
            return safe_name
