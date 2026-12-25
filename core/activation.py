"""Plan a complete activation before changing the instance's mods directory."""

import re
from dataclasses import dataclass
from pathlib import Path

import requests

from core import mods
from core.mod_info import BUILTINS, dependency_graph, describe
from utils.i18n import tr


@dataclass
class Activation:
    paths: set[Path]
    downloads: list
    known: dict
    unknown: list
    before: dict


def closure(files, chosen, known):
    """Prefer active providers, then an already chosen alternative, then disabled ones."""
    providers, needs, unknown = dependency_graph(files, known)
    active = {p for p in files if not p.name.endswith(".disabled")}
    wanted = set(chosen)
    pending = list(wanted)
    missing = []
    while pending:
        path = pending.pop()
        for group in needs[path]:
            if group & BUILTINS:
                continue
            supply = set().union(*(providers.get(k, ()) for k in group))
            if not supply:
                missing.append((path, group))
                continue
            if supply & wanted & active:
                continue
            other = min(
                supply,
                key=lambda p: (p not in active, p not in wanted, p.name.casefold()),
            )
            if other in wanted:
                continue
            wanted.add(other)
            pending.append(other)
    return wanted, missing, [p for p in unknown if p in wanted]


def _numeric(value):
    return tuple(int(part) for part in value.split("."))


def _matches(version, rule):
    """Common Fabric numeric predicates. Leave other formats to the loader."""
    if "||" in rule:
        return any(_matches(version, v.strip()) for v in rule.split("||"))
    interval = re.fullmatch(r"([\[(])([\d.]*),\s*([\d.]*)([\])])", rule)
    if interval:
        left, low, high, right = interval.groups()
        return (
            not low or _matches(version, (">=" if left == "[" else ">") + low)
        ) and (not high or _matches(version, ("<=" if right == "]" else "<") + high))
    for expr in rule.split():
        match = re.fullmatch(r"(>=|<=|>|<|=|~|\^)?(\d+(?:\.\d+)*)(\.[xX*])?", expr)
        if not match:
            continue
        op, number, wildcard = match.groups()
        target = _numeric(number)
        if wildcard:
            ok = version[: len(target)] == target
        else:
            size = max(len(version), len(target))
            a = version + (0,) * (size - len(version))
            b = target + (0,) * (size - len(target))
            if op in ("~", "^"):
                prefix = (
                    min(2, len(target))
                    if op == "~"
                    else next((i + 1 for i, n in enumerate(target) if n), len(target))
                )
                ok = a >= b and a[:prefix] == b[:prefix]
            else:
                ok = {">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b}.get(
                    op, a == b
                )
        if not ok:
            return False
    return True


def matches(value, rules, game):
    numbers = re.findall(r"\d+(?:\.\d+)+", value)
    if not numbers or not rules:
        return True
    number = next((v for v in numbers if v != game), numbers[0])
    return any(
        _matches(_numeric(number), rule) for rule in rules if isinstance(rule, str)
    )


def lookup(files, known, check):
    if set(files) == set(known):
        return known
    try:
        return mods.identify_paths(list(files), check=check)
    except requests.RequestException:
        # Local JAR dependencies remain available without Modrinth.
        return {p: v for p, v in known.items() if p in files}


def _missing_versions(data, files, missing, check):
    """Resolve local IDs only by exact slug or an explicitly declared project.
    The downloaded JAR must still provide the ID before it can be committed.
    """
    choices = {}
    found = {}
    for path, group in missing:
        if any(isinstance(k, tuple) for k in group):
            continue  # Modrinth requirements are resolved by the normal resolver.
        candidates = []
        for key in sorted(group):
            check()
            if not re.fullmatch(r"[a-zA-Z0-9._-]+", key) or key in (".", ".."):
                continue
            slug = (
                "fabric-api"
                if key == "fabric"
                or (key.startswith("fabric-") and re.search(r"-v\d+$", key))
                else key
            )
            if slug not in choices:
                try:
                    choices[slug] = mods.versions(data, slug)
                except requests.HTTPError as exc:
                    if exc.response is None or exc.response.status_code != 404:
                        raise
                    choices[slug] = []
            rules = dict(files[path].version_rules).get(key)
            candidates = [
                v
                for v in choices[slug]
                if mods.supports(data, v)
                and (
                    slug != key or matches(v["version_number"], rules, data["version"])
                )
            ]
            if candidates:
                break
        if not candidates:
            owner = files[path].name
            if any(
                p == path and any(isinstance(k, tuple) for k in g) for p, g in missing
            ):
                continue
            raise ValueError(
                tr(
                    "Не знайдено сумісну залежність на Modrinth",
                    "No compatible dependency on Modrinth",
                )
                + f" • {owner} → "
                + " / ".join(sorted(group))
            )
        pid = candidates[0]["project_id"]
        allowed = {v["id"]: v for v in candidates if v["project_id"] == pid}
        if pid in found:
            allowed = {k: v for k, v in allowed.items() if k in found[pid]}
        if not allowed:
            raise ValueError(
                tr("Конфлікт версій залежності", "Dependency version conflict")
                + " • "
                + key
            )
        found[pid] = allowed
    return {pid: mods.latest(list(v.values())) for pid, v in found.items()}


