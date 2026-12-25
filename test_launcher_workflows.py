"""End-to-end interactions with disposable settings, worlds and instances."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from minecraft_launcher_lib.exceptions import InvalidChecksum
from PySide6.QtCore import QEventLoop, Qt, QThreadPool, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from core import insights, modernfix, mods
from core.instance_manager import InstanceManager
from core.minecraft_runner import MinecraftRunner, library_downloader
from test_pack_updates import jar, local_download, release
from ui.add_instance_dialog import AddInstanceDialog
from ui.isolation_dialog import IsolationDialog
from ui.landscape import Landscape
from ui.main_window import MainWindow
from ui.pack_dialog import PackDialog
from ui.workers import crash_details
from utils import i18n, settings


def build():
    return {
        "id": "release",
        "version_number": "v1",
        "project_id": "pack",
        "version_type": "release",
        "date_published": "2026-01-01",
        "loaders": ["fabric"],
        "game_versions": ["1.21.1"],
        "files": [
            {
                "filename": "pack.mrpack",
                "primary": True,
                "hashes": {"sha512": "expected"},
                "url": "pack-url",
            }
        ],
    }


def download(url, path, expected):
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "modrinth.index.json",
            json.dumps(
                {
                    "game": "minecraft",
                    "formatVersion": 1,
                    "dependencies": {"minecraft": "1.21.1", "fabric-loader": "0.16.0"},
                    "files": [],
                }
            ),
        )
        archive.writestr("client-overrides/config/example.txt", "ok")


class DownloadChecks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.manager = InstanceManager(str(self.root))

    def test_partial_jar_retry_preserves_original_hash(self):
        broken = InvalidChecksum("url", "x.jar", "hash", "wrong")
        fetch = Mock(side_effect=[broken, True])
        self.assertTrue(library_downloader(fetch)("url", "x.jar", sha1="hash"))
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(fetch.call_args_list[0], fetch.call_args_list[1])
        with self.assertRaises(InvalidChecksum):
            library_downloader(Mock(side_effect=broken))("url", "x.jar", sha1="hash")

    def test_forge_does_not_accept_neoforge_profile(self):
        data = {
            "loader_type": "Forge",
            "version": "1.21.1",
            "launch_version_id": "neoforge-21.1.1",
        }
        path = self.root / data["launch_version_id"]
        path.mkdir()
        (path / (path.name + ".json")).write_text(
            json.dumps({"inheritsFrom": "1.21.1"})
        )
        with (
            patch("core.minecraft_runner.VERSIONS", self.root),
            patch.object(MinecraftRunner, "is_version_installed", return_value=True),
        ):
            self.assertFalse(MinecraftRunner.ready(data))
            self.assertTrue(MinecraftRunner.ready(dict(data, loader_type="NeoForge")))

    def test_search_filters_independent_of_existing_mods(self):
        with patch.object(mods, "api", return_value={"hits": []}) as api:
            mods.search({}, "test", packs=True)
            self.assertEqual(
                json.loads(api.call_args.args[1]["facets"]),
                [["project_type:modpack"], ["client_side!=unsupported"]],
            )
            mods.search(
                {"loader_type": "Fabric", "version": "1.21.1"},
                "test",
                packs=True,
                offset=30,
            )
            params = api.call_args.args[1]
            self.assertEqual(params["offset"], 30)
            self.assertIn(["categories:fabric"], json.loads(params["facets"]))
            self.assertIn(["versions:1.21.1"], json.loads(params["facets"]))

    def test_release_filters_and_verified_archive_only(self):
        v = build()
        alternatives = [
            v,
            dict(v, files=[]),
            dict(v, project_id="other"),
            dict(v, loaders=["quilt"]),
            dict(v, game_versions=["1.20"]),
        ]
        with patch.object(mods, "versions", return_value=alternatives):
            matches = mods.pack_versions(
                {"version": "1.21.1", "loader_type": "Fabric"}, "pack"
            )
        self.assertEqual(matches, [v])

    def test_mismatch_and_cancel_leave_no_visible_instance(self):
        with patch.object(mods, "download", side_effect=download):
            with self.assertRaises(ValueError):
                mods.install_pack(
                    self.manager, dict(build(), loaders=["quilt"]), "Mismatch", Mock()
                )
            with self.assertRaises(InterruptedError):
                mods.install_pack(
                    self.manager,
                    build(),
                    "Cancelled",
                    Mock(),
                    Mock(side_effect=[None, None, None, InterruptedError()]),
                )
        self.assertEqual(list(self.root.iterdir()), [])

    def test_duplicate_name_cannot_replace_instance(self):
        data = self.manager.create_instance("First", "1.21.1")
        with (
            patch.object(mods, "download") as fetch,
            self.assertRaises(FileExistsError),
        ):
            mods.install_pack(self.manager, build(), "First", Mock())
        fetch.assert_not_called()
        self.assertEqual(self.manager.get_all_instances(), [data])

    def test_diagnose_still_reads_game_log_with_broken_history(self):
        data = self.manager.create_instance("Log", "1.21.1")
        root = Path(data["path"])
        folder = root / ".mod-history" / "old"
        folder.mkdir(parents=True)
        (folder / "after.json").write_text("[]")
        (folder / "before.json").write_text("{")
        (root / "logs").mkdir()
        (root / "logs" / "latest.log").write_text("Caused by: test exception")
        log = crash_details(root)
        self.assertIn("test exception", log)
        self.assertIn("test exception", insights.diagnose(data, log))

    def test_long_log_includes_mixin_failure_and_safe_modernfix_repair(self):
        data = self.manager.create_instance("Log", "1.21.1", "Fabric")
        root = Path(data["path"])
        (root / "logs").mkdir()
        (root / "config").mkdir()
        for key in ("noxesium", "sodium", "modernfix"):
            (root / "mods" / f"{key}-1.jar").write_bytes(jar(key))
        path = root / "config" / "modernfix-mixins.properties"
        original = b"# mixin.perf.clear_mixin_classinfo=true\r\nmixin.perf.clear_mixin_classinfo=true\r\nother=true\r\n"
        path.write_bytes(original)
        lines = (
            "[Render thread/WARN]: Mixin apply for mod noxesium failed noxesium-sodium.mixins.json:Example from mod noxesium\n"
            "[Worker/ERROR]: Could not force-load net.minecraft.class_691\n"
            "    at org.embeddedt.modernfix.util.ClassInfoManager.doClear(ClassInfoManager.java:70)\n"
            "[CHAT] Mixin apply for mod fake failed fake.mixins.json\n"
        )
        for name in ("launcher.log", "latest.log"):
            (root / "logs" / name).write_text(
                lines + "unrelated log line\n" * 6000 + "All dimensions are saved\n"
            )
        log = crash_details(root)
        report = insights.diagnose(data, log)
        self.assertIn("ModernFix", report)
        self.assertIn("sodium-1.jar", report)
        self.assertEqual(report.count("noxesium-1.jar"), 1)
        self.assertNotIn("fake", report)
        self.assertIn("All dimensions are saved", log)
        self.assertLess(len(log), 40000)
        self.assertIsNone(
            modernfix.offer(
                data,
                "[CHAT] Could not force-load example\n[CHAT] org.embeddedt.modernfix.util.ClassInfoManager.doClear(",
            )
        )
        proposal = modernfix.offer(data, log)
        self.assertEqual(proposal, original)
        path.write_bytes(original + b"more=true")
        with self.assertRaises(ValueError):
            modernfix.repair(data, proposal)
        self.assertEqual(path.read_bytes(), original + b"more=true")
        path.write_bytes(original)
        saved = modernfix.repair(data, proposal)
        self.assertEqual(saved.read_bytes(), original)
        self.assertEqual(
            path.read_bytes(), original.replace(b"=true\r\nother", b"=false\r\nother")
        )
        self.assertIsNone(modernfix.offer(data, log))

    def test_invalid_cached_game_profile_requires_repair(self):
        version = self.root / "1.21"
        version.mkdir()
        (version / "1.21.jar").touch()
        with patch("core.minecraft_runner.VERSIONS", self.root):
            for content in ("{", "[]", "false"):
                (version / "1.21.json").write_text(content)
                self.assertFalse(MinecraftRunner.is_version_installed("1.21"))

    def test_bad_optional_state_never_prevents_startup(self):
        path = self.root / "config.json"
        path.write_text(
            '{"ram_mb": null, "instances_dir": [], "smart": "bad", "shared": 5}'
        )
        with patch.object(settings, "CONFIG_PATH", str(path)):
            config = settings.ConfigManager()
            self.assertEqual(config.get("ram_mb"), 2048)
            self.assertIsNone(config.get("instances_dir"))
            self.assertFalse(config.get("smart", False))
        with patch.object(insights, "DATA_DIR", str(self.root)):
            (self.root / "play-stats.json").write_text("[]")
            (self.root / "shared-options.json").write_text("{")
            data = self.manager.create_instance("A", "1.21.1")
            self.assertEqual(insights.stats(data)["sessions"], 0)
            insights.share(data, ["keys"])


class LibraryFlows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.name != "nt" and not os.getenv("DISPLAY"):
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(
            patch.object(settings, "CONFIG_PATH", str(self.root / "settings.json"))
        )
        self.enterContext(patch.object(insights, "DATA_DIR", str(self.root)))
        self.enterContext(patch.object(i18n, "language", "en"))
        settings.ConfigManager().update(
            language="en", instances_dir=str(self.root / "instances")
        )
        self.w = MainWindow()
        self.w.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.w.show()
        self.addCleanup(self.close)

    def close(self):
        self.sync()
        self.w.close()
        self.w.deleteLater()

    def sync(self):
        while self.w.browser.task:
            task = self.w.browser.task
            loop = QEventLoop()
            task.finished.connect(loop.quit)
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
            self.assertIsNot(self.w.browser.task, task)
        self.assertTrue(QThreadPool.globalInstance().waitForDone(5000))
        self.app.processEvents()
        self.app.processEvents()

    def test_pack_upgrade_cancel_backup_and_rollback(self):
        first = release(self.root, 1, {"mods/a.jar": jar("a")})
        second = release(self.root, 2, {"mods/a.jar": jar("a", 2)}, game="1.21.4")
        self.enterContext(patch.object(mods, "download", side_effect=local_download))
        self.enterContext(patch.object(mods, "versions", return_value=[second, first]))
        self.enterContext(
            patch.object(PackDialog, "exec", return_value=QDialog.Accepted)
        )
        self.enterContext(patch("ui.workers.DATA_DIR", str(self.root)))
        mods.install_pack(self.w.instances, first, "Library", Mock())
        self.w.reload("Library")
        self.w.tabs.setCurrentIndex(1)
        b = self.w.browser
        self.sync()
        actions = b.pack_actions
        self.assertTrue(actions.update_pack.isVisible())
        self.assertFalse(actions.undo.isVisible())
        directory = Path(b.data["path"])
        world = directory / "saves" / "MyWorld" / "level.dat"
        world.parent.mkdir()
        world.write_bytes(b"first save")
        with patch.object(b, "confirm_batch", return_value=0) as preview:
            actions.update_pack.click()
            self.sync()
            self.assertIn("1.21.1  →  1.21.4", " ".join(preview.call_args.args[2]))
        self.assertFalse(list(directory.glob(".pack-stage-*")))
        self.assertFalse((self.root / "backups").exists())
        self.assertEqual(b.data["version"], "1.21.1")
        with patch.object(b, "confirm_batch", return_value=1):
            with patch(
                "ui.pack_actions.backup_worlds", side_effect=OSError("disk full")
            ):
                actions.update_pack.click()
                self.sync()
                self.assertIn("disk full", b.status.text())
                self.assertEqual(b.data["version"], "1.21.1")
            actions.update_pack.click()
            self.sync()
            self.assertTrue(actions.undo.isVisible())
            self.assertEqual(b.data["version"], "1.21.4")
            actions.update_pack.click()
            self.sync()
            self.assertIn("No newer releases", b.status.text())
            world.write_bytes(b"second save")
            actions.undo.click()
            self.sync()
        self.assertFalse(actions.undo.isVisible())
        self.assertEqual(b.data["version"], "1.21.1")
        self.assertEqual(world.read_bytes(), b"second save")
        copies = []
        for path in (self.root / "backups" / "Library").glob("*.zip"):
            with ZipFile(path) as archive:
                copies.append(archive.read("saves/MyWorld/level.dat"))
        self.assertCountEqual(copies, [b"first save", b"second save"])

    def test_link_old_pack_through_tools(self):
        version = release(self.root, 1, {"mods/a.jar": jar("a")})
        old = self.w.instances.create_instance("Old", "1.21.1", "Fabric")
        with ZipFile(version["files"][0]["url"]) as archive:
            Path(old["path"], "mods", "a.jar").write_bytes(
                archive.read("overrides/mods/a.jar")
            )
        self.w.reload("Old")
        self.w.tabs.setCurrentIndex(1)
        self.sync()
        b = self.w.browser
        self.assertFalse(b.pack_actions.isVisible())
        with (
            patch.object(b, "confirm_batch", return_value=1),
            patch(
                "ui.pack_actions.QInputDialog.getText", return_value=("testpack", True)
            ),
            patch.object(
                mods,
                "api",
                side_effect=[{"project_type": "modpack", "id": "testpack"}, [version]],
            ),
            patch.object(PackDialog, "exec", return_value=QDialog.Accepted),
            patch.object(mods, "download", side_effect=local_download),
        ):
            b.pack_actions.connect_pack()
            self.sync()
        self.assertTrue(b.pack_actions.update_pack.isVisible())
        self.assertEqual(b.data["modrinth"]["project_id"], "testpack")

    def test_install_pack_from_empty_library(self):
        self.w.tabs.setCurrentIndex(1)
        b = self.w.browser
        self.assertFalse(b.folder.isVisible())
        self.assertTrue(b.sections["packs"].isEnabled())
        hit = {
            "title": "Test Pack",
            "project_id": "pack",
            "author": "Author",
            "downloads": 12,
            "description": "Hello",
        }
        with (
            patch.object(mods, "search", return_value=[hit]),
            patch.object(mods, "pack_versions", return_value=[build()]),
            patch.object(mods, "download", side_effect=download) as get,
            patch.object(PackDialog, "exec", return_value=QDialog.Accepted),
        ):
            b.sections["packs"].click()
            self.sync()
            b.list.setCurrentRow(0)
            self.assertTrue(b.current().pack)
            b.primary()
            self.sync()
        self.assertEqual(self.w.tabs.currentIndex(), 0)
        self.assertEqual(self.w.current_instance["name"], "Test Pack")
        self.assertEqual(self.w.current_instance["loader_type"], "Fabric")
        self.assertEqual(get.call_args.args[2], "expected")
        self.assertEqual(
            Path(self.w.current_instance["path"], "config", "example.txt").read_text(),
            "ok",
        )

    def test_loader_switch_ignores_late_results_and_creates_selected_profile(self):
        with patch.object(AddInstanceDialog, "load_versions"):
            dlg = AddInstanceDialog(self.w)
            dlg.loader_group.button(3).click()
            dlg.populate("NeoForge", ["1.21.1"], True)
            dlg.populate("Vanilla", ["1.21.1", "1.0"], True)
            self.assertEqual(dlg.version_combo.count(), 1)
            dlg.name_input.setText("Modded")
            dlg.create_instance()
        self.assertEqual(
            dlg.selected_data,
            {"name": "Modded", "version": "1.21.1", "loader_type": "NeoForge"},
        )

    def test_isolation_world_and_manual_confirmation_controls(self):
        data = self.w.instances.create_instance("Check", "1.21.1", "Fabric")
        dlg = IsolationDialog(data, self.w)
        dlg.mode.setCurrentIndex(1)
        self.assertFalse(dlg.start.isEnabled())
        world = Path(data["path"], "saves", "Trial")
        world.mkdir()
        (world / "level.dat").write_bytes(b"test")
        dlg = IsolationDialog(data, self.w, suggested="entry")
        self.assertEqual(dlg.selection("User").seconds, 15)
        dlg.mode.setCurrentIndex(2)
        self.assertEqual(dlg.selection("User").seconds, 0)
        dlg.duration.setCurrentIndex(1)
        self.assertGreaterEqual(dlg.selection("User").seconds, 30)
        dlg.mode.setCurrentIndex(0)
        self.assertIsNone(dlg.selection("User"))

    def test_vanilla_can_browse_and_return_with_empty_results(self):
        self.w.instances.create_instance("Vanilla", "1.20")
        self.w.reload()
        self.w.tabs.setCurrentIndex(1)
        b = self.w.browser
        with patch.object(mods, "search", return_value=[]):
            b.sections["packs"].click()
            self.sync()
        self.assertEqual(b.list.count(), 0)
        self.assertTrue(b.pack_game.isVisible())
        self.assertFalse(b.sections["catalog"].isEnabled())
        b.sections["local"].click()
        self.assertFalse(b.pack_game.isVisible())
        self.assertEqual(b.header.text(), "Vanilla")

    def test_new_pack_name_preserves_existing_directory(self):
        w = self.w
        w.instances.create_instance("Sample", "1.21.1")
        dlg = PackDialog(w, w.instances, "Sample", [build()])
        self.assertEqual(dlg.name.text(), "Sample 2")
        dlg.name.setText("Sample")
        self.assertFalse(dlg.install.isEnabled())
        dlg.name.setText("Different")
        self.assertTrue(dlg.install.isEnabled())
        dlg.reject()

    def test_library_filter_bad_nickname_progress_and_removal(self):
        w = self.w
        w.instances.create_instance("Alpha", "1.21.1", "Fabric")
        w.instances.create_instance("Beta", "1.20", "Forge")
        w.reload()
        w.search.setText("forge")
        self.assertEqual(w.current_instance["name"], "Beta")
        w.search.setText("none")
        self.assertIsNone(w.current_instance)
        self.assertFalse(w.play_button.isEnabled())
        w.search.clear()
        w.nick.setText("not valid")
        w.play_button.click()
        self.assertIsNone(w.worker)
        self.assertIn("1–16", w.status.text())
        w.smart.setChecked(True)
        self.assertFalse(w.ram.isEnabled())
        w.smart.setChecked(False)
        self.assertTrue(w.ram.isEnabled())
        w.progress(52)
        self.assertEqual(w.percent.text(), "52%")
        w.progress(-1)
        self.assertEqual(w.percent.text(), "")
        self.assertEqual(w.bar.maximum(), 0)
        with patch.object(
            QMessageBox, "question", side_effect=[QMessageBox.No, QMessageBox.Yes]
        ):
            w.remove()
            self.assertEqual(w.instance_list.count(), 2)
            w.remove()
        self.assertEqual(w.instance_list.count(), 1)

    def test_settings_apply_language_theme_paths_and_shared_groups(self):
        w = self.w
        pref = w.tabs.widget(2)
        pref.language.setCurrentIndex(0)
        pref.color = "#345588"
        pref.background = str(Path("assets/valley.png").resolve())
        pref.dynamic.setChecked(False)
        pref.share["keys"].setChecked(True)
        pref.fields["instances_dir"].setText(str(self.root / "changed"))
        pref.fields["java_dir"].setText(str(self.root / "runtime-home"))
        java = self.root / "java.exe"
        java.touch()
        pref.fields["java_path"].setText(str(java.with_name("javaw.exe")))
        pref.save()
        self.app.processEvents()
        cfg = settings.ConfigManager()
        self.assertEqual(cfg.get("java_path"), str(java))
        self.assertEqual(cfg.get("shared"), ["keys"])
        self.assertEqual(w.instances.directory, str(self.root / "changed"))
        self.assertEqual(w.tabs.tabText(2), "Налаштування")
        self.assertEqual(cfg.get("accent"), "#345588")
        self.assertFalse(w.centralWidget().findChild(Landscape).dynamic)
        pref = w.tabs.widget(2)
        pref.reset_theme()
        self.assertTrue(pref.dynamic.isChecked())
        self.assertEqual(pref.background, "")
        self.assertEqual(pref.color, "#a6dc69")

    def test_successful_session_is_recorded_and_options_shared(self):
        w = self.w
        data = w.instances.create_instance("Test", "1.20")
        w.reload()
        w.config.update(shared=["keys"])
        Path(data["path"], "options.txt").write_text("key_jump:space\n")
        w.process = Mock()
        w.process.poll.return_value = 0
        w.started = 10
        with patch("time.monotonic", return_value=135):
            w.poll_game()
        self.assertEqual(insights.stats(data)["seconds"], 125)
        self.assertEqual(insights.stats(data)["sessions"], 1)
        self.assertTrue((self.root / "shared-options.json").is_file())
