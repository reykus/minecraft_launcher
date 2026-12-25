"""Read client mod metadata and check dependencies without executing JARs."""

import json
import re
import tomllib
import zipfile
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

MANIFESTS = {
    "Fabric": "fabric.mod.json",
    "Quilt": "quilt.mod.json",
    "NeoForge": "META-INF/neoforge.mods.toml",
    "Forge": "META-INF/mods.toml",
}
BUILTINS = {"minecraft", "java", "fabricloader", "quilt_loader", "forge", "neoforge"}
READ_ERRORS = (
    OSError,
    ValueError,
    RuntimeError,
    TypeError,
    IndexError,
    KeyError,
    AttributeError,
    zipfile.BadZipFile,
    EOFError,
    zlib.error,
)


def manifest(jar, loader_type=None):
    # Universal JARs may declare different dependencies for each loader.
    preferred = [MANIFESTS.get(loader_type)]
    if loader_type == "NeoForge":
        preferred.append(MANIFESTS["Forge"])
    for name in dict.fromkeys([*preferred, *MANIFESTS.values()]):
        if name not in jar.NameToInfo:
            continue
        if jar.getinfo(name).file_size > 2_000_000:
            raise ValueError(name)
        raw = jar.read(name).decode("utf-8-sig")
        if not name.endswith(".toml"):
            return json.loads(raw)
        info = tomllib.loads(raw)
        if name == MANIFESTS["NeoForge"]:
            for group in info.get("dependencies", {}).values():
                for dep in group:
                    if "mandatory" not in dep:
                        dep.setdefault("type", "required")
        return info
    return {}


@dataclass(frozen=True)
class ModInfo:
    name: str
    author: str = ""
    version: str = ""
    description: str = ""
    icon: bytes = b""
    broken: bool = False
    provides: tuple[str, ...] = ()
    requirements: tuple[frozenset[str], ...] = ()
    version_rules: tuple[tuple[str, tuple[str, ...]], ...] = ()


def _identifier(value):
    if isinstance(value, dict):
        value = value.get("id")
    return value if isinstance(value, str) else ""


def _relations(info):
    """Each requirement is a set of alternative IDs. Only client dependencies matter."""
    if not info:
        return (), ()
    if "mods" in info:
        provided = [m["modId"] for m in info["mods"]]
        required = [
            frozenset([dep["modId"]])
            for group in info.get("dependencies", {}).values()
            for dep in group
            if str(dep.get("side", "BOTH")).upper() != "SERVER"
            and (dep.get("mandatory") or dep.get("type") == "required")
        ]
    else:
        loader = info.get("quilt_loader", info)
        provided = [loader["id"], *map(_identifier, loader.get("provides", []))]
        required = []
        for dep in loader.get("depends", []):
            candidates = dep if isinstance(dep, list) else [dep]
            group = frozenset(
                _identifier(item)
                for item in candidates
                if not isinstance(item, dict) or not item.get("optional")
            ) - {""}
            if group:
                required.append(group)
    return tuple(dict.fromkeys(filter(None, provided))), tuple(required)


def relations(jar, info, loader_type=None):
    """Include declared bundled libraries by mod ID, irrespective of the JAR name."""
    provided, required = _relations(info)
    if not info:
        return provided, required
    names = info.get("quilt_loader", info).get("jars", [])
    jarjar = "META-INF/jarjar/metadata.json"
    if (
        "mods" in info
        and jarjar in jar.NameToInfo
        and jar.getinfo(jarjar).file_size <= 2_000_000
    ):
        names = [
            entry["path"] for entry in json.loads(jar.read(jarjar)).get("jars", [])
        ]
    ids = dict.fromkeys(provided)
    needs = dict.fromkeys(required)
    # Bound embedded reads and inspect a single level without extracting to disk.
    remaining = 32 * 1024**2
    for entry in names[:128]:
        name = entry.get("file") if isinstance(entry, dict) else entry
        if not isinstance(name, str) or name not in jar.NameToInfo:
            continue
        size = jar.getinfo(name).file_size
        if size > remaining:
            continue
        remaining -= size
        try:
            with zipfile.ZipFile(BytesIO(jar.read(name))) as bundled:
                libraries, dependencies = _relations(manifest(bundled, loader_type))
                ids.update(dict.fromkeys(libraries))
                needs.update(dict.fromkeys(dependencies))
        except READ_ERRORS:
            continue
    return tuple(ids), tuple(needs)


