import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core import mods
from test_mod_tools import release


def requires(project, version=None):
    return {"dependency_type": "required", "project_id": project, "version_id": version}


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / "mods"
        self.folder.mkdir()
        self.data = {
            "path": str(self.root),
            "version": "1.21.1",
            "loader_type": "Fabric",
        }
        self.active = self.folder / "a-1.jar"
        self.off = self.folder / "b-1.jar.disabled"
        self.other = self.folder / "manual.jar"
        for path in (self.active, self.off, self.other):
            path.write_bytes(path.name.encode())
        self.before = mods.fingerprint(self.folder)
        self.installed = {
            self.active: release("a", 1),
            self.off: release("b", 1),
            self.other: None,
        }
        self.targets = [
            (self.active.name, "a", "a1", "a2"),
            (self.off.name, "b", "b1", "b2"),
        ]
        self.builds = {p + "2": release(p, 2) for p in ("a", "b", "lib")}
        for key, v in self.builds.items():
            v["files"][0].update(url=key, hashes={"sha512": "test"})
        self.enterContext(
            patch.object(mods, "identify_paths", return_value=self.installed)
        )
        self.enterContext(
            patch.object(
                mods, "api", side_effect=lambda url: self.builds[url.split("/")[-1]]
            )
        )
        self.download = self.enterContext(
            patch.object(mods, "download", side_effect=self.write)
        )

    @staticmethod
    def write(url, path, sha):
        with ZipFile(path, "w") as archive:
            archive.writestr("mod.txt", url)

    def update(self, check=lambda: None):
        return mods.update_all(self.data, self.targets, Mock(), check)

    def unchanged(self):
        self.assertEqual(self.before, mods.fingerprint(self.folder))
        self.assertIsNone(mods.last_action(self.data))

    def test_enable_disable_mixed(self):
        names = [self.active.name, self.off.name, self.other.name]
        changed = mods.set_enabled(self.data, names, False)
        self.assertEqual(len(changed), 2)
        self.assertEqual(mods.jars(self.data), [])
        mods.set_enabled(self.data, changed.values(), True)
        self.unchanged()

    def test_partial_rename_is_rolled_back(self):
        move = mods.move_path

        def fail_second(path, dest):
            if path == self.other:
                raise PermissionError()
            move(path, dest)

        with (
            patch.object(mods, "move_path", side_effect=fail_second),
            self.assertRaises(PermissionError),
        ):
            mods.set_enabled(self.data, [self.active.name, self.other.name], False)
        self.unchanged()

    def test_preflight_invalid_files(self):
        for bad in ["missing.jar", "../something.jar", "save.dat"]:
            with self.assertRaises(ValueError):
                mods.remove_mods(self.data, [self.active.name, bad])
            self.unchanged()

    def test_remove_and_restore_both_states(self):
        mods.remove_mods(self.data, [self.active.name, self.off.name])
        self.assertEqual(mods.mod_files(self.data), [self.other])
        self.assertEqual(mods.last_action(self.data), "remove")
        mods.undo(self.data)
        self.unchanged()

    def test_update_plus_shared_dependency_is_one_undo(self):
        for pid in ("a2", "b2"):
            self.builds[pid]["dependencies"] = [requires("lib", "lib2")]
        self.update()
        self.assertEqual(self.download.call_count, 3)
        self.assertEqual(
            set(mods.fingerprint(self.folder)),
            {"a-2.jar", "b-2.jar.disabled", "lib-2.jar", "manual.jar"},
        )
        self.assertEqual(mods.last_action(self.data), "update_all")
        self.assertEqual(
            len(list((self.root / ".mod-history").glob("*/after.json"))), 1
        )
        mods.undo(self.data)
        self.unchanged()

    def test_selective_update_only_replaces_requested_mod_and_adds_missing_lib(self):
        self.builds["a2"]["dependencies"] = [requires("lib", "lib2")]
        mods.update_all(self.data, self.targets[:1], Mock(), selected_only=True)
        after = mods.fingerprint(self.folder)
        self.assertEqual(
            self.before.items() - after.items(),
            {(self.active.name, self.before[self.active.name])},
        )
        self.assertEqual(after.keys() - self.before.keys(), {"a-2.jar", "lib-2.jar"})
        self.assertEqual(mods.last_action(self.data), "update_selected")
        mods.undo(self.data)
        self.unchanged()

    def test_selective_update_cannot_overwrite_unselected_dependency(self):
        self.builds["a2"]["dependencies"] = [requires("lib", "lib2")]
        self.builds["lib2"]["dependencies"] = [requires("b", "b2")]
        with self.assertRaisesRegex(ValueError, "b-1.jar"):
            mods.update_all(self.data, self.targets[:1], Mock(), selected_only=True)
        self.download.assert_not_called()
        self.unchanged()

    def test_selective_update_keeps_disabled_state(self):
        mods.update_all(self.data, self.targets[1:], Mock(), selected_only=True)
        self.assertTrue((self.folder / "b-2.jar.disabled").exists())
        self.assertEqual(
            mods.fingerprint(self.folder)[self.active.name],
            self.before[self.active.name],
        )
        mods.undo(self.data)
        self.unchanged()

    def test_preview_follows_required_chain_including_new_libraries(self):
        self.installed[self.other] = release("c", 1)
        self.builds["c2"] = release("c", 2)
        self.builds["a2"]["dependencies"] = [
            requires("c"),
            requires("lib", "lib2"),
            {"dependency_type": "optional", "project_id": "b", "version_id": "b2"},
        ]
        self.builds["lib2"]["dependencies"] = [requires("c", "c2")]
        self.builds["c2"]["dependencies"] = [requires("a", "a2")]
        extra = mods.update_dependencies(
            self.data, self.installed, {"a": "a2"}, self.builds
        )
        self.assertEqual(
            [(p, v["id"]) for p, v in extra], [(None, "lib2"), (self.other, "c2")]
        )
        self.download.assert_not_called()
        self.unchanged()

    def test_shared_library_only_added_once_and_exact_release_applied(self):
        self.installed[self.other] = release("lib", 1)
        self.builds["a2"]["dependencies"] = [requires("lib")]
        self.builds["b2"]["dependencies"] = [requires("lib", "lib2")]
        extra = mods.update_dependencies(
            self.data, self.installed, {"a": "a2", "b": "b2"}, self.builds
        )
        self.assertEqual(extra, [(self.other, self.builds["lib2"])])
        self.unchanged()
        confirmed = self.targets + [(self.other.name, "lib", "lib1", extra[0][1]["id"])]
        mods.update_all(self.data, confirmed, Mock(), selected_only=True)
        self.assertEqual(
            set(mods.fingerprint(self.folder)),
            {"a-2.jar", "b-2.jar.disabled", "lib-2.jar"},
        )
        mods.undo(self.data)
        self.unchanged()

    def test_preview_excludes_installed_matching_dependency(self):
        self.installed[self.other] = release("lib", 2)
        self.builds["a2"]["dependencies"] = [requires("lib", "lib2")]
        self.assertEqual(
            mods.update_dependencies(
                self.data, self.installed, {"a": "a2"}, self.builds
            ),
            [],
        )
        self.unchanged()

    def test_preview_refuses_incompatible_dependency_and_preserves_files(self):
        self.installed[self.other] = release("lib", 1)
        self.builds["a2"]["dependencies"] = [requires("lib", "lib2")]
        self.builds["lib2"]["loaders"] = ["forge"]
        with self.assertRaises(ValueError):
            mods.update_dependencies(
                self.data, self.installed, {"a": "a2"}, self.builds
            )
        self.download.assert_not_called()
        self.unchanged()

    def test_dependency_only_used_by_disabled_mod_stays_off(self):
        self.builds["b2"]["dependencies"] = [requires("lib", "lib2")]
        self.update()
        self.assertTrue((self.folder / "lib-2.jar.disabled").exists())
        mods.undo(self.data)
        self.unchanged()

    def test_failed_second_download_leaves_no_changes(self):
        def download(url, path, sha):
            if url == "b2":
                raise OSError("network")
            self.write(url, path, sha)

        self.download.side_effect = download
        with self.assertRaises(OSError):
            self.update()
        self.unchanged()

    def test_cancel_before_commit(self):
        def cancel():
            if self.download.call_count == 2:
                raise InterruptedError()

        with self.assertRaises(InterruptedError):
            self.update(cancel)
        self.unchanged()

    def test_stale_results_rejected(self):
        self.installed[self.active] = release("a", 3)
        with self.assertRaises(ValueError):
            self.update()
        self.download.assert_not_called()
        self.unchanged()

    def test_conflicting_pins_rejected(self):
        self.builds["a2"]["dependencies"] = [requires("b", "b3")]
        with self.assertRaises(ValueError):
            self.update()
        self.unchanged()

    def test_update_list_respects_exact_dependency(self):
        a, b = self.builds["a2"], self.builds["b2"]
        a["dependencies"] = [requires("b", "b2")]
        with patch.object(mods, "versions", side_effect=[[a], [release("b", 3), b]]):
            result = mods.updates(self.data, Mock(), installed=self.installed)
        self.assertEqual([new["id"] for _, _, new in result], ["a2", "b2"])

    def test_local_selection_only_queries_requested_versions(self):
        with patch.object(
            mods, "versions", return_value=[self.builds["a2"]]
        ) as versions:
            result = mods.updates(
                self.data, Mock(), installed=self.installed, only={self.active}
            )
        self.assertEqual([path for path, _, _ in result], [self.active])
        versions.assert_called_once_with(self.data, "a")

    def test_unchanged_mod_prevents_incompatible_update(self):
        manual = release("c", 1)
        manual["dependencies"] = [requires("a", "a1")]
        self.installed[self.other] = manual
        with self.assertRaises(ValueError):
            self.update()
        self.unchanged()
