"""Verify Modrinth pack transactions against disposable, real MRPACK and JAR files."""

import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core import mods, pack_updates
from core.instance_manager import InstanceManager
from core.minecraft_runner import MinecraftRunner
from core.mod_info import MANIFESTS
from utils.settings import save_json


def jar(mod_id, version=1, loader="Fabric"):
    buffer = io.BytesIO()
    metadata = {"id": mod_id, "version": str(version)}
    if loader in ("Forge", "NeoForge"):
        info = f'[[mods]]\nmodId="{mod_id}"\nversion="{version}"'
    else:
        info = json.dumps({"quilt_loader": metadata} if loader == "Quilt" else metadata)
    with ZipFile(buffer, "w") as archive:
        archive.writestr(MANIFESTS[loader], info)
    return buffer.getvalue()


def release(
    root,
    number,
    files,
    *,
    game="1.21.1",
    loader="fabric-loader",
    build=None,
    downloads=None,
):
    path = root / f"version-{number}.mrpack"
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "modrinth.index.json",
            json.dumps(
                {
                    "game": "minecraft",
                    "formatVersion": 1,
                    "versionId": str(number),
                    "dependencies": {
                        "minecraft": game,
                        **({loader: build or f"0.16.{number}"} if loader else {}),
                    },
                    "files": downloads or [],
                }
            ),
        )
        for name, value in files.items():
            archive.writestr("overrides/" + name, value)
    return {
        "id": f"v{number}",
        "version_number": str(number),
        "version_type": "release",
        "project_id": "testpack",
        "date_published": f"2025-02-{number:02}T00:00:00Z",
        "game_versions": [game],
        "loaders": [mods.LOADERS.get(loader, "Vanilla").lower()],
        "files": [
            {
                "primary": True,
                "filename": path.name,
                "url": str(path),
                "hashes": {"sha512": mods.digest(path)},
            }
        ],
    }


def local_download(url, target, sha):
    if mods.digest(Path(url)) != sha:
        raise ValueError("SHA-512")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(url, target)


