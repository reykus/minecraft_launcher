"""Offline checks for JAR labels and user actions in the mod library."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PySide6.QtCore import QEventLoop, Qt, QThreadPool, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core import insights, mods
from core.instance_manager import InstanceManager
from core.mod_info import ModInfo, dependency_impact, describe
from test_mod_tools import release
from ui.main_window import MainWindow
from ui.mod_browser import WITH_DEPENDENTS
from ui.mod_list import checkbox, targets
from utils import i18n, settings


def archive(path, filename, manifest):
    with ZipFile(path, "w") as jar:
        jar.writestr(
            filename, json.dumps(manifest) if isinstance(manifest, dict) else manifest
        )
    return path


class Labels(unittest.TestCase):
    def setUp(self):
        self.path = (
            Path(self.enterContext(tempfile.TemporaryDirectory())) / "local-1.0.jar"
        )

    def test_quilt_and_author_roles(self):
        archive(
            self.path,
            "quilt.mod.json",
            {
                "quilt_loader": {
                    "id": "test",
                    "version": "2",
                    "metadata": {
                        "name": "Test Mod",
                        "contributors": {"Anna": "Owner"},
                    },
                    "depends": [{"id": "lib"}],
                }
            },
        )
        info = describe(self.path)
        self.assertEqual(
            (info.name, info.author, info.version), ("Test Mod", "Anna", "2")
        )
        self.assertEqual(insights.metadata(self.path), (["test"], {"lib"}))

    def test_forge_formats(self):
        for name in ("mods.toml", "neoforge.mods.toml"):
            archive(
                self.path,
                "META-INF/" + name,
                """
                [[mods]]
                modId="test"
                displayName="Test"
                version="1.0"
                authors="Alex"
                [[dependencies.test]]
                modId="base"
                mandatory=true
            """,
            )
            info = describe(self.path)
            self.assertEqual(
                (info.name, info.author, info.version), ("Test", "Alex", "1.0")
            )
            self.assertEqual(insights.metadata(self.path), (["test"], {"base"}))

    def test_invalid_file_shows_fallback(self):
        self.path.write_bytes(b"bad")
        self.assertTrue(describe(self.path).broken)
        archive(self.path, "README", "no manifest")
        self.assertEqual(describe(self.path).name, "local")

    def test_multi_loader_uses_matching_manifest_and_embedded_ids(self):
        embedded = self.path.with_name("embedded.jar")
        archive(
            embedded,
            "fabric.mod.json",
            {"id": "actual_id", "provides": ["aliased"], "depends": {"extra": "*"}},
        )
        with ZipFile(self.path, "w") as jar:
            jar.writestr(
                "fabric.mod.json",
                json.dumps(
                    {
                        "id": "main",
                        "jars": [{"file": "libs/anything-1.0.jar"}],
                    }
                ),
            )
            jar.writestr("libs/anything-1.0.jar", embedded.read_bytes())
            jar.writestr(
                "META-INF/neoforge.mods.toml",
                """
                [[mods]]
                modId="main"
                [[dependencies.main]]
                modId="neo_library"
            """,
            )
        self.assertEqual(
            describe(self.path, "Fabric").provides, ("main", "actual_id", "aliased")
        )
        self.assertEqual(describe(self.path, "Fabric").requirements, ({"extra"},))
        self.assertEqual(
            insights.metadata(self.path, "NeoForge"), (["main"], {"neo_library"})
        )

    def test_forge_jarjar_supplies_a_dependency(self):
        embedded = self.path.with_name("library.jar")
        archive(embedded, "META-INF/mods.toml", '[[mods]]\nmodId="bundled_lib"')
        with ZipFile(self.path, "w") as jar:
            jar.writestr("META-INF/mods.toml", '[[mods]]\nmodId="main"')
            jar.writestr(
                "META-INF/jarjar/metadata.json",
                json.dumps({"jars": [{"path": "META-INF/jarjar/library.jar"}]}),
            )
            jar.writestr("META-INF/jarjar/library.jar", embedded.read_bytes())
        self.assertEqual(describe(self.path, "Forge").provides, ("main", "bundled_lib"))

    def test_only_required_client_dependencies_for_forge_and_neoforge(self):
        for file, required in [
            ("mods.toml", "mandatory=true"),
            ("neoforge.mods.toml", 'type="required"'),
        ]:
            archive(
                self.path,
                "META-INF/" + file,
                f"""
                [[mods]]
                modId="test"
                [[mods]]
                modId="other"
                [[dependencies.other]]
                modId="base"
                {required}
                side="CLIENT"
                [[dependencies.test]]
                modId="optional"
                mandatory=false
                type="optional"
                [[dependencies.test]]
                modId="dedicated"
                {required}
                side="SERVER"
            """,
            )
            info = describe(self.path)
            self.assertEqual(info.provides, ("test", "other"))
            self.assertEqual(info.requirements, ({"base"},))

    def test_quilt_alternatives_and_fabric_alias(self):
        other = self.path.with_name("other.jar")
        base = self.path.with_name("base.jar")
        archive(
            self.path,
            "quilt.mod.json",
            {
                "quilt_loader": {
                    "id": "test",
                    "depends": [
                        [{"id": "alias"}, {"id": "other"}],
                        {"id": "extra", "optional": True},
                    ],
                }
            },
        )
        archive(other, "fabric.mod.json", {"id": "other"})
        archive(base, "fabric.mod.json", {"id": "base", "provides": ["alias", "extra"]})
        files = {path: describe(path) for path in (self.path, base, other)}
        self.assertEqual(dependency_impact(files, {base}), ({}, []))
        self.assertEqual(
            dependency_impact(files, {base, other}), ({self.path: {base, other}}, [])
        )

    def test_indirect_loss_ignores_disabled_and_already_missing(self):
        base, middle, app, off, unrelated = map(
            Path, ("lib.jar", "mid.jar", "app.jar", "off.jar.disabled", "extra.jar")
        )
        files = {
            base: ModInfo("Lib", provides=("base",)),
            middle: ModInfo("Middle", provides=("mid",), requirements=({"base"},)),
            app: ModInfo("App", provides=("app",), requirements=({"mid"},)),
            off: ModInfo("Off", provides=("off",), requirements=({"base"},)),
            unrelated: ModInfo(
                "Extra", provides=("extra",), requirements=({"absent"},)
            ),
        }
        self.assertEqual(
            dependency_impact(files, {base}), ({middle: {base}, app: {middle}}, [])
        )
        self.assertEqual(
            dependency_impact(files, {base, middle}), ({app: {middle}}, [])
        )
        self.assertEqual(dependency_impact(files, {base, middle, app}), ({}, []))
        self.assertEqual(dependency_impact(files, {off}), ({}, []))

    def test_modrinth_dependency_with_version_only(self):
        lib, client = Path("lib.jar"), Path("client.jar")
        known = {
            lib: {"id": "exact"},
            client: {
                "dependencies": [{"dependency_type": "required", "version_id": "exact"}]
            },
        }
        files = {path: ModInfo(path.stem) for path in known}
        self.assertEqual(dependency_impact(files, {lib}, known), ({client: {lib}}, []))

    def test_recognized_modrinth_files_and_incomplete_scan(self):
        paths = list(map(Path, ("lib.jar", "app.jar", "broken.jar")))
        lib, app, broken = paths
        files = {p: ModInfo(p.stem) for p in paths}
        known = {
            lib: {"project_id": "P"},
            app: {
                "project_id": "Q",
                "dependencies": [{"dependency_type": "required", "project_id": "P"}],
            },
        }
        self.assertEqual(
            dependency_impact(files, {lib}, known), ({app: {lib}}, [broken])
        )


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.name != "nt" and not os.getenv("DISPLAY"):
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch(
                "core.activation.lookup", side_effect=lambda files, known, check: known
            )
        )
        self.enterContext(
            patch.object(settings, "CONFIG_PATH", str(root / "config.json"))
        )
        self.enterContext(patch.object(i18n, "language", "en"))
        folder = str(root / "instances")
        settings.ConfigManager().update(instances_dir=folder, language="en")
        self.data = InstanceManager(folder).create_instance("Test", "1.21.1", "Fabric")
        self.mods = Path(self.data["path"], "mods")
        self.file = archive(
            self.mods / "engine.jar",
            "fabric.mod.json",
            {
                "id": "engine",
                "name": "Fast Render",
                "version": "2.1",
                "authors": [{"name": "Team"}],
            },
        )
        archive(
            self.mods / "other.jar.disabled",
            "fabric.mod.json",
            {"id": "other", "name": "Other"},
        )
        self.window = MainWindow()
        self.window.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.window.show()
        self.window.tabs.setCurrentIndex(1)
        self.browser = self.window.browser
        self.view = self.browser.list
        self.addCleanup(self.close)
        self.scan_done()

    def scan_done(self):
        self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
        self.app.processEvents()
        self.app.processEvents()

    def wait(self):
        while self.browser.task:
            loop = QEventLoop()
            current = self.browser.task
            current.finished.connect(loop.quit)
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
            self.assertIsNot(current, self.browser.task)
        self.assertIsNone(self.browser.task)
        self.app.processEvents()

    def close(self):
        self.wait()
        self.scan_done()
        self.window.close()
        self.window.deleteLater()

    def test_search_filter_and_density(self):
        b = self.browser
        self.assertEqual(self.view.count(), 2)
        for query in (" team ", "FAST", "engine.jar", "2.1"):
            b.query.setText(query)
            self.assertEqual(self.view.count(), 1)
        b.state.setCurrentIndex(2)
        self.assertEqual(self.view.count(), 0)
        self.assertEqual(b.stack.currentIndex(), 1)
        b.query.clear()
        self.assertEqual(self.view.count(), 1)
        b.density.click()
        self.assertTrue(self.view.compact)
        self.assertTrue(settings.ConfigManager().get("compact_mods"))

    def test_toggle_by_mouse_and_keyboard(self):
        item = self.view.item(0)
        action, _ = targets(self.view.visualItemRect(item), item.data(Qt.UserRole))
        QTest.mouseClick(self.view.viewport(), Qt.LeftButton, pos=action.center())
        self.wait()
        self.assertTrue(self.browser.current().disabled)
        self.assertFalse(self.file.exists())
        QTest.keyClick(self.view, Qt.Key_Space)
        self.wait()
        self.assertTrue(self.file.exists())

    def test_catalog_distinguishes_installed_mod(self):
        b = self.browser
        b.query.setText("Team")
        hit = {
            "title": "Fast Render",
            "author": "Team",
            "description": "Test",
            "downloads": 100,
            "project_id": "pid",
        }
        with (
            patch.object(mods, "search", return_value=[hit]),
            patch.object(
                mods, "identify", return_value={self.file: {"project_id": "pid"}}
            ),
        ):
            b.sections["catalog"].click()
            self.wait()
        self.assertEqual(self.view.item(0).data(Qt.UserRole).path, self.file)
        b.sections["local"].click()
        self.assertEqual(b.query.text(), "Team")
        self.assertEqual(self.view.count(), 1)

    def test_update_uses_displayed_release(self):
        b = self.browser
        old = {"project_id": "pid", "version_number": "2.1"}
        new = {"id": "specific", "version_number": "2.2"}
        with (
            patch.object(mods, "identify_paths", return_value={self.file: old}),
            patch.object(mods, "updates", return_value=[(self.file, old, new)]),
        ):
            b.update_btn.click()
            self.wait()
        self.view.setCurrentRow(0)
        with patch.object(b, "update_batch") as update:
            b.primary()
            update.assert_called_once_with([b.current()], selected_only=True)
            entry = update.call_args.args[0][0]
            self.assertEqual((entry.project, entry.update_id), ("pid", "specific"))

    def test_manual_upgrade_uses_selected_version_with_dependency_check(self):
        b = self.browser
        self.view.setCurrentRow(0)
        old = release("engine", 1)
        upgrade = release("engine", 2)
        upgrade["dependencies"] = [
            {"dependency_type": "required", "project_id": "lib", "version_id": "lib2"}
        ]
        with (
            patch.object(mods, "identify", return_value={self.file: old}),
            patch.object(mods, "versions", return_value=[upgrade]),
            patch(
                "ui.mod_browser.QInputDialog.getItem",
                side_effect=lambda *args: (args[3][0], True),
            ),
            patch.object(b, "update_batch") as update,
        ):
            b.choose_version()
            self.wait()
        self.assertTrue(update.call_args.kwargs["selected_only"])
        self.assertEqual(update.call_args.args[0][0].update_id, "engine2")
        self.assertEqual(b.available["engine2"], upgrade)

    def test_late_scan_cannot_replace_another_instance(self):
        b = self.browser
        before = b.files
        b.scanned(b.revision - 1, ([], {}))
        self.assertIs(b.files, before)

    def test_select_and_apply_to_mixed_group(self):
        b = self.browser
        for i in range(2):
            rect = self.view.visualItemRect(self.view.item(i))
            QTest.mouseClick(
                self.view.viewport(), Qt.LeftButton, pos=checkbox(rect).center()
            )
        self.assertEqual(len(b.selected()), 2)
        b.enable_btn.click()
        self.wait()
        self.assertEqual(len(mods.jars(self.data)), 2)
        self.assertEqual(len(b.selected()), 2)
        self.assertFalse(b.enable_btn.isEnabled())
        b.disable_btn.click()
        self.wait()
        self.assertEqual(len(mods.jars(self.data)), 0)
        QTest.keyClick(self.view, Qt.Key_Escape)
        self.assertEqual(b.selected(), [])

    def test_enable_together_from_row_includes_hidden_disabled_library(self):
        b = self.browser
        archive(
            self.mods / "client.jar.disabled",
            "fabric.mod.json",
            {"id": "client", "name": "Cars", "depends": {"other": "*"}},
        )
        b.refresh()
        self.scan_done()
        b.query.setText("Cars")
        self.view.setCurrentRow(0)
        before = mods.fingerprint(self.mods)
        with patch.object(b, "confirm_batch", return_value=False) as confirm:
            b.primary()
            self.wait()
        self.assertIn("Other", confirm.call_args.args[2])
        self.assertEqual(confirm.call_args.args[3], "Enable together")
        self.assertEqual(mods.fingerprint(self.mods), before)
        with patch.object(b, "confirm_batch", return_value=True):
            b.primary()
            self.wait()
        self.assertEqual(len(mods.jars(self.data)), 3)

    def test_install_missing_library_and_undo_activation(self):
        b = self.browser
        archive(
            self.mods / "client.jar.disabled",
            "fabric.mod.json",
            {"id": "client", "name": "Cars", "depends": {"missing": "*"}},
        )
        b.refresh()
        self.scan_done()
        b.query.setText("Cars")
        b.all_btn.click()
        before = mods.fingerprint(self.mods)
        version = release("missing", 2)
        version["files"][0].update(url="file", hashes={"sha512": "sha"})
        with (
            patch.object(mods, "versions", return_value=[version]),
            patch.object(
                mods,
                "download",
                side_effect=lambda u, p, h: archive(
                    p, "fabric.mod.json", {"id": "missing"}
                ),
            ),
            patch.object(b, "confirm_batch", return_value=True) as confirm,
        ):
            b.enable_btn.click()
            self.wait()
            self.scan_done()
        self.assertEqual(confirm.call_args.args[3], "Install and enable")
        self.assertIn("missing-2.jar", confirm.call_args.args[2])
        self.assertTrue((self.mods / "missing-2.jar").exists())
        self.assertTrue((self.mods / "client.jar").exists())
        with patch.object(b, "confirm", return_value=True):
            b.undo_btn.click()
            self.wait()
        self.assertEqual(before, mods.fingerprint(self.mods))

    def test_remove_filtered_group_and_restore(self):
        b = self.browser
        initial = mods.fingerprint(self.mods)
        b.query.setText("Team")
        b.all_btn.click()
        self.assertEqual(len(b.selected()), 1)
        with patch.object(b, "confirm_batch", return_value=False):
            QTest.keyClick(self.view, Qt.Key_Delete)
        self.assertEqual(initial, mods.fingerprint(self.mods))
        b.query.clear()
        self.assertFalse(b.selected())
        QTest.keyClick(self.view, Qt.Key_A, Qt.ControlModifier)
        with patch.object(b, "confirm_batch", return_value=True):
            b.delete_btn.click()
            self.wait()
        self.assertEqual(mods.mod_files(self.data), [])
        self.assertTrue(b.undo_btn.isEnabled())
        with patch.object(b, "confirm", return_value=True):
            b.undo_btn.click()
            self.wait()
        self.assertEqual(initial, mods.fingerprint(self.mods))

    def test_disable_and_delete_check_dependents_even_if_hidden(self):
        b = self.browser
        archive(
            self.mods / "client.jar",
            "fabric.mod.json",
            {"id": "client", "name": "Physics", "depends": {"engine": "*"}},
        )
        b.refresh()
        self.scan_done()
        b.query.setText("Fast")
        b.all_btn.click()
        before = mods.fingerprint(self.mods)
        for btn, action in [
            (b.disable_btn, "Disable together"),
            (b.delete_btn, "Remove together"),
        ]:
            with patch.object(b, "confirm_batch", return_value=False) as confirm:
                btn.click()
            self.assertIn("Physics  →  Fast Render", confirm.call_args.args[2])
            self.assertEqual(confirm.call_args.args[3], "Selected only   ·   1")
            self.assertEqual(confirm.call_args.kwargs["together"], action + "   ·   2")
            self.assertEqual(before, mods.fingerprint(self.mods))
        with patch.object(b, "confirm_batch", return_value=True):
            b.disable_btn.click()
            self.wait()
        self.assertEqual([p.name for p in mods.jars(self.data)], ["client.jar"])

    def test_external_change_requires_rescan_before_disabling(self):
        b = self.browser
        b.all_btn.click()
        archive(
            self.mods / "added.jar",
            "fabric.mod.json",
            {"id": "added", "depends": {"engine": "*"}},
        )
        b.disable_btn.click()
        self.scan_done()
        self.assertTrue(self.file.exists())
        self.assertEqual(len(b.files), 3)

    def test_group_disables_only_affected_active_mods_through_filter(self):
        b = self.browser
        for key, needs in [
            ("physics", "engine"),
            ("cars", "physics"),
            ("decor", "minecraft"),
        ]:
            archive(
                self.mods / f"{key}.jar",
                "fabric.mod.json",
                {"id": key, "depends": {needs: "*"}},
            )
        b.refresh()
        self.scan_done()
        b.query.setText("Fast")
        self.view.setCurrentRow(0)
        with patch.object(b, "confirm_batch", return_value=WITH_DEPENDENTS) as confirm:
            b.primary()
            self.wait()
        self.assertIn("3", confirm.call_args.kwargs["together"])
        self.assertEqual([p.name for p in mods.jars(self.data)], ["decor.jar"])
        self.assertEqual(len(mods.mod_files(self.data)), 5)

    def test_remove_together_is_a_single_undo(self):
        b = self.browser
        archive(
            self.mods / "client.jar",
            "fabric.mod.json",
            {"id": "client", "depends": {"engine": "*"}},
        )
        b.refresh()
        self.scan_done()
        before = mods.fingerprint(self.mods)
        b.query.setText("Fast")
        b.all_btn.click()
        with patch.object(b, "confirm_batch", return_value=WITH_DEPENDENTS):
            QTest.keyClick(self.view, Qt.Key_Delete)
            self.wait()
        self.assertEqual(set(mods.fingerprint(self.mods)), {"other.jar.disabled"})
        with patch.object(b, "confirm", return_value=True):
            b.undo_btn.click()
            self.wait()
        self.assertEqual(mods.fingerprint(self.mods), before)
        self.assertIsNone(mods.last_action(self.data))

    def test_changes_during_removal_prompt_abort_the_batch(self):
        b = self.browser
        b.all_btn.click()

        def altered(*_, **kwargs):
            archive(self.mods / "extra.jar", "fabric.mod.json", {"id": "extra"})
            return WITH_DEPENDENTS

        with patch.object(b, "confirm_batch", side_effect=altered):
            b.delete_btn.click()
        self.scan_done()
        self.assertIsNone(b.task)
        self.assertEqual(len(b.files), 3)

    def test_add_dependency_from_filtered_updates_and_cancel_before_download(self):
        b = self.browser
        lib = archive(
            self.mods / "lib.jar", "fabric.mod.json", {"id": "lib", "name": "Library"}
        )
        b.refresh()
        self.scan_done()
        before = mods.fingerprint(self.mods)
        installed = {self.file: release("engine", 1), lib: release("lib", 1)}
        new = release("engine", 2)
        new["dependencies"] = [
            {"dependency_type": "required", "project_id": "lib", "version_id": "lib2"}
        ]
        self.enterContext(patch.object(mods, "identify_paths", return_value=installed))
        self.enterContext(
            patch.object(
                mods,
                "updates",
                return_value=[
                    (self.file, installed[self.file], new),
                    (lib, installed[lib], release("lib", 3)),
                ],
            )
        )
        self.enterContext(patch.object(mods, "api", return_value=release("lib", 2)))
        b.update_btn.click()
        self.wait()
        b.query.setText("Fast")
        b.all_btn.click()
        with patch.object(b, "confirm_batch", return_value=False):
            b.update_selected_btn.click()
            self.wait()
        self.assertEqual([e.path for e in b.selected()], [self.file])
        self.assertEqual(b.query.text(), "Fast")
        with patch.object(b, "confirm_batch", side_effect=[True, False]) as confirm:
            b.update_selected_btn.click()
            self.wait()
        self.assertIn("Add to selection", confirm.call_args_list[0].args[3])
        self.assertEqual(
            {e.path: e.update_id for e in b.selected()},
            {self.file: "engine2", lib: "lib2"},
        )
        self.assertEqual(b.query.text(), "")
        self.assertEqual(before, mods.fingerprint(self.mods))

    def fake_updates(self):
        b = self.browser
        installs = {
            e.path: {"project_id": str(i), "id": f"old{i}", "version_number": "1"}
            for i, e in enumerate(b.files)
        }
        changes = [
            (path, v, {"id": "new" + v["project_id"], "version_number": "2"})
            for path, v in installs.items()
        ]
        self.enterContext(patch.object(mods, "identify_paths", return_value=installs))
        return self.enterContext(patch.object(mods, "updates", return_value=changes))

    def test_selected_from_library_skips_mods_without_updates(self):
        b = self.browser
        find = self.fake_updates()
        find.return_value = find.return_value[:1]
        b.all_btn.click()
        self.assertTrue(b.local_update_btn.isVisible())
        with patch.object(b, "confirm_batch", return_value=False) as confirm:
            b.local_update_btn.click()
            self.wait()
        self.assertEqual(find.call_args.kwargs["only"], {e.path for e in b.files})
        self.assertEqual(confirm.call_args.args[2][-2:], ["No updates found", "Other"])
        self.assertEqual(len(b.selected()), 2)

    def test_disabled_update_row_does_not_enable_the_mod(self):
        b = self.browser
        self.fake_updates()
        b.update_btn.click()
        self.wait()
        self.view.setCurrentRow(1)
        self.assertEqual(b.current().action(), "Update")
        with patch.object(b, "update_batch") as update:
            b.primary()
            update.assert_called_once_with([b.current()], selected_only=True)
        self.assertTrue(b.current().path.exists())

    def test_only_checked_update_is_passed_to_installer(self):
        b = self.browser
        self.fake_updates()
        b.update_btn.click()
        self.wait()
        rect = self.view.visualItemRect(self.view.item(0))
        QTest.mouseClick(
            self.view.viewport(), Qt.LeftButton, pos=checkbox(rect).center()
        )
        self.assertTrue(b.update_selected_btn.isVisible())
        self.assertFalse(b.update_all_btn.isVisible())
        with (
            patch.object(b, "confirm_batch", return_value=True),
            patch.object(mods, "update_all", return_value="Done") as update,
            patch.object(b, "check_updates") as recheck,
        ):
            b.update_selected_btn.click()
            self.wait()
        self.assertEqual(
            update.call_args.args[1], [("engine.jar", "0", "old0", "new0")]
        )
        self.assertTrue(update.call_args.kwargs["selected_only"])
        recheck.assert_called_once_with(completed="Done")

    def test_batch_uses_all_results_even_with_filter(self):
        b = self.browser
        self.fake_updates()
        b.update_btn.click()
        self.wait()
        b.query.setText("Team")
        self.assertEqual(self.view.count(), 1)
        with (
            patch.object(b, "confirm_batch", return_value=False),
            patch.object(mods, "update_all") as update,
        ):
            b.update_all_btn.click()
            update.assert_not_called()
        with (
            patch.object(b, "confirm_batch", return_value=True),
            patch.object(mods, "update_all", return_value="Done") as update,
        ):
            b.update_all_btn.click()
            self.wait()
            self.assertEqual(len(update.call_args.args[1]), 2)
