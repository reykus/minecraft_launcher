import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

import requests

from core import activation, mods
from core.mod_info import describe
from test_mod_tools import release


def write(path, key, deps=None, version="1.0", **attrs):
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "fabric.mod.json",
            json.dumps(
                {
                    "id": key,
                    "name": key,
                    "version": version,
                    "depends": deps or {},
                    **attrs,
                }
            ),
        )
    return path


class ActivationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.data = {"path": str(root), "version": "1.21.1", "loader_type": "Fabric"}
        self.folder = root / "mods"
        self.folder.mkdir()
        self.app = write(
            self.folder / "app.jar.disabled",
            "app",
            {"base": "0.6.x", "java": ">=21", "minecraft": "1.21"},
        )
        self.lib = write(self.folder / "base.jar.disabled", "base", version="0.6.13")
        self.manual = write(self.folder / "manual.jar", "unrelated", {"unknown": "*"})

    def inspect(self):
        self.files = {p: describe(p) for p in mods.mod_files(self.data)}
        self.before = mods.fingerprint(self.folder)
        return {p: None for p in self.files}

    def test_enable_indirect_cycle_ignores_optional_and_unrelated_missing(self):
        write(self.lib, "base", {"helper": "*"}, "0.6.13", suggests={"ignored": "*"})
        helper = write(
            self.folder / "extra.jar.disabled",
            "util",
            {"app": "*"},
            provides=["helper"],
        )
        known = self.inspect()
        plan = activation.plan(self.data, self.files, {self.app}, known)
        self.assertEqual(plan.paths, {self.app, self.lib, helper})
        self.assertEqual(plan.downloads, [])
        self.assertEqual(self.before, mods.fingerprint(self.folder))

    def test_active_alias_avoids_redundant_enable_offline(self):
        write(self.manual, "already-on", provides=["base"])
        self.inspect()
        with patch.object(mods, "identify_paths", side_effect=requests.ConnectionError):
            plan = activation.plan(self.data, self.files, {self.app}, {})
        self.assertEqual(plan.paths, {self.app})

    def test_platform_only_dependency_is_activated(self):
        write(self.app, "app")
        known = self.inspect()
        known[self.app] = release("app", 1)
        known[self.lib] = release("lib", 1)
        known[self.app]["dependencies"] = [
            {"dependency_type": "required", "project_id": "lib", "version_id": "lib1"}
        ]
        plan = activation.plan(self.data, self.files, {self.app}, known)
        self.assertEqual(plan.paths, {self.app, self.lib})

    def test_incompatible_local_version_is_not_switched_on(self):
        write(self.lib, "base", version="0.8.13")
        known = self.inspect()
        with self.assertRaisesRegex(ValueError, "base"):
            activation.plan(self.data, self.files, {self.app}, known)
        self.assertEqual(self.before, mods.fingerprint(self.folder))

    def missing(self):
        self.lib.unlink()
        known = self.inspect()
        bad, good = release("base", 3), release("base", 2)
        good["version_number"] = "mc1.21.1-0.6.13-fabric"
        bad["version_number"] = "mc1.21.1-0.8.13-fabric"
        good["files"][0].update(url="jar", hashes={"sha512": "expected"})
        with patch.object(mods, "versions", return_value=[bad, good]):
            plan = activation.plan(self.data, self.files, {self.app}, known)
        self.assertEqual(plan.downloads, [good])
        self.assertEqual(self.before, mods.fingerprint(self.folder))
        return plan

    def test_activation_with_download_is_one_undo(self):
        plan = self.missing()
        with patch.object(
            mods,
            "download",
            side_effect=lambda url, p, h: write(p, "base", version="0.6.13"),
        ):
            activation.install(self.data, self.files, plan, Mock())
        self.assertEqual(
            set(mods.fingerprint(self.folder)), {"app.jar", "base-2.jar", "manual.jar"}
        )
        self.assertEqual(mods.last_action(self.data), "activate")
        mods.undo(self.data)
        self.assertEqual(self.before, mods.fingerprint(self.folder))

    def test_damaged_download_and_incorrect_project_leave_mods_intact(self):
        plan = self.missing()
        for fake in (
            OSError("interrupted"),
            lambda u, p, h: write(p, "wrong"),
            lambda u, p, h: write(p, "base", version="0.7.1"),
        ):
            with (
                patch.object(mods, "download", side_effect=fake),
                self.assertRaises((ValueError, OSError)),
            ):
                activation.install(self.data, self.files, plan, Mock())
            self.assertEqual(self.before, mods.fingerprint(self.folder))
            self.assertIsNone(mods.last_action(self.data))

    def test_cancel_before_commit_preserves_disabled_mod(self):
        plan = self.missing()
        with self.assertRaises(InterruptedError):
            activation.install(
                self.data, self.files, plan, Mock(), Mock(side_effect=InterruptedError)
            )
        self.assertEqual(self.before, mods.fingerprint(self.folder))

    def test_unknown_dependency_does_not_download_search_hits(self):
        self.lib.unlink()
        known = self.inspect()
        with (
            patch.object(mods, "versions", return_value=[]),
            self.assertRaisesRegex(ValueError, "base"),
        ):
            activation.plan(self.data, self.files, {self.app}, known)
        self.assertEqual(self.before, mods.fingerprint(self.folder))

    def test_missing_dependency_also_needs_a_disabled_library(self):
        self.lib.unlink()
        helper = write(self.folder / "helper.jar.disabled", "helper")
        known = self.inspect()
        known[helper] = release("helper", 1)
        version = release("base", 1)
        version["version_number"] = "0.6.13"
        version["dependencies"] = [
            {"dependency_type": "required", "project_id": "helper", "version_id": None}
        ]
        with patch.object(mods, "versions", return_value=[version]):
            plan = activation.plan(self.data, self.files, {self.app}, known)
        self.assertEqual(plan.paths, {self.app, helper})
        self.assertEqual(plan.downloads, [version])