class PackTransactions(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.manager = InstanceManager(str(self.root / "library"))
        self.instance = self.root / "library" / "Pack"
        self.download = self.enterContext(
            patch.object(mods, "download", side_effect=local_download)
        )
        self.old = release(
            self.root,
            1,
            {
                "mods/a-1.jar": jar("a"),
                "mods/b.jar": jar("b"),
                "config/prefs.toml": "initial",
                "config/existing.json": "keep",
                "defaultconfigs/main.toml": "settings",
                "scripts/old/script.js": "script",
                "options.txt": "sound",
                "resourcepacks/custom.zip": "default",
            },
        )
        self.new = release(
            self.root,
            2,
            {
                "mods/a-2.jar": jar("a", 2),
                "mods/c.jar": jar("c"),
                "config/prefs.toml": "replacement",
                "config/existing.json": "replacement",
                "config/new.json": "new",
                "defaultconfigs/main.toml": "replacement",
                "options.txt": "new keys",
                "saves/MyWorld/level.dat": "pack",
                "resourcepacks/custom.zip": "new texture",
                "scripts/next/script.js": "new script",
            },
        )
        self.notify = Mock()

    @property
    def data(self):
        return self.manager.get_all_instances()[0]

    def put(self, name, content):
        p = self.instance / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        return p

    def state(self):
        return {
            p.relative_to(self.instance).as_posix(): p.read_bytes()
            for p in self.instance.rglob("*")
            if p.is_file() and ".pack-history" not in p.parts
        }

    def install(self):
        mods.install_pack(self.manager, self.old, "Pack", self.notify)

    def preview(self, version=None):
        plan = pack_updates.prepare(self.data, version or self.new, self.notify)
        self.addCleanup(plan.close)
        return plan

    def update(self, version=None):
        plan = self.preview(version)
        pack_updates.apply(plan, self.notify)
        plan.close()

    def undo(self):
        pack_updates.apply(pack_updates.prepare_rollback(self.data), self.notify)

    def test_first_launch_after_update_rollback_stays_offline(self):
        self.install()
        self.update(release(self.root, 3, {"mods/new.jar": jar("new")}, build="0.16.1"))
        with (
            patch("core.minecraft_runner.VERSIONS", self.root / "versions"),
            patch.object(MinecraftRunner, "is_version_installed", return_value=True),
            patch("core.minecraft_runner.JavaManager.resolve", return_value="java"),
            patch("minecraft_launcher_lib.mod_loader.ModLoader.install") as install,
        ):
            target = "fabric-loader-0.16.1-1.21.1"
            install.return_value = target
            MinecraftRunner.prepare(self.data, {"setStatus": self.notify})
            install.assert_called_once()
            profile = self.root / "versions" / target
            profile.mkdir(parents=True)
            save_json(
                profile / (target + ".json"), {"inheritsFrom": "1.21.1", "id": target}
            )
            self.undo()
            self.assertEqual(self.data.get("launch_version_id"), target)
            self.assertTrue(MinecraftRunner.ready(self.data))
            MinecraftRunner.prepare(self.data, {"setStatus": self.notify})
            install.assert_called_once()
            self.assertFalse(
                MinecraftRunner.ready(dict(self.data, loader_version="0.16.2"))
            )

    def test_rollback_does_not_reuse_different_build(self):
        self.install()
        self.update()
        save_json(
            self.instance / "instance.json",
            dict(self.data, launch_version_id="fabric-loader-0.16.2-1.21.1"),
        )
        self.undo()
        self.assertNotIn("launch_version_id", self.data)

    def test_existing_settings_world_manual_mod_and_disabled_mod(self):
        self.install()
        self.put("config/prefs.toml", b"custom")
        self.put("resourcepacks/custom.zip", b"edited")
        world = self.put("saves/MyWorld/level.dat", b"save")
        self.put("mods/local.jar", jar("local"))
        self.put("servers.dat", b"server")
        (self.instance / "mods/a-1.jar").rename(self.instance / "mods/a-1.jar.disabled")
        save_json(
            self.instance / "instance.json",
            dict(self.data, launch_version_id="old", ram=4096),
        )
        initial = self.state()
        self.update()
        self.assertNotIn("launch_version_id", self.data)
        self.assertEqual(self.data["ram"], 4096)
        self.assertTrue(pack_updates.can_rollback(self.data))
        current = self.state()
        for name in initial:
            if name not in (
                "mods/a-1.jar.disabled",
                "mods/b.jar",
                "scripts/old/script.js",
                "instance.json",
            ):
                self.assertEqual(initial[name], current[name], name)
        self.assertIn("mods/a-2.jar.disabled", current)
        self.assertIn("mods/c.jar", current)
        self.assertNotIn("mods/b.jar", current)
        self.assertNotIn("scripts/old/script.js", current)
        self.assertEqual(current["config/new.json"], b"new")
        world.write_bytes(b"progress")
        self.put("config/new.json", b"player settings")
        self.put("mods/other.jar", jar("extra"))
        self.download.reset_mock()
        self.undo()
        self.download.assert_not_called()
        restored = self.state()
        for name, value in initial.items():
            if name != "saves/MyWorld/level.dat":
                self.assertEqual(restored[name], value, name)
        self.assertEqual(world.read_bytes(), b"progress")
        self.assertEqual(restored["config/new.json"], b"player settings")
        self.assertIn("mods/other.jar", restored)
        self.assertFalse(pack_updates.can_rollback(self.data))

    def test_rollback_preserves_late_settings_but_rejects_late_jar(self):
        self.install()
        self.update()
        plan = pack_updates.prepare_rollback(self.data)
        path = self.put("config/new.json", b"helper setting")
        mod = self.instance / "mods/c.jar"
        original = mod.read_bytes()
        mod.write_bytes(b"changed")
        with self.assertRaisesRegex(pack_updates.StalePlan, "mods/c.jar"):
            pack_updates.apply(plan, self.notify)
        mod.write_bytes(original)
        pack_updates.apply(plan, self.notify)
        self.assertEqual(path.read_bytes(), b"helper setting")
        self.assertFalse(mod.exists())

    def test_manual_collision_by_identifier_and_modified_original(self):
        self.install()
        self.put("mods/a-1.jar", jar("a", 42))
        self.put("mods/my-c.jar.disabled", jar("c", 7))
        plan = self.preview()
        self.assertEqual(plan.conflicts, ["mods/a-2.jar", "mods/c.jar"])
        self.assertEqual(plan.preserved, ["mods/a-1.jar", "mods/my-c.jar.disabled"])
        pack_updates.apply(plan, self.notify)
        plan.close()
        self.assertEqual(
            {p.name for p in mods.mod_files(self.data)},
            {"a-1.jar", "my-c.jar.disabled"},
        )

    def test_loader_specific_updates_and_offline_rollback(self):
        for key, loader in [*mods.LOADERS.items(), (None, "Vanilla")]:
            with self.subTest(loader=loader):
                manager = InstanceManager(str(self.root / loader))
                content = {"resourcepacks/pack.zip": b"new"}
                if key:
                    content["mods/renamed.jar"] = jar("example", 2, loader)
                old = release(
                    self.root, 5, {"resourcepacks/pack.zip": b"old"}, loader=key
                )
                new = release(self.root, 6, content, loader=key)
                mods.install_pack(manager, old, "Test", self.notify)
                data = manager.get_all_instances()[0]
                directory = Path(data["path"])
                if key:
                    (directory / "mods" / "manual.jar").write_bytes(
                        jar("example", 1, loader)
                    )
                with patch.object(mods, "versions", return_value=[new, old]):
                    self.assertEqual(pack_updates.newer_versions(data), [new])
                plan = pack_updates.prepare(data, new, self.notify)
                try:
                    if key:
                        self.assertEqual(plan.conflicts, ["mods/renamed.jar"])
                    pack_updates.apply(plan, self.notify)
                finally:
                    plan.close()
                path = directory / "resourcepacks" / "pack.zip"
                self.assertEqual(path.read_bytes(), b"new")
                rollback = pack_updates.prepare_rollback(manager.get_all_instances()[0])
                pack_updates.apply(rollback, self.notify)
                self.assertEqual(path.read_bytes(), b"old")

    def test_two_updates_and_offline_rollback_chain(self):
        self.install()
        first = self.state()
        self.update()
        second = self.state()
        third = release(self.root, 3, {"mods/c.jar": jar("c", 3)}, game="1.21.4")
        self.update(third)
        self.assertEqual(self.data["version"], "1.21.4")
        self.undo()
        self.assertEqual(second, self.state())
        self.undo()
        self.assertEqual(first, self.state())

    def test_rollback_carries_recent_toggles_across_renamed_jars(self):
        self.install()
        self.update()
        folder = self.instance / "mods"
        (folder / "a-2.jar").rename(folder / "a-2.jar.disabled")
        (folder / "c.jar").rename(folder / "c.jar.disabled")
        save_json(self.instance / "instance.json", dict(self.data, ram=6144))
        with (
            patch.object(pack_updates, "save_json", side_effect=OSError("read only")),
            self.assertRaises(OSError),
        ):
            self.undo()
        self.assertTrue((folder / "a-2.jar.disabled").exists())
        self.undo()
        self.assertEqual(self.data["ram"], 6144)
        self.assertEqual(
            {p.name for p in mods.mod_files(self.data)}, {"a-1.jar.disabled", "b.jar"}
        )
        self.update()
        (folder / "a-2.jar.disabled").rename(folder / "a-2.jar")
        self.undo()
        self.assertTrue((folder / "a-1.jar").exists())

    def test_user_change_between_preview_and_commit(self):
        self.install()
        plan = self.preview()
        self.put("mods/new.jar", jar("new"))
        with self.assertRaises(ValueError):
            pack_updates.apply(plan, self.notify)
        plan.close()
        self.assertEqual(self.data["modrinth"]["version_id"], "v1")
        self.assertTrue((self.instance / "mods/new.jar").exists())

    def test_write_failure_restores_every_file_in_both_directions(self):
        self.install()

        def fail_profile(path, data):
            if path.name == "instance.json":
                raise OSError("read only")
            save_json(path, data)

        for undo in (False, True):
            initial = self.state()
            plan = pack_updates.prepare_rollback(self.data) if undo else self.preview()
            with (
                patch.object(pack_updates, "save_json", side_effect=fail_profile),
                self.assertRaises(OSError),
            ):
                pack_updates.apply(plan, self.notify)
            plan.close()
            self.assertEqual(initial, self.state())
            if not undo:
                self.update()
        self.undo()

    def test_cancel_corrupt_archive_and_wrong_loader_leave_instance_intact(self):
        self.install()
        initial = self.state()
        with self.assertRaises(InterruptedError):
            pack_updates.prepare(
                self.data, self.new, self.notify, Mock(side_effect=InterruptedError)
            )
        wrong = release(self.root, 3, {}, loader="quilt-loader")
        with self.assertRaises(ValueError):
            self.preview(wrong)
        Path(self.new["files"][0]["url"]).write_bytes(b"unfinished archive")
        with self.assertRaises(ValueError):
            self.preview()
        self.assertFalse(list(self.instance.glob(".pack-stage-*")))
        self.assertEqual(self.state(), initial)

    def test_refuse_downgrade_foreign_project_and_tampered_backup(self):
        self.install()
        for v in (self.old, dict(self.new, project_id="other")):
            with self.assertRaises(ValueError):
                self.preview(v)
        self.update()
        entry = self.instance / ".pack-history" / self.data["modrinth"]["receipt"]
        (entry / "before/mods/b.jar").write_bytes(b"bad")
        initial = self.state()
        with self.assertRaises(ValueError):
            self.undo()
        self.assertEqual(initial, self.state())
        save_json(
            entry / "changes.json",
            {"added": {}, "removed": {"saves/MyWorld/level.dat": "bad"}},
        )
        with self.assertRaises(ValueError):
            self.undo()

    def test_rollback_refuses_conflicting_local_replacement(self):
        self.install()
        self.update()
        p = self.put("mods/another-b.jar", jar("b", 22))
        with self.assertRaises(ValueError):
            self.undo()
        p.unlink()
        self.put("mods/c.jar", jar("custom", 45))
        with self.assertRaises(ValueError):
            self.undo()

    def test_offline_import_resolves_archive_and_filters_newer_versions(self):
        original = self.old["files"][0]
        mods.import_pack(self.manager, original["url"], "Pack", self.notify)
        self.download.assert_not_called()
        other = release(self.root, 3, {}, game="1.21.4")
        wrong = release(self.root, 4, {}, loader="neoforge")
        with patch.object(
            mods, "api", side_effect=[self.old, [other, self.new, self.old, wrong]]
        ) as api:
            self.assertEqual(pack_updates.newer_versions(self.data), [self.new, other])
            self.assertEqual(
                api.call_args_list[0].args[0],
                "/version_file/" + original["hashes"]["sha512"],
            )
        self.update()
        self.undo()
        self.assertNotIn("project_id", self.data["modrinth"])

    def test_link_legacy_installation_by_matching_sha(self):
        old = self.manager.create_instance("Pack", "1.21.1", "Fabric")
        self.put("mods/unmanaged.jar", jar("local"))
        with patch.object(
            mods,
            "api",
            side_effect=[{"project_type": "modpack", "id": "testpack"}, [self.old]],
        ):
            self.assertEqual(
                pack_updates.link_candidates(
                    old, "https://modrinth.com/modpack/testpack"
                ),
                [self.old],
            )
        with self.assertRaises(ValueError):
            pack_updates.link(old, self.old, self.notify)
        with ZipFile(self.old["files"][0]["url"]) as archive:
            self.put("mods/b.jar", archive.read("overrides/mods/b.jar"))
        pack_updates.link(old, self.old, self.notify)
        self.assertEqual(self.data["modrinth"]["version_id"], "v1")
        self.update()
        self.assertTrue((self.instance / "mods/unmanaged.jar").exists())
        self.assertFalse((self.instance / "mods/b.jar").exists())

    def test_reuse_unchanged_files_without_downloading_again(self):
        self.install()
        sha = mods.digest(self.instance / "mods/b.jar")
        new = release(
            self.root,
            2,
            {},
            downloads=[
                {
                    "path": "mods/reused.jar",
                    "hashes": {"sha512": sha},
                    "downloads": ["no-network"],
                }
            ],
        )
        self.download.reset_mock()
        self.update(new)
        self.download.assert_called_once()
        self.assertEqual(mods.digest(self.instance / "mods/reused.jar"), sha)
