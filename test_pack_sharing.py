import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core import isolation, mods
from core.instance_manager import InstanceManager
from core.pack_export import export_pack, modrinth_index
from utils import i18n


class PackSharing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manager = InstanceManager(str(self.root / "profiles"))
        self.data = self.manager.create_instance(
            "Моя збірка", "1.21.1", "Fabric", "0.19.3"
        )
        self.source = Path(self.data["path"])
        for item in [
            "mods/first.jar",
            "mods/second.jar.disabled",
            "config/local.json",
            "config/sodium-fingerprint.json",
            "logs/latest.log",
            "saves/world/level.dat",
            "options.txt",
            "servers.dat",
            "screenshots/personal.png",
            ".mod-history/old.jar",
        ]:
            p = self.source / item
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("test data", encoding="utf8")

    def test_zip_offline_roundtrip_and_privacy(self):
        self.data.update(launch_version_id="irrelevant", _java_path="private")
        with patch.object(mods, "api", side_effect=AssertionError("network")):
            path = export_pack(
                self.data, self.root / "copy.zip", Mock(), folders=["config"]
            )
            with ZipFile(path) as archive:
                self.assertEqual(
                    set(archive.namelist()),
                    {"instance.json", "mods/first.jar", "config/local.json"},
                )
                meta = json.loads(archive.read("instance.json"))
                self.assertNotIn("path", meta)
                self.assertNotIn("_java_path", meta)
                self.assertNotIn("launch_version_id", meta)
            name = mods.import_pack(self.manager, path, "Копія", Mock())
        clone = next(d for d in self.manager.get_all_instances() if d["name"] == name)
        self.assertEqual(clone["loader_version"], "0.19.3")
        self.assertEqual(clone["loader_type"], "Fabric")
        self.assertNotEqual(clone["path"], self.data["path"])
        self.assertEqual(
            Path(clone["path"], "mods", "first.jar").read_bytes(), b"test data"
        )

    def test_mrpack_reference_and_overrides(self):
        local = self.source / "mods" / "manual.jar"
        local.write_bytes(b"manual")
        recognized = self.source / "mods" / "first.jar"
        hashes = {"sha512": mods.digest(recognized), "sha1": "a" * 40}
        url = "https://cdn.modrinth.com/data/demo/first.jar"
        response = {hashes["sha512"]: {"files": [{"url": url, "hashes": hashes}]}}
        with patch.object(mods, "api", return_value=response):
            path = export_pack(
                self.data, self.root / "copy.mrpack", Mock(), disabled=True
            )
        with ZipFile(path) as archive:
            index = json.loads(archive.read("modrinth.index.json"))
            self.assertEqual(
                index["dependencies"],
                {"minecraft": "1.21.1", "fabric-loader": "0.19.3"},
            )
            self.assertEqual(index["name"], self.data["name"])
            self.assertEqual(index["files"][0]["downloads"], [url])
            self.assertEqual(index["files"][0]["hashes"], hashes)
            self.assertEqual(index["files"][0]["fileSize"], len(b"test data"))
            self.assertTrue(index["versionId"])
            self.assertEqual(
                set(archive.namelist()),
                {
                    "modrinth.index.json",
                    "overrides/mods/manual.jar",
                    "overrides/mods/second.jar.disabled",
                },
            )
        with patch.object(
            mods,
            "download",
            side_effect=lambda _, p, h: (
                p.parent.mkdir(exist_ok=True),
                p.write_bytes(recognized.read_bytes()),
            ),
        ):
            name = mods.import_pack(self.manager, path, "Copy", Mock())
        self.assertEqual(
            mods.fingerprint(Path(self.manager.directory, name, "mods")),
            mods.fingerprint(self.source / "mods"),
        )

    def test_loaders(self):
        for key, loader in mods.LOADERS.items():
            deps = modrinth_index({**self.data, "loader_type": loader})["dependencies"]
            self.assertEqual(deps[key], self.data["loader_version"])
        self.assertEqual(
            modrinth_index({**self.data, "loader_type": "Vanilla"})["dependencies"],
            {"minecraft": "1.21.1"},
        )

    def test_cancel_keeps_existing_file(self):
        dest = self.root / "old.zip"
        dest.write_bytes(b"old")
        cancelled = Mock(return_value=False)

        def stop(_):
            cancelled.return_value = True

        with self.assertRaises(InterruptedError):
            export_pack(self.data, dest, stop, cancelled=cancelled)
        self.assertEqual(dest.read_bytes(), b"old")
        self.assertEqual(list(self.root.glob("*.part")), [])

    def test_reject_in_place_and_private_folders(self):
        with self.assertRaises(ValueError):
            export_pack(self.data, self.source / "copy.zip", Mock())
        with self.assertRaises(ValueError):
            export_pack(self.data, self.root / "copy.zip", Mock(), folders=["saves"])

    def test_zip_traversal(self):
        path = self.root / "bad.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr(
                "instance.json", json.dumps({**self.data, "modern_mc_format": 1})
            )
            archive.writestr("mods/../../bad.jar", b"bad")
        with self.assertRaises(ValueError):
            mods.import_pack(self.manager, path, "Unsafe", Mock())
        self.assertFalse((Path(self.manager.directory) / "Unsafe").exists())


class MultiFailureTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(i18n, "language", "en"))

    def run_search(self, files, fail, dependencies=None):
        seen = set()

        def probe(group, n):
            self.assertNotIn(group, seen)
            self.assertEqual(n, len(seen) + 1)
            seen.add(group)
            return fail(group)

        return isolation.minimize(files, dependencies or {}, probe, lambda: False)

    def test_independent_failures(self):
        for count in (2, 3, 5):
            bad = [f"bad-{i}.jar" for i in range(count)]
            report = self.run_search(
                [*bad, "good.jar"],
                lambda group, bad=bad: next((f for f in bad if f in group), None),
            )
            self.assertEqual(report.count("Individual failure"), count)
            self.assertNotIn("good.jar", report)
            self.assertIn("Remaining set started", report)

    def test_identical_errors(self):
        report = self.run_search(
            ["a", "b", "c"], lambda g: "same" if {"a", "b"} & g else None
        )
        self.assertEqual(report.count("Individual failure"), 2)

    def test_two_conflicts_sharing_one_mod(self):
        report = self.run_search(
            ["a", "b", "c", "ok.jar"],
            lambda g: "conflict" if "a" in g and g & {"b", "c"} else None,
        )
        self.assertEqual(report.count("Conflict or joint failure"), 2)
        self.assertNotIn("ok.jar", report)

    def test_broken_with_shared_dependency(self):
        deps = {"a": {"shared"}, "b": {"shared"}, "other.jar": {"shared"}}
        report = self.run_search(
            [*deps, "shared"], lambda g: "issue" if g & {"a", "b"} else None, deps
        )
        self.assertEqual(report.count("Individual failure"), 2)
        self.assertNotIn("other.jar", report)
        self.assertIn("Dependencies: shared", report)

    def test_conflict_and_independent_failure(self):
        report = self.run_search(
            ["bad", "x", "y", "ok.jar"],
            lambda g: "bad" if "bad" in g else "joint" if {"x", "y"} <= g else None,
        )
        self.assertEqual(report.count("Individual failure"), 1)
        self.assertEqual(report.count("Conflict or joint failure"), 1)
        self.assertNotIn("ok.jar", report)

    def test_search_continues_past_24_launches(self):
        bad = [f"broken-{i}.jar" for i in range(16)]
        result = self.run_search(
            [*bad, "healthy.jar"], lambda g: "bad" if set(bad) & g else None
        )
        self.assertIn("Remaining set started", result)
        self.assertEqual(result.count("Individual failure"), len(bad))
        self.assertGreater(int(result.split("Launches: ")[1]), 24)
        self.assertNotIn("healthy.jar", result)

    def test_base_failure(self):
        report = self.run_search(["a", "b"], lambda g: "base failure")
        self.assertIn("even without mods", report)
        self.assertNotIn("Individual failure", report)
