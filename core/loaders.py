"""Minecraft release compatibility for the supported mod loaders."""

import filecmp
import tempfile
import time
from functools import cached_property
from pathlib import Path
from xml.etree import ElementTree

import requests
from minecraft_launcher_lib import mod_loader
from minecraft_launcher_lib.mod_loader._fabric import Fabric
from minecraft_launcher_lib.mod_loader._neoforge import Neoforge

NEOFORGE = (
    "https://maven.neoforged.net/api/maven/versions/releases/net/neoforged/neoforge"
)
FORGE = "https://maven.minecraftforge.net/net/minecraftforge/forge/maven-metadata.xml"
GAME_LISTS = {
    "Fabric": "https://meta.fabricmc.net/v2/versions/game",
    "Quilt": "https://meta.quiltmc.org/v3/versions/game",
}


def retry_connection(operation, *args, **kwargs):
    """Retry a transient connection failure once for loader metadata/installation."""
    try:
        return operation(*args, **kwargs)
    except (requests.ConnectionError, requests.Timeout):
        time.sleep(1)
        return operation(*args, **kwargs)


def fetch(url):
    response = retry_connection(requests.get, url, timeout=(5, 12))
    response.raise_for_status()
    return response


def neo_release(build):
    # 21.1.42 -> 1.21.1, 26.1.2.42 -> 26.1.2, 26.3.0.4-beta -> 26.3
    parts = build.split("-", 1)[0].split(".")
    if (
        len(parts) not in (3, 4)
        or not all(p.isdigit() for p in parts)
        or parts[0] == "0"
    ):
        return None
    if len(parts) == 3:
        return "1." + ".".join(parts[:2]).removesuffix(".0")
    return ".".join(parts[:3]).removesuffix(".0")


class NeoVersions(Neoforge):
    """Keep the 8.0 installer but support the new four-part release numbers."""

    @cached_property
    def builds(self):
        result = {}
        for build in reversed(fetch(NEOFORGE).json()["versions"]):
            release = neo_release(build)
            if release:
                result.setdefault(release, []).append(build)
        return result

    def get_minecraft_versions(self, stable_only):
        return list(self.builds)

    def get_loader_versions(self, minecraft_version, stable_only):
        return [
            v
            for v in self.builds.get(minecraft_version, [])
            if not stable_only or "-" not in v
        ]


class StagedFabric(Fabric):
    """Keep the Java installer away from libraries locked by a running client."""

    def install(
        self, minecraft_version, minecraft_directory, callback, java, loader_version
    ):
        root = Path(minecraft_directory).resolve()
        target = self.get_installed_version(minecraft_version, loader_version)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            super().install(minecraft_version, tmp, callback, java, loader_version)
            stage = Path(tmp)
            profile = stage / "versions" / target / (target + ".json")
            if not profile.is_file() or not profile.resolve().is_relative_to(stage):
                raise ValueError(target)
            # Publish the profile last. The launcher library completes vanilla
            # inheritance and creates the client JAR after this method returns.
            for source in [*(stage / "libraries").rglob("*.jar"), profile]:
                dest = root / source.relative_to(stage)
                if not dest.resolve().is_relative_to(root) or source.is_symlink():
                    raise ValueError(source.name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.is_file() and filecmp.cmp(source, dest, shallow=False):
                    continue
                source.replace(dest)


def manager_for(name):
    if name == "Fabric":
        return mod_loader.ModLoader(StagedFabric())
    if name == "NeoForge":
        return mod_loader.ModLoader(NeoVersions())
    return mod_loader.get_mod_loader(name.lower())


def compatible_releases(name, releases):
    if name == "Vanilla":
        return releases
    if name == "Forge":
        metadata = ElementTree.fromstring(fetch(FORGE).content)
        supported = {
            v.text.split("-", 1)[0]
            for v in metadata.findall("./versioning/versions/version")
            if v.text
        }
    elif name in GAME_LISTS:
        supported = {
            entry["version"]
            for entry in fetch(GAME_LISTS[name]).json()
            if entry["stable"]
        }
    else:
        supported = set(manager_for(name).get_minecraft_versions(True))
    return [version for version in releases if version in supported]
