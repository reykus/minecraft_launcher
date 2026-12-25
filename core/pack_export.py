"""Portable client packs. Keep launcher state and personal game data local."""

import json
import os
import re
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from core import mods
from core.loaders import manager_for
from utils.i18n import tr

# Never walk the instance root wholesale, even when every option is selected.
PRIVATE = re.compile(
    r"token|secret|password|credential|authlib|account|api[-_]?key|fingerprint|session|servers\.dat|\.pem$|\.key$|\.log$|\.bak$",
    re.IGNORECASE,
)
LOADER_KEYS = {name: key for key, name in mods.LOADERS.items()}


def content(root, folders, disabled):
    if not set(folders) <= mods.PACK_DIRS:
        raise ValueError("Invalid export folders")
    for folder in sorted({"mods", *folders}):
        base = root / folder
        if not base.is_dir() or base.is_symlink() or base.resolve() != base:
            continue
        for parent, dirs, names in os.walk(base):
            here = Path(parent)
            dirs[:] = sorted(
                d
                for d in dirs
                if not d.startswith(".")
                and not PRIVATE.search(d)
                and not (here / d).is_symlink()
                and (here / d).resolve() == here / d
            )
            for name in sorted(names):
                path = here / name
                if (
                    name.startswith(".")
                    or path.is_symlink()
                    or not path.is_file()
                    or path.resolve() != path
                ):
                    continue
                if folder == "mods":
                    if not (
                        name.lower().endswith(".jar")
                        or (disabled and name.lower().endswith(".jar.disabled"))
                    ):
                        continue
                elif PRIVATE.search(name):
                    continue
                yield path


def modrinth_index(data):
    loader = data["loader_type"]
    dependencies = {"minecraft": data["version"]}
    if loader != "Vanilla":
        build = data.get("loader_version") or manager_for(
            loader
        ).get_latest_loader_version(data["version"])
        dependencies[LOADER_KEYS[loader]] = build
    return {
        "game": "minecraft",
        "formatVersion": 1,
        "versionId": uuid4().hex,
        "name": data["name"],
        "dependencies": dependencies,
        "files": [],
    }


def remote_file(path, relative, version):
    if not version:
        return None
    sha = mods.digest(path)
    for file in version["files"]:
        hashes = file["hashes"]
        url = file["url"]
        if hashes.get("sha512") != sha or not hashes.get("sha1"):
            continue
        if urlparse(url).hostname != "cdn.modrinth.com" or not url.startswith(
            "https://"
        ):
            continue
        return {
            "path": relative,
            "hashes": {"sha512": sha, "sha1": hashes["sha1"]},
            "downloads": [url],
            "fileSize": path.stat().st_size,
            "env": {"client": "required", "server": "unsupported"},
        }
    return None


def export_pack(
    data, filename, notify, *, folders=(), disabled=False, cancelled=lambda: False
):
    root = Path(data["path"]).resolve(strict=True)
    target = Path(filename).absolute()
    mrpack = target.suffix.lower() == ".mrpack"
    if not mrpack and target.suffix.lower() != ".zip":
        raise ValueError(tr("Виберіть ZIP або .mrpack", "Select ZIP or .mrpack"))
    if target.resolve().is_relative_to(root):
        raise ValueError(
            tr(
                "Збережіть архів поза папкою збірки.",
                "Save outside the instance folder.",
            )
        )

    def check():
        if cancelled():
            raise InterruptedError(tr("Експорт скасовано", "Export cancelled"))

    check()
    paths = list(content(root, folders, disabled))
    if sum(p.stat().st_size for p in paths) > mods.PACK_LIMIT:
        raise ValueError("Archive > 4 GiB")
    indexed = {}
    if mrpack:
        notify(tr("Зіставлення модів із Modrinth…", "Matching files on Modrinth…"))
        index = modrinth_index(data)
        # Only send hashes of the JARs selected for this export.
        indexed = mods.identify_paths(
            [
                p
                for p in paths
                if p.parent == root / "mods" and p.suffix.lower() == ".jar"
            ],
            check=check,
        )
        manifest = "modrinth.index.json"
    else:
        index = {
            "modern_mc_format": 1,
            "name": data["name"],
            "version": data["version"],
            "loader_type": data["loader_type"],
            "loader_version": data.get("loader_version", ""),
        }
        manifest = "instance.json"
    check()
    with tempfile.NamedTemporaryFile(
        dir=target.parent, suffix=".part", delete=False
    ) as temp:
        partial = Path(temp.name)
    try:
        with zipfile.ZipFile(
            partial, "w", zipfile.ZIP_DEFLATED, compresslevel=5
        ) as archive:
            for i, path in enumerate(paths, 1):
                check()
                relative = path.relative_to(root).as_posix()
                mods.pack_path(root, relative)
                notify(f"{i}/{len(paths)}   {path.name}")
                remote = remote_file(path, relative, indexed.get(path))
                if remote:
                    index["files"].append(remote)
                    continue
                entry = ("overrides/" if mrpack else "") + relative
                with (
                    path.open("rb") as src,
                    archive.open(
                        entry, "w", force_zip64=path.stat().st_size >= 2**31
                    ) as out,
                ):
                    while chunk := src.read(1024**2):
                        check()
                        out.write(chunk)
            archive.writestr(manifest, json.dumps(index, ensure_ascii=False, indent=2))
        check()
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target
