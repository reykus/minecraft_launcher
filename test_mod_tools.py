import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core import insights, isolation, mods
from core.instance_manager import InstanceManager


def release(project, number):
    return {
        "id": project + str(number),
        "version_number": str(number),
        "version_type": "release",
        "date_published": str(number),
        "project_id": project,
        "game_versions": ["1.21.1"],
        "loaders": ["fabric"],
        "dependencies": [],
        "files": [{"filename": f"{project}-{number}.jar", "primary": True}],
    }


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manager = InstanceManager(str(self.root))
        self.data = self.manager.create_instance("QA", "1.21.1", "Fabric")
        self.mods = Path(self.data["path"], "mods")

    def test_category_sort_page(self):
        with patch.object(mods, "api", return_value={"hits": []}) as api:
            mods.search(self.data, "sodium", "optimization", "downloads", 30)
            args = api.call_args.args[1]
            self.assertEqual(args["index"], "downloads")
            self.assertEqual(args["offset"], 30)
            for tag in (
                "versions:1.21.1",
                "categories:fabric",
                "categories:optimization",
            ):
                self.assertIn([tag], json.loads(args["facets"]))

    def test_exact_release_and_required_dependencies(self):
        first = release("a", 1)
        first["dependencies"] = [
            {"project_id": "b", "version_id": "b1", "dependency_type": "required"},
            {"project_id": "c", "dependency_type": "optional"},
        ]
        with patch.object(mods, "api", side_effect=[first, release("b", 1)]) as api:
            changes, _ = mods.plan(self.data, "a", "a1")
        self.assertEqual(
            [x.args[0] for x in api.call_args_list], ["/version/a1", "/version/b1"]
        )
        self.assertEqual(
            [file["filename"] for _, file in changes], ["a-1.jar", "b-1.jar"]
        )

    def test_wrong_version_rejected(self):
        with (
            patch.object(mods, "api", return_value=release("b", 2)),
            self.assertRaises(ValueError),
        ):
            mods.plan(self.data, "a", "b2")

    def test_toggle_roundtrip(self):
        path = self.mods / "test.jar"
        path.write_bytes(b"mod")
        disabled = mods.toggle(self.data, path.name)
        self.assertFalse(mods.jars(self.data))
        self.assertEqual(mods.mod_files(self.data)[0].name, "test.jar.disabled")
        self.assertEqual(mods.toggle(self.data, disabled), path.name)
        self.assertEqual(path.read_bytes(), b"mod")

    def test_update_check(self):
        path = self.mods / "test.jar"
        with (
            patch.object(mods, "identify", return_value={path: release("a", 1)}),
            patch.object(
                mods, "versions", return_value=[release("a", 2), release("a", 1)]
            ),
        ):
            self.assertEqual(mods.updates(self.data, Mock())[0][2]["id"], "a2")

    def test_rollback_after_failed_commit(self):
        path = self.mods / "original.jar"
        path.write_bytes(b"first")
        source = self.root / "stage"
        source.mkdir()
        (source / "changed.jar").write_bytes(b"second")
        with self.assertRaises(PermissionError):
            mods._switch(
                self.mods,
                source,
                mods.fingerprint(self.mods),
                mods.fingerprint(source),
                self.root / "backup",
                Mock(side_effect=PermissionError),
            )
        self.assertEqual(path.read_bytes(), b"first")
        self.assertFalse((self.mods / "changed.jar").exists())

    def test_pack_import_locked_directory(self):
        path = self.root / "example.mrpack"
        with ZipFile(path, "w") as archive:
            archive.writestr(
                "modrinth.index.json",
                json.dumps(
                    {
                        "game": "minecraft",
                        "formatVersion": 1,
                        "dependencies": {
                            "minecraft": "1.21.1",
                            "fabric-loader": "0.19.3",
                        },
                        "files": [],
                    }
                ),
            )
            archive.writestr("overrides/config/a.txt", "settings")
        with patch.object(mods, "move_path", side_effect=PermissionError):
            mods.import_pack(self.manager, path, "Copy", Mock())
        self.assertEqual((self.root / "Copy/config/a.txt").read_text(), "settings")
        self.assertEqual(len(self.manager.get_all_instances()), 2)

    def test_nested_library_not_a_duplicate(self):
        with ZipFile(self.mods / "a.jar", "w") as jar:
            jar.writestr(
                "fabric.mod.json",
                json.dumps({"id": "main", "jars": [{"file": "libs/example-1.0.jar"}]}),
            )
        with ZipFile(self.mods / "b.jar", "w") as jar:
            jar.writestr("fabric.mod.json", json.dumps({"id": "example"}))
        self.assertNotIn("example", insights.diagnose(self.data))


class IsolationTests(unittest.TestCase):
    def test_no_crash_only_one_run(self):
        probe = Mock(return_value=None)
        isolation.minimize(["a", "b"], {}, probe, lambda: False)
        probe.assert_called_once()

    def test_conflict_pair(self):
        def probe(group, _):
            return "crash" if {"a.jar", "b.jar"} <= group else None

        report = isolation.minimize(
            ["a.jar", "b.jar", "other.jar", "fourth.jar"], {}, probe, lambda: False
        )
        self.assertIn("a.jar", report)
        self.assertIn("b.jar", report)
        self.assertNotIn("other.jar", report)

    def test_dependency_closure(self):
        def probe(group, _):
            if "a" in group:
                self.assertIn("lib", group)
            return "crash" if "fault.jar" in group else None

        report = isolation.minimize(
            ["a", "lib", "fault.jar"], {"a": {"lib"}}, probe, lambda: False
        )
        self.assertIn("fault.jar", report)

    def test_stops_on_cancel(self):
        with self.assertRaises(InterruptedError):
            isolation.minimize(["a"], {}, Mock(), lambda: True)

    def test_world_not_copied(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp).resolve()
            (src / "saves").mkdir()
            (src / "config").mkdir()
            (src / "saves/world").touch()
            (src / "config/setting").touch()
            dest = src / "trial"
            dest.mkdir()
            isolation.copy_settings(src, dest)
            self.assertFalse((dest / "saves").exists())
            self.assertTrue((dest / "config/setting").exists())
