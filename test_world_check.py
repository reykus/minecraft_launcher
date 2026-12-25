import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import isolation
from core.minecraft_runner import MinecraftRunner
from core.world_check import WorldCheck, WorldCrash, copy_world, snapshot, worlds
from utils import i18n

JOIN = "[12:00:00] [Server thread/INFO]: Player joined the game\n"
MENU = "[Render thread/INFO]: Sound engine started\n"


class WorldTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(i18n, "language", "en"))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.root / "source"
        self.check = WorldCheck("Мій світ", 15, "Tester")
        self.save = self.source / "saves" / self.check.name
        (self.save / "region").mkdir(parents=True)
        (self.save / "level.dat").write_bytes(b"level")
        (self.save / "session.lock").write_bytes(b"lock")
        (self.save / "region/a.mca").write_bytes(b"original")
        (self.source / "saves/other").mkdir()
        (self.root / "logs").mkdir()

    def test_world_validation(self):
        self.assertEqual(worlds(self.source), [self.check.name])
        for name in ("..", "../outside", "other", str(self.save)):
            with self.assertRaises(ValueError):
                snapshot(
                    self.source, self.root / "trial", WorldCheck(name), lambda: False
                )

    def test_reject_link_in_world(self):
        outside = self.root / "other"
        outside.mkdir()
        (outside / "data").write_bytes(b"private")
        redirect = self.save / "linked"
        try:
            redirect.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            from _winapi import CreateJunction

            CreateJunction(str(outside), str(redirect))
        with self.assertRaises(ValueError):
            snapshot(self.source, self.root / "copy", self.check, lambda: False)

    def test_cancel_during_copy(self):
        with self.assertRaises(InterruptedError):
            copy_world(self.save, self.root / "copy", Mock(side_effect=[False, True]))

    def test_every_launch_gets_a_clean_copy(self):
        (self.source / "mods").mkdir()
        (self.source / "mods/a.jar").touch()
        paths = []

        def start(trial, nick, ram, java):
            self.assertEqual(nick, self.check.nickname)
            self.assertEqual(trial["_world"], self.check.name)
            root = Path(trial["path"])
            paths.append(root)
            save = root / "saves" / self.check.name
            self.assertEqual(list((root / "saves").iterdir()), [save])
            self.assertFalse((save / "session.lock").exists())
            self.assertEqual((save / "region/a.mca").read_bytes(), b"original")
            (save / "region/a.mca").write_bytes(b"changed")
            (save / "level.dat").unlink()

        with (
            patch.object(MinecraftRunner, "prepare", return_value="java"),
            patch.object(MinecraftRunner, "launch_instance", side_effect=start),
            patch.object(
                isolation, "monitor", side_effect=[WorldCrash(True, "bad"), None]
            ),
        ):
            report = isolation.run(
                {"path": str(self.source)},
                2048,
                {},
                Mock(),
                lambda: False,
                world=self.check,
            )
        self.assertEqual(len(set(paths)), 2)
        self.assertFalse(any(p.exists() for p in paths))
        self.assertEqual((self.save / "region/a.mca").read_bytes(), b"original")
        self.assertEqual((self.save / "level.dat").read_bytes(), b"level")
        self.assertEqual((self.save / "session.lock").read_bytes(), b"lock")
        self.assertIn("a.jar", report)

    def test_only_diagnostics_request_quick_play(self):
        data = {
            "launch_version_id": "test",
            "path": str(self.root),
            "_world": self.check.name,
        }
        with patch("core.minecraft_runner.command.get_minecraft_command") as get:
            MinecraftRunner.build_command(data, "Tester", 2048, "java")
            self.assertNotIn("quickPlaySingleplayer", get.call_args.args[2])
            MinecraftRunner.build_command(
                {**data, "_diagnostic": True}, "Tester", 2048, "java"
            )
            self.assertEqual(
                get.call_args.args[2]["quickPlaySingleplayer"], self.check.name
            )

    def monitor(
        self,
        steps,
        seconds=15,
        confirm=None,
        timeout=30,
        cancelled=lambda: False,
        skip=None,
    ):
        # Each step represents one poll. Simulated time never depends on wall time.
        steps = iter(steps)
        self.now = 0

        def poll():
            self.now, log, code = next(steps)
            (self.root / "logs/launcher.log").write_text(log, "utf8")
            return code

        proc = Mock()
        proc.poll.side_effect = poll
        with (
            patch("core.isolation.time.monotonic", side_effect=lambda: self.now),
            patch("core.isolation.time.sleep"),
            patch.object(isolation, "stop_game") as stop,
        ):
            try:
                return isolation.monitor(
                    proc,
                    self.root,
                    cancelled,
                    timeout,
                    world=WorldCheck("world", seconds),
                    notify=Mock(),
                    confirm=confirm,
                    offer_skip=skip,
                )
            finally:
                stop.assert_called_once_with(proc)

    def test_menu_does_not_start_world_countdown(self):
        self.assertIsNone(
            self.monitor(
                [
                    (0, MENU, None),
                    (21, MENU, None),
                    (28, JOIN, None),
                    (42, "", None),
                    (43, "", None),
                ]
            )
        )
        self.assertEqual(self.now, 43)

    def test_chat_cannot_fake_entry(self):
        with self.assertRaises(isolation.WorldNotLoaded):
            self.monitor([(31, "[Render thread/INFO]: [CHAT] " + JOIN, None)])

    def test_early_and_late_crash(self):
        result = self.monitor([(8, MENU, 2)])
        self.assertEqual(result, WorldCrash(False, "exit 2"))
        result = self.monitor([(5, JOIN, None), (90, "", 3)], seconds=300)
        self.assertEqual(result, WorldCrash(True, "exit 3"))

    def test_report_used_even_when_game_does_not_exit(self):
        directory = self.root / "crash-reports"
        directory.mkdir()
        (directory / "crash-1.txt").write_text(
            "Caused by: test.ModException: failed\n  at test.Mod.tick(Mod.java:14)"
        )
        result = self.monitor([(15, JOIN, None)])
        self.assertTrue(result.joined)
        self.assertIn("test.Mod.tick", result.reason)

    def test_manual_confirmation_and_cancel(self):
        events = []

        def confirm(event):
            events.append(event)
            if event:
                event.set()

        result = self.monitor([(20, MENU, None), (24, JOIN, None)], 0, confirm)
        self.assertIsNone(result)
        self.assertEqual(self.now, 24)
        self.assertEqual(len(events), 2)
        self.assertIsNone(events[-1])
        with self.assertRaises(InterruptedError):
            self.monitor(
                [(2, JOIN, None)], 0, Mock(), cancelled=Mock(side_effect=[False, True])
            )

    def test_skip_is_not_a_pass(self):
        requests = []

        def skip(event):
            requests.append(event)
            if event:
                event.set()

        with self.assertRaises(isolation.WorldNotLoaded):
            self.monitor([(5, MENU, None)], skip=skip)
        self.assertIsNone(requests[-1])

    def test_cancel_keeps_completed_findings(self):
        def probe(group, number):
            if number == 4:
                raise InterruptedError()
            return WorldCrash(True, "test.Entry") if "a" in group else None

        report = isolation.minimize(
            ["a", "b"], {}, probe, lambda: False, world=self.check
        )
        self.assertIn("Partial results", report)
        self.assertIn("Individual failure", report)

    def test_same_stage_conflict(self):
        def probe(group, _):
            if {"a.jar", "b.jar"} <= group:
                return WorldCrash(True, "test.Interaction")
            return None

        report = isolation.minimize(
            ["a.jar", "b.jar", "healthy.jar"],
            {},
            probe,
            lambda: False,
            world=self.check,
        )
        self.assertIn("Conflict or joint failure", report)
        self.assertNotIn("healthy.jar", report)

    def test_leaving_is_not_success(self):
        with self.assertRaises(TimeoutError):
            self.monitor(
                [
                    (1, JOIN, None),
                    (8, "[Server thread/INFO]: Tester left the game", None),
                    (17, "", None),
                ]
            )
        with self.assertRaises(TimeoutError):
            self.monitor([(1, JOIN, None), (8, "", 0)])

    def test_two_failures_at_different_stages(self):
        def probe(group, _):
            if "entry" in group:
                return WorldCrash(False, "test.Entry")
            if "play" in group:
                return WorldCrash(True, "test.Play")
            return None

        report = isolation.minimize(
            ["entry", "play", "healthy.jar"], {}, probe, lambda: False, world=self.check
        )
        self.assertEqual(report.count("Individual failure"), 2)
        self.assertIn("Before joining", report)
        self.assertIn("In game", report)
        self.assertNotIn("healthy.jar", report)

    def test_required_worldgen_mod_is_not_a_culprit(self):
        def probe(group, _):
            if "worldgen.jar" not in group:
                raise isolation.WorldNotLoaded()
            return WorldCrash(True, "test.Play") if "bad.jar" in group else None

        report = isolation.minimize(
            ["worldgen.jar", "bad.jar"], {}, probe, lambda: False, world=self.check
        )
        self.assertIn("Individual failure\nbad.jar", report)
        self.assertIn("Inconclusive without worldgen.jar", report)
        self.assertNotIn("Conflict", report)
        self.assertIn("Remaining set passed", report)

    def test_no_blame_when_world_fails_without_mods(self):
        result = isolation.minimize(
            ["a.jar"],
            {},
            lambda *args: WorldCrash(False, "same"),
            lambda: False,
            world=self.check,
        )
        self.assertIn("without mods", result)
        self.assertNotIn("a.jar", result)
