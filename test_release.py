import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

import verify_release
from core import (
    activation,
    insights,
    isolation,
    mods,
    pack_updates,
    release,
    storage,
    transfers,
)
from core.instance_manager import InstanceManager
from core.loaders import Fabric, StagedFabric, retry_connection
from core.minecraft_runner import adapt_controlify
from test_pack_updates import jar, local_download
from test_pack_updates import release as pack


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.manager = InstanceManager(str(self.root / "library"))
        self.data = self.manager.create_instance("First", "1.21.1", "Fabric")
        self.folder = Path(self.data["path"])
        self.mods = self.folder / "mods"

    def test_loader_retries_connection_only(self):
        operation = MagicMock(side_effect=[requests.ConnectionError(), "loader"])
        with patch("core.loaders.time.sleep"):
            self.assertEqual(retry_connection(operation, "26.3"), "loader")
        self.assertEqual(operation.call_count, 2)
        operation = MagicMock(side_effect=ValueError)
        with self.assertRaises(ValueError):
            retry_connection(operation)
        operation.assert_called_once()

    def test_controlify_downgrade_preserves_original_and_other_settings(self):
        path = self.folder / "config/controlify.json"
        path.parent.mkdir(exist_ok=True)
        raw = b'{"global":{"reach_around":"off","quiet_mode":true},"profiles":[]}'
        path.write_bytes(raw)
        mod = self.mods / "controlify.jar"
        mod.write_bytes(jar("controlify", "3.0.0"))
        adapt_controlify(self.data)
        self.assertEqual(path.read_bytes(), raw)
        mod.write_bytes(jar("controlify", "2.1.1+1.21-fabric"))
        adapt_controlify(self.data)
        adapt_controlify(self.data)
        self.assertEqual(
            json.loads(path.read_bytes()), json.loads(raw.replace(b"off", b"OFF"))
        )
        self.assertEqual([p.read_bytes() for p in path.parent.glob("*.bak")], [raw])

    def test_fabric_leaves_shared_jar_in_place(self):
        loader = StagedFabric()
        target = loader.get_installed_version("1.21.1", "0.19.3")
        shared = self.root / "libraries" / "intermediary.jar"
        shared.parent.mkdir()
        shared.write_bytes(b"same")
        old_id = shared.stat().st_ino

        def installer(version, folder, *args):
            root = Path(folder)
            self.assertNotEqual(root, self.root)
            (root / "libraries").mkdir()
            (root / "libraries" / shared.name).write_bytes(b"same")
            (root / "libraries" / "new.jar").write_bytes(b"added")
            profile = root / "versions" / target
            profile.mkdir(parents=True)
            (profile / f"{target}.json").write_text("{}")

        with patch.object(Fabric, "install", side_effect=installer), shared.open("rb"):
            loader.install("1.21.1", self.root, {}, "java", "0.19.3")
        self.assertEqual(shared.stat().st_ino, old_id)
        self.assertEqual((shared.parent / "new.jar").read_bytes(), b"added")
        self.assertTrue((self.root / "versions" / target / f"{target}.json").is_file())

    def test_matrix_continues_and_reports_failure(self):
        with (
            patch("verify_release.run_case", side_effect=[RuntimeError(), None]) as run,
            patch("verify_release.traceback.print_exc"),
            patch("builtins.print"),
        ):
            self.assertEqual(verify_release.run_matrix([{}, {}], 60), 1)
            self.assertEqual(run.call_count, 2)
        with self.assertRaises(ValueError):
            verify_release.run_matrix([], 60)
        with self.assertRaises(ValueError):
            verify_release.run_case({"seconds": 0}, 60)

    def test_matrix_rejects_unsaved_world(self):
        world = self.root / "source"
        world.mkdir()
        (world / "level.dat").write_bytes(b"test")
        with (
            patch.object(verify_release.MinecraftRunner, "prepare"),
            patch.object(verify_release.MinecraftRunner, "launch_instance") as launch,
            patch.object(isolation, "monitor", return_value=None),
        ):
            launch.return_value.returncode = 0
            with self.assertRaisesRegex(RuntimeError, "World save"):
                verify_release.run_case({"version": "26.3", "world": world}, 20)
            self.assertEqual((world / "level.dat").read_bytes(), b"test")

    def test_matrix_rechecks_stale_plan_but_never_retries_write_errors(self):
        with (
            patch.object(pack_updates, "prepare_rollback") as prepare,
            patch.object(pack_updates, "apply") as apply,
            patch("verify_release.time.sleep"),
            patch("builtins.print"),
        ):
            apply.side_effect = [pack_updates.StalePlan("config"), "ok"]
            self.assertEqual(verify_release.rollback(self.data), "ok")
            self.assertEqual(prepare.call_count, 2)
            apply.side_effect = PermissionError()
            with self.assertRaises(PermissionError):
                verify_release.rollback(self.data)
            self.assertEqual(prepare.call_count, 3)

    def test_restore_separate_and_reject_escape(self):
        for unsafe in (False, True):
            archive = self.root / "backup.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("saves/A/level.dat", b"world")
                z.writestr("saves/A/session.lock", "abc")
                if unsafe:
                    z.writestr("saves/A/../bad", "bad")
            if unsafe:
                with self.assertRaises(ValueError):
                    storage.restore(self.data, archive, "A")
            else:
                for _ in range(2):
                    dest = (
                        self.folder / "saves" / storage.restore(self.data, archive, "A")
                    )
                    self.assertEqual((dest / "level.dat").read_bytes(), b"world")
                    self.assertFalse((dest / "session.lock").exists())
        self.assertEqual(len(list((self.folder / "saves").iterdir())), 2)

    def test_power_loss(self):
        path = self.mods / "test.jar"
        path.write_bytes(b"old")
        old = mods.fingerprint(self.mods)
        backup = self.folder / ".mod-history" / "id" / "mods"
        backup.mkdir(parents=True)
        stage = self.folder / "stage"
        stage.mkdir()
        (stage / path.name).write_bytes(b"new")
        storage.journal(self.mods, backup, old, mods.fingerprint(stage), None)
        import json

        marker = self.folder / ".pending-swap.json"
        with self.assertRaises(ValueError):
            storage.recover(self.folder)
        record = json.loads(marker.read_text())
        record.pop("owner")
        marker.write_text(json.dumps(record))
        path.rename(backup / path.name)
        (stage / path.name).rename(path)
        self.assertFalse(InstanceManager(self.manager.directory).recovery_errors)
        self.assertEqual(path.read_bytes(), b"old")

    def test_transfer(self):
        (self.mods / "test.jar").write_bytes(b"ok")
        dest = self.root / "dest"
        self.assertEqual(storage.migrate(self.manager.directory, dest), 1)
        self.assertEqual((dest / "First/mods/test.jar").read_bytes(), b"ok")
        with self.assertRaises(FileExistsError):
            storage.migrate(self.manager.directory, dest)
        with self.assertRaises(OSError):
            storage.require(dest, 10**20)

    def test_release_digest_check_and_mismatch(self):
        content = b"MZtrial"
        item = {
            "name": "ModernMCLauncher.exe",
            "size": len(content),
            "browser_download_url": f"https://github.com/{release.REPO}/releases/download/v9.0.0/ModernMCLauncher.exe",
            "digest": "sha256:" + hashlib.sha256(content).hexdigest(),
        }
        with patch("requests.get") as get:
            get.return_value.json.return_value = {
                "tag_name": "v9.0.0",
                "assets": [item],
            }
            self.assertEqual(release.check()[0], "v9.0.0")
            response = get.return_value.__enter__.return_value
            response.url = item["browser_download_url"]
            response.iter_content.return_value = [content]
            path, _ = release.fetch(item, self.root)
            self.assertEqual(path.read_bytes(), content)
            with self.assertRaises(ValueError):
                release.fetch(dict(item, digest="bad"), self.root)

    def test_resume_download(self):
        with (
            patch.object(transfers, "DATA_DIR", str(self.root)),
            patch("requests.get") as get,
        ):
            sha = hashlib.sha512(b"abc").hexdigest()
            cache = self.root / "partial"
            cache.mkdir()
            (cache / (sha + ".part")).write_bytes(b"a")
            r = get.return_value.__enter__.return_value
            r.status_code = 206
            r.headers = {"Content-Range": "bytes 1-2/3"}
            r.iter_content.return_value = [b"bc"]
            transfers.fetch("url", self.root / "out", sha, {})
            self.assertEqual(get.call_args.kwargs["headers"]["Range"], "bytes=1-")
            self.assertEqual((self.root / "out").read_bytes(), b"abc")

    def test_retry_resumes_without_counting_a_chunk_twice(self):
        def interrupted():
            yield b"a"
            raise transfers.requests.ConnectionError()

        first, second = MagicMock(), MagicMock()
        first.status_code = 200
        first.headers = {}
        first.iter_content.return_value = interrupted()
        second.status_code = 206
        second.headers = {"Content-Range": "bytes 1-2/3"}
        second.iter_content.return_value = [b"bc"]
        with (
            patch.object(transfers, "DATA_DIR", str(self.root)),
            patch.object(transfers, "state", MagicMock()),
            patch("core.transfers.time.sleep"),
            patch("requests.get") as get,
        ):
            transfers.state.pause.is_set.return_value = False
            transfers.batch([{"size": 3}])
            get.return_value.__enter__.side_effect = [first, second]
            transfers.fetch(
                "url", self.root / "out", hashlib.sha512(b"abc").hexdigest(), {}
            )
            self.assertEqual(get.call_args.kwargs["headers"]["Range"], "bytes=1-")
            self.assertEqual(transfers.state.done, 3)
            self.assertEqual(transfers.state.network, 3)
            self.assertEqual((self.root / "out").read_bytes(), b"abc")

    def test_download_retry_limit(self):
        with (
            patch.object(transfers, "DATA_DIR", str(self.root)),
            patch("core.transfers.time.sleep"),
            patch("requests.get", side_effect=transfers.requests.Timeout) as get,
        ):
            with self.assertRaises(transfers.requests.Timeout):
                transfers.fetch("url", self.root / "out", "a" * 128, {})
            self.assertEqual(get.call_count, 3)

    def test_optional_selection(self):
        files = [
            {"path": "required"},
            {"path": "opt", "env": {"client": "optional"}},
            {"path": "server", "env": {"client": "unsupported"}},
        ]
        with patch.object(transfers.state, "choose", return_value={"opt"}, create=True):
            self.assertEqual(transfers.selected(files), files[:2])

    def test_intervals(self):
        self.assertTrue(activation.matches("1.5", ["[1.0,2.0)"], "1.21"))
        self.assertFalse(activation.matches("2.0", ["[1.0,2.0)"], "1.21"))
        self.assertTrue(activation.matches("3.0", ["<2.0 || >=3.0"], "1.21"))

    def test_clock(self):
        path = self.folder / "logs/launcher.log"
        path.parent.mkdir()
        clock = insights.SessionClock(self.data, 0)
        with patch("time.monotonic", side_effect=[1, 31, 34]):
            path.write_text("[Server thread/INFO]: Player joined the game\n")
            clock.sample()
            with path.open("a") as f:
                f.write("[Server thread/INFO]: Player left the game\n")
            clock.sample()
            clock.sample()
        self.assertEqual(clock.played, 30)

    def test_repeat_and_resume(self):
        (self.mods / "test.jar").write_bytes(jar("test"))
        with (
            patch.object(isolation.MinecraftRunner, "prepare", return_value="java"),
            patch.object(isolation.MinecraftRunner, "launch_instance"),
            patch.object(
                isolation, "monitor", side_effect=[None, InterruptedError("stop"), None]
            ) as monitor,
        ):
            with self.assertRaises(InterruptedError):
                isolation.run(
                    self.data, 2048, {}, MagicMock(), lambda: False, retries=2
                )
            isolation.run(
                self.data, 2048, {}, MagicMock(), lambda: False, retries=2, resume=True
            )
            self.assertEqual(monitor.call_count, 3)

    def test_three_way_trial_and_rollback(self):
        with patch.object(mods, "download", side_effect=local_download):
            old = pack(self.root, 1, {"config/a": "old", "mods/a.jar": jar("a")})
            new = pack(
                self.root, 2, {"config/a": "incoming", "mods/a.jar": jar("a", 2)}
            )
            mods.install_pack(self.manager, old, "Test", MagicMock())

            def installed():
                return next(
                    d for d in self.manager.get_all_instances() if d["name"] == "Test"
                )

            data = installed()
            cfg = Path(data["path"], "config/a")
            cfg.write_text("local")
            plan = pack_updates.prepare(data, new, MagicMock())
            self.addCleanup(plan.close)
            for key in ("old", "incoming", "local"):
                self.assertIn(key, plan.configs["config/a"])
            plan.before["config/a"] = plan.snapshot["config/a"]
            plan.after["config/a"] = plan.managed["config/a"]
            with (
                patch.object(isolation.MinecraftRunner, "prepare", return_value="java"),
                patch.object(isolation.MinecraftRunner, "launch_instance"),
                patch.object(isolation, "monitor", return_value=None),
            ):
                pack_updates.trial_launch(plan, MagicMock(), lambda: None, {})
            self.assertEqual(cfg.read_text(), "local")
            pack_updates.apply(plan, MagicMock())
            self.assertEqual(cfg.read_text(), "incoming")
            pack_updates.apply(pack_updates.prepare_rollback(installed()), MagicMock())
            self.assertEqual(cfg.read_text(), "local")
            storage.prune(installed())
            self.assertTrue(
                (
                    cfg.parent.parent
                    / ".pack-history"
                    / data["modrinth"]["receipt"]
                    / "files.json"
                ).exists()
            )