def check_versions(data, files, known, wanted):
    """Block known conflicts, without changing an installed version on enable."""
    ids = {key: files[p] for p in wanted for key in files[p].provides[:1]}
    projects = {known[p]["project_id"]: p for p in wanted if known.get(p)}
    for path in wanted:
        info = files[path]
        for key, rules in info.version_rules:
            dep = ids.get(key)
            if dep and not matches(dep.version, rules, data["version"]):
                raise ValueError(
                    tr("Конфлікт версій", "Version conflict")
                    + f" • {info.name} → {dep.name} ({' / '.join(rules)})"
                )
        for spec in (known.get(path) or {}).get("dependencies", []):
            provider = projects.get(spec.get("project_id"))
            pin = spec.get("version_id")
            if (
                provider
                and spec["dependency_type"] == "incompatible"
                and (not pin or known[provider]["id"] == pin)
            ):
                raise ValueError(info.name + " × " + files[provider].name)
            if (
                provider
                and spec["dependency_type"] == "required"
                and pin
                and known[provider]["id"] != pin
            ):
                raise ValueError(
                    tr("Потрібна інша версія", "Different version required")
                    + f" • {info.name} → {files[provider].name}"
                )


def plan(data, files, chosen, known, check=lambda: None):
    check()
    known = lookup(files, known, check)
    wanted, missing, unknown = closure(files, chosen, known)
    check_versions(data, files, known, wanted)
    paths = {p for p in wanted if p.name.endswith(".disabled")}
    downloads = []
    if missing:
        extra = _missing_versions(data, files, missing, check)
        roots = {known[p]["project_id"]: known[p]["id"] for p in wanted if known.get(p)}
        cache = {v["id"]: v for v in known.values() if v}
        pins = {
            d.get("project_id"): d["version_id"]
            for p in wanted
            for d in (known.get(p) or {}).get("dependencies", [])
            if d.get("dependency_type") == "required" and d.get("version_id")
        }
        for pid, v in extra.items():
            roots.setdefault(pid, pins.get(pid) or v["id"])
            cache[v["id"]] = v
        resolved = mods._resolve_releases(
            data,
            known,
            roots,
            activating=True,
            selected_only=True,
            available=cache,
            check=check,
        )
        for path, version, _ in resolved:
            if path:
                paths.add(path)
            else:
                downloads.append(version)
        if not downloads:
            raise ValueError(
                tr(
                    "Не всі залежності вдалося розпізнати.",
                    "Could not identify all dependencies.",
                )
            )
    check()
    before = mods.fingerprint(Path(data["path"], "mods")) if downloads else {}
    return Activation(paths, downloads, known, unknown, before)


def install(data, files, plan, notify, check=lambda: None):
    """Commit newly downloaded and re-enabled files together in one undo entry."""
    changes = [(None, mods.primary_file(v)) for v in plan.downloads]

    def validate(stage):
        enabled = {
            p: info for p, info in files.items() if not p.name.endswith(".disabled")
        }
        releases = {p: v for p, v in plan.known.items() if p in enabled}
        chosen = set()
        for path in plan.paths:
            active = stage / path.name.removesuffix(".disabled")
            enabled[active] = files[path]
            releases[active] = plan.known.get(path)
            chosen.add(active)
        for version in plan.downloads:
            check()
            path = stage / mods.primary_file(version)["filename"]
            info = describe(path, data["loader_type"])
            if info.broken or not info.provides:
                raise ValueError(
                    tr("Невідомий формат мода", "Unrecognized mod format")
                    + " • "
                    + path.name
                )
            if any(
                other.provides and other.provides[0] == info.provides[0]
                for other in enabled.values()
            ):
                raise ValueError(
                    tr("Дублікат мода", "Duplicate mod") + " • " + info.name
                )
            enabled[path] = info
            releases[path] = version
            chosen.add(path)
        wanted, missing, _ = closure(enabled, chosen, releases)
        if missing:
            path, group = missing[0]
            raise ValueError(
                tr("Немає залежності", "Missing dependency")
                + f" • {enabled[path].name} → "
                + ", ".join(map(str, group))
            )
        check_versions(data, enabled, releases, wanted)

    mods.apply_mods(
        data,
        changes,
        plan.before,
        notify,
        kind="activate",
        check=check,
        enable=plan.paths,
        validate=validate,
    )
    return tr(
        f"Увімкнено модів • {len(plan.paths)}   Встановлено • {len(changes)}",
        f"Mods enabled • {len(plan.paths)}   Installed • {len(changes)}",
    )