def dependency_graph(files, known=None):
    providers = {}
    requirements = {}
    unknown = []
    for path, info in files.items():
        needs = list(info.requirements)
        for key in info.provides:
            providers.setdefault(key, set()).add(path)
        release = (known or {}).get(path)
        if release:
            project = release.get("project_id")
            if project:
                providers.setdefault(("project", project), set()).add(path)
            if release.get("id"):
                providers.setdefault(("version", release["id"]), set()).add(path)
            for dep in release.get("dependencies", []):
                if dep.get("dependency_type") != "required":
                    continue
                if dep.get("project_id"):
                    needs.append({("project", dep["project_id"])})
                elif dep.get("version_id"):
                    needs.append({("version", dep["version_id"])})
        elif not info.provides:
            unknown.append(path)
        requirements[path] = needs
    return providers, requirements, unknown


def dependency_impact(files, selected, known=None):
    """Find newly broken direct and indirect dependencies, including shared providers."""
    enabled = {
        path: info
        for path, info in files.items()
        if not path.name.endswith(".disabled")
    }
    providers, requirements, unknown = dependency_graph(enabled, known)
    removed = set(selected).intersection(requirements)
    if not removed:
        return {}, []
    # Ignore pre-existing missing dependencies. A bundled copy or alias
    # supplied by another active file can still satisfy the requirement.
    sources = {
        path: [
            set().union(*(providers.get(key, ()) for key in group)) for group in needs
        ]
        for path, needs in requirements.items()
    }
    affected = {}
    while True:
        unavailable = removed | affected.keys()
        found = {}
        for path in sources.keys() - unavailable:
            lost = set().union(
                *(group for group in sources[path] if group and group <= unavailable)
            )
            if lost:
                found[path] = lost
        if not found:
            return affected, unknown
        affected.update(found)


def _text(value, limit=200):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _authors(value):
    if isinstance(value, dict):
        value = list(value)
    if isinstance(value, list):
        names = (_text(a.get("name") if isinstance(a, dict) else a) for a in value[:20])
        return ", ".join(filter(None, names))[:300]
    return _text(value)


def _icon(jar, name):
    if isinstance(name, dict):
        name = next(
            (name[key] for key in ("128", "64", "256") if key in name),
            next(iter(name.values()), ""),
        )
    if not isinstance(name, str) or name not in jar.NameToInfo:
        return b""
    if jar.getinfo(name).file_size > 1_000_000:
        return b""
    raw = jar.read(name)
    if (
        raw.startswith(b"\x89PNG\r\n\x1a\n")
        and len(raw) >= 24
        and all(0 < int.from_bytes(raw[i : i + 4], "big") <= 2048 for i in (16, 20))
    ):
        return raw
    return b""


def describe(path: Path, loader_type=None):
    stem = path.name.removesuffix(".disabled").removesuffix(".jar")
    try:
        with zipfile.ZipFile(path) as jar:
            info = manifest(jar, loader_type)
            if "quilt_loader" in info:
                loader = info["quilt_loader"]
                labels = loader.get("metadata", {})
            elif "mods" in info:
                loader = labels = info["mods"][0]
            else:
                loader = labels = info
            name = _text(labels.get("name") or labels.get("displayName"))
            version = _text(loader.get("version"))
            if version.startswith("$"):
                version = ""
            fallback = re.split(r"[-_](?=\d+\.)", stem, maxsplit=1)[0].replace("_", " ")
            provided, required = relations(jar, info, loader_type)
            rules = loader.get("depends")
            limits = ()
            if isinstance(rules, dict):
                limits = tuple(
                    (key, (value,) if isinstance(value, str) else tuple(value))
                    for key, value in rules.items()
                    if isinstance(value, (str, list)) and value != "*"
                )
            return ModInfo(
                name or fallback or stem,
                _authors(labels.get("authors") or labels.get("contributors")),
                version,
                _text(labels.get("description"), 2500),
                _icon(jar, labels.get("icon") or labels.get("logoFile") or "icon.png"),
                provides=provided,
                requirements=required,
                version_rules=limits,
            )
    except READ_ERRORS:
        return ModInfo(stem, broken=True)
