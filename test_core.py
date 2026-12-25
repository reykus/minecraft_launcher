import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core.instance_manager import InstanceManager
from core.java_manager import JavaManager
from core.loaders import compatible_releases, manager_for
from core.minecraft_runner import MinecraftRunner
from ui.workers import InstallWorker, backup_worlds


class LauncherTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch("ui.workers.DATA_DIR", tmp.name))
        self.versions = self.root / "versions"
        self.enterContext(
            patch("core.instance_manager.INSTANCES_DIR", str(self.root / "instances"))
        )
        self.enterContext(patch("core.minecraft_runner.VERSIONS", self.versions))
        self.enterContext(patch("core.minecraft_runner.DATA_DIR", tmp.name))
        self.enterContext(patch("core.java_manager.DATA_DIR", tmp.name))
        self.data = InstanceManager().create_instance("Test", "26.3")
        self.profile = self.versions / "26.3"
        self.profile.mkdir(parents=True)
        (self.profile / "26.3.jar").touch()
        (self.profile / "26.3.json").write_text(
            json.dumps(
                {
                    "javaVersion": {
                        "component": "java-runtime-epsilon",
                        "majorVersion": 25,
                    }
                }
            )
        )
        self.callbacks = {"setStatus": Mock()}

    def test_manual_java_skips_download(self):
        with (
            patch.object(JavaManager, "compatible", return_value=True),
            patch("core.java_manager.runtime.install_jvm_runtime") as download,
        ):
            self.assertEqual(
                MinecraftRunner.prepare(self.data, self.callbacks, java_path="manual"),
                "manual",
            )
            download.assert_not_called()

    def test_wrong_manual_java(self):
        with (
            patch.object(JavaManager, "compatible", return_value=False),
            self.assertRaisesRegex(ValueError, "25"),
        ):
            JavaManager.resolve("26.3", self.callbacks, java_path="wrong")

    def test_custom_runtime_folder(self):
        folder = str(self.root / "java files")
        with (
            patch(
                "core.java_manager.runtime.get_executable_path",
                side_effect=[None, "java"],
            ),
            patch("core.java_manager.runtime.install_jvm_runtime") as install,
            patch.object(JavaManager, "compatible", side_effect=[False, True]),
        ):
            MinecraftRunner.prepare(self.data, self.callbacks, java_dir=folder)
            install.assert_called_once_with(
                "java-runtime-epsilon", folder, callback=self.callbacks
            )

    def test_instance_directories_are_independent(self):
        custom = InstanceManager(str(self.root / "custom"))
        self.assertEqual(custom.get_all_instances(), [])
        custom.create_instance("Other", "26.3")
        self.assertEqual(custom.get_all_instances()[0]["name"], "Other")
        self.assertEqual(InstanceManager().get_all_instances()[0]["name"], "Test")

    def test_restore_installer_after_exception(self):
        from minecraft_launcher_lib import install

        original = install.install_jvm_runtime
        with (
            patch.object(install, "install_minecraft_version", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            MinecraftRunner.prepare(self.data, self.callbacks, repair=True)
        self.assertIs(install.install_jvm_runtime, original)

    @patch("core.loaders.fetch")
    def test_neo_releases(self, fetch):
        fetch.return_value.json.return_value = {
            "versions": [
                "21.0.5",
                "21.1.3",
                "26.1.2.130",
                "26.3.0.3-beta",
                "0.1.0",
                "invalid",
            ]
        }
        releases = ["26.3", "26.1.2", "26.1", "1.21.1", "1.21", "1.0"]
        self.assertEqual(
            compatible_releases("NeoForge", releases),
            ["26.3", "26.1.2", "1.21.1", "1.21"],
        )
        loader = manager_for("NeoForge")
        self.assertEqual(loader.get_latest_loader_version("26.1.2"), "26.1.2.130")
        self.assertEqual(loader.get_latest_loader_version("26.3"), "26.3.0.3-beta")

    @patch("core.loaders.fetch")
    def test_release_intersection(self, fetch):
        releases = ["1.21.1", "1.21", "1.0"]
        self.assertEqual(compatible_releases("Vanilla", releases), releases)
        fetch.return_value.content = b"<metadata><versioning><versions><version>1.21.1-52</version></versions></versioning></metadata>"
        self.assertEqual(compatible_releases("Forge", releases), ["1.21.1"])
        fetch.return_value.json.return_value = [
            {"version": "1.21", "stable": True},
            {"version": "1.0", "stable": False},
        ]
        for loader in ("Fabric", "Quilt"):
            self.assertEqual(compatible_releases(loader, releases), ["1.21"])

    def test_loader_cache(self):
        from ui.add_instance_dialog import Versions

        with (
            patch("ui.add_instance_dialog.DATA_DIR", str(self.root)),
            patch(
                "ui.add_instance_dialog.compatible_releases",
                side_effect=[["1.21"], OSError(), OSError()],
            ),
        ):
            seen = []
            for loader in ("NeoForge", "NeoForge", "Fabric"):
                task = Versions(loader, ["1.21", "1.0"])
                task.result.loaded.connect(lambda *args: seen.append(args))
                task.run()
            self.assertEqual(
                seen,
                [
                    ("NeoForge", ["1.21"], True),
                    ("NeoForge", ["1.21"], False),
                    ("Fabric", [], False),
                ],
            )

    def test_java_manifest(self):
        self.assertEqual(JavaManager.requirement("26.3"), ("java-runtime-epsilon", 25))

    def test_download_missing_runtime(self):
        with (
            patch(
                "core.java_manager.runtime.get_executable_path",
                side_effect=[None, "java"],
            ),
            patch("core.java_manager.runtime.install_jvm_runtime") as install,
            patch.object(JavaManager, "compatible", side_effect=[False, True]),
        ):
            self.assertEqual(JavaManager.resolve("26.3", self.callbacks), "java")
            install.assert_called_once_with(
                "java-runtime-epsilon", str(self.root), callback=self.callbacks
            )

    def test_command(self):
        self.data["launch_version_id"] = "26.3"
        with patch("core.minecraft_runner.command.get_minecraft_command") as build:
            MinecraftRunner.build_command(self.data, "Alex", 3072, "custom-java")
            options = build.call_args.args[2]
            self.assertEqual(options["executablePath"], "custom-java")
            self.assertEqual(options["jvmArguments"], ["-Xmx3072M"])
            self.assertEqual(options["gameDirectory"], self.data["path"])

    def test_progress(self):
        worker = InstallWorker(self.data, "Player", 2048, "play")
        seen = []
        worker.progress_signal.connect(seen.append)
        worker.status("Download Assets")
        worker.maximum(3)
        worker.progress(2)
        worker.progress(4)
        worker.status("Install java runtime")
        worker.maximum(1)
        worker.progress(1)
        self.assertEqual(seen, [-1, 0, 50, 100, -1, 0, 50])

    def test_interrupted_repair(self):
        with (
            patch(
                "core.minecraft_runner.install.install_minecraft_version",
                side_effect=OSError,
            ),
            self.assertRaises(OSError),
        ):
            MinecraftRunner.prepare(self.data, self.callbacks, repair=True)
        self.assertFalse(MinecraftRunner.ready(self.data))

    def test_loader_id(self):
        self.data.update(loader_type="Fabric", _ram=3000)
        self.assertFalse(MinecraftRunner.ready(self.data))
        with (
            patch.object(JavaManager, "resolve", return_value="java"),
            patch("core.minecraft_runner.manager_for") as loader,
        ):
            loader.return_value.get_latest_loader_version.return_value = "1.2"
            loader.return_value.install.return_value = "fabric-loader-1.2-26.3"
            MinecraftRunner.prepare(self.data, self.callbacks)
        saved = InstanceManager().get_all_instances()[0]
        self.assertEqual(saved["launch_version_id"], "fabric-loader-1.2-26.3")
        self.assertNotIn("_ram", saved)

    def test_backup_survives_deletion(self):
        folder = Path(self.data["path"], "saves", "World")
        folder.mkdir()
        (folder / "level.dat").write_bytes(b"test")
        archive = backup_worlds(self.data, Mock())
        InstanceManager().delete_instance("Test")
        with ZipFile(archive) as z:
            self.assertEqual(z.read("saves/World/level.dat"), b"test")

    def test_invalid_profile(self):
        Path(self.data["path"], "instance.json").write_text("{")
        self.assertEqual(InstanceManager().get_all_instances(), [])


if __name__ == "__main__":
    unittest.main()
