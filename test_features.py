import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core import insights, mods
from core.instance_manager import InstanceManager
from utils import i18n


class FeatureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(insights, "DATA_DIR", tmp.name))
        self.manager = InstanceManager(str(self.root / "profiles"))
        self.data = self.manager.create_instance("First", "1.21.1", "Fabric")
        self.mods = Path(self.data["path"], "mods")

    def pack(self, extra):
        archive = self.root / "test.mrpack"
        index = {
            "game": "minecraft",
            "formatVersion": 1,
            "dependencies": {"minecraft": "1.21.1", "fabric-loader": "0.16.0"},
            "files": [{"env": {"client": "unsupported"}}],
        }
        with ZipFile(archive, "w") as z:
            z.writestr("modrinth.index.json", json.dumps(index))
            z.writestr("overrides/config/a.txt", "old")
            z.writestr(extra, "new")
        return archive

    def test_import(self):
        path = self.pack("client-overrides/config/a.txt")
        mods.import_pack(self.manager, path, "Import", Mock())
        d = next(x for x in self.manager.get_all_instances() if x["name"] == "Import")
        self.assertEqual(d["loader_version"], "0.16.0")
        self.assertEqual(Path(d["path"], "config", "a.txt").read_text(), "new")
        with self.assertRaises(FileExistsError):
            mods.import_pack(self.manager, path, "Import", Mock())

    def test_reject_unsafe_pack(self):
        for bad in [
            "overrides/../evil",
            "overrides/C:/evil",
            "overrides/.mod-history/fake/after.json",
            "client-overrides/..\\evil",
        ]:
            with self.assertRaises(ValueError):
                mods.import_pack(self.manager, self.pack(bad), "Bad", Mock())
            self.assertFalse(Path(self.manager.directory, "Bad").exists())

    @staticmethod
    def jar(path, key):
        with ZipFile(path, "w") as z:
            z.writestr(
                "fabric.mod.json", json.dumps({"id": key, "depends": {"missing": "*"}})
            )

    def apply(self):
        self.jar(self.mods / "old.jar", "a")
        change = (
            "old.jar",
            {"filename": "new.jar", "url": "test", "hashes": {"sha512": "test"}},
        )
        with patch.object(
            mods, "download", side_effect=lambda _, path, h: self.jar(path, "a")
        ):
            mods.apply_mods(self.data, [change], mods.fingerprint(self.mods), Mock())

    def test_undo(self):
        self.apply()
        self.assertTrue((self.mods / "new.jar").is_file())
        mods.undo(self.data)
        self.assertEqual(mods.jars(self.data), [self.mods / "old.jar"])

    def test_undo_preserves_manual_changes(self):
        self.apply()
        self.jar(self.mods / "manual.jar", "b")
        with self.assertRaises(ValueError):
            mods.undo(self.data)
        self.assertTrue((self.mods / "manual.jar").exists())

    def test_diagnose(self):
        self.jar(self.mods / "a.jar", "example")
        self.jar(self.mods / "b.jar", "example")
        (self.mods / "broken.jar").touch()
        with patch.object(i18n, "language", "en"):
            text = insights.diagnose(self.data, "Caused by: example")
            for word in (
                "Duplicate",
                "a.jar",
                "b.jar",
                "missing",
                "broken.jar",
                "Caused by",
            ):
                self.assertIn(word, text)

    def test_share_only_selected(self):
        path = self.mods.parent / "options.txt"
        path.write_text("key_key.jump:key.keyboard.space\nmusic:1\n")
        insights.share(self.data, ["keys"], True)
        path.write_text("key_key.jump:key.keyboard.c\nmusic:0\n")
        insights.share(self.data, ["keys"])
        self.assertEqual(path.read_text(), "music:0\nkey_key.jump:key.keyboard.space\n")
        self.assertTrue(path.with_suffix(".before-share").exists())

    def test_compare(self):
        self.jar(self.mods / "first.jar", "mod")
        second = self.manager.create_instance("Second", "1.21", "Forge")
        self.assertIn("first.jar", insights.compare(self.data, second))

    def test_stats(self):
        with patch.object(insights.time, "monotonic", return_value=125):
            insights.stats(self.data, 5, 0)
        self.assertEqual(insights.stats(self.data)["seconds"], 120)
        self.assertEqual(insights.stats(self.data)["sessions"], 1)

    def test_smart_memory(self):
        with patch.object(
            insights.psutil,
            "virtual_memory",
            return_value=Mock(total=8 * 1024**3, available=2 * 1024**3),
        ):
            self.assertEqual(insights.memory(self.data), 1536)

    def test_migration(self):
        with (
            patch.object(
                mods.MinecraftRunner, "get_vanilla_versions", return_value=["1.21"]
            ),
            patch.object(mods, "compatible_releases", return_value=["1.21"]),
            patch.object(
                mods, "identify", return_value={self.mods / "local.jar": None}
            ),
        ):
            self.assertIn("local.jar", mods.migration(self.data, "1.21"))
            self.assertEqual(self.data["version"], "1.21.1")

    def test_match_manual(self):
        path = self.mods / "manual.jar"
        self.jar(path, "mod")
        with patch.object(mods, "api", return_value={mods.digest(path): {"id": "123"}}):
            self.assertEqual(mods.identify(self.data)[path]["id"], "123")
