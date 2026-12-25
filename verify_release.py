"""Opt-in live matrix. Only use trusted packs and a disposable copy of a world."""

import argparse
import json
import tempfile
import time
import traceback
import zipfile
from pathlib import Path
from unittest.mock import patch

from core import isolation, mods, pack_updates, world_check
from core.instance_manager import InstanceManager
from core.minecraft_runner import MinecraftRunner


def setup(manager, case):
    if "archive" not in case:
        if "release" in case:
            raise ValueError("A release requires an archive")
        return manager.create_instance(
            "Test",
            case["version"],
            case.get("loader", "Vanilla"),
            case.get("build", ""),
        )
    archive = Path(case["archive"])
    with zipfile.ZipFile(archive) as z:
        expected = {
            i["path"]: i["hashes"]["sha512"].lower()
            for i in json.loads(z.read("modrinth.index.json"))["files"]
            if (i.get("env") or {}).get("client", "required") == "required"
            and i["path"].endswith(".jar")
        }
    name = mods.import_pack(manager, archive, "Test", print)
    folder = Path(manager.directory, name)
    for path, digest in expected.items():
        if mods.digest(mods.pack_path(folder, path)) != digest:
            raise ValueError(f"Incomplete import: {path}")
    return manager.get_all_instances()[0]


def play(data, case, phase, seconds):
    folder = Path(data["path"])
    before = mods.fingerprint(folder / "mods")
    enabled = sum(name.endswith(".jar") for name in before)
    if enabled < case.get("minimum_mods", int("archive" in case)):
        raise ValueError(f"Only {enabled} enabled JARs")
    world = "Test-" + phase
    dest = folder / "saves" / world
    world_check.copy_world(Path(case["world"]).resolve(), dest, lambda: False)
    level = dest / "level.dat"
    original = mods.digest(level)
    (folder / "logs/latest.log").unlink(missing_ok=True)
    trial = dict(data, _diagnostic=True, _world=world)
    java = MinecraftRunner.prepare(trial, {"setStatus": print})
    with patch("requests.sessions.Session.request", side_effect=OSError("offline")):
        MinecraftRunner.prepare(trial, {"setStatus": print})
    proc = MinecraftRunner.launch_instance(
        trial, "ModCheck", case.get("ram", 4096), java
    )
    error = isolation.monitor(
        proc,
        folder,
        lambda: False,
        timeout=600,
        world=world_check.WorldCheck(world, seconds),
        notify=print,
    )
    if error or proc.returncode:
        raise RuntimeError(str(error or proc.returncode))
    if not level.stat().st_size or mods.digest(level) == original:
        raise RuntimeError("World save was not confirmed")
    if mods.fingerprint(folder / "mods") != before:
        raise RuntimeError("Mod list changed during launch")
    print(
        trial["launch_version_id"], phase, enabled, "JARs", seconds, "s OK", flush=True
    )


def rollback(data):
    # Background helpers can finish writing configs just after the JVM exits.
    # Only retry a stale preflight, never a transaction that has begun writing.
    for attempt in range(3):
        try:
            return pack_updates.apply(pack_updates.prepare_rollback(data), print)
        except pack_updates.StalePlan as error:
            if attempt == 2:
                raise
            print(error)
            time.sleep(2)


def run_case(case, seconds):
    seconds = case.get("seconds", seconds)
    if type(seconds) is not int or seconds < 1:
        raise ValueError("seconds must be a positive integer")
    with tempfile.TemporaryDirectory(
        prefix="ModernMC-release-", ignore_cleanup_errors=True
    ) as tmp:
        manager = InstanceManager(tmp)
        data = setup(manager, case)
        folder = Path(data["path"])
        (folder / "options.txt").write_text(
            "soundCategory_master:0.0\nsoundCategory_music:0.0\nfullscreen:false\n"
            "onboardAccessibility:false\nrenderDistance:4\nsimulationDistance:5\n"
            "maxFps:30\npauseOnLostFocus:false\n"
        )
        if "release" not in case:
            play(data, case, "initial", seconds)
            return
        initial = mods.fingerprint(folder / "mods")
        if sum(name.endswith(".jar") for name in initial) < case.get("minimum_mods", 1):
            raise ValueError("Too few mods before update")
        target = next(
            (
                v
                for v in pack_updates.newer_versions(data)
                if v["id"] == case["release"]
            ),
            None,
        )
        if not target:
            raise ValueError(f"Release unavailable: {case['release']}")
        plan = pack_updates.prepare(data, target, print)
        try:
            if plan.conflicts:
                raise ValueError(str(plan.conflicts))
            expected = mods.fingerprint(plan.stage / "mods")
            pack_updates.apply(plan, print)
        finally:
            plan.close()
        try:
            if mods.fingerprint(folder / "mods") != expected:
                raise ValueError("Updated mods differ from the staged release")
            play(manager.get_all_instances()[0], case, "updated", seconds)
        finally:
            rollback(manager.get_all_instances()[0])
            if mods.fingerprint(folder / "mods") != initial:
                raise ValueError("Rollback mismatch")
            play(manager.get_all_instances()[0], case, "rollback", seconds)


def run_matrix(cases, seconds):
    if not isinstance(cases, list) or not cases:
        raise ValueError("Expected a non-empty list of scenarios")
    failed = []
    for number, case in enumerate(cases, 1):
        print(f"Case {number}/{len(cases)}", flush=True)
        try:
            run_case(case, seconds)
        except Exception:  # noqa: BLE001 - report the traceback and continue the matrix
            failed.append(number)
            traceback.print_exc()
    print(f"Passed {len(cases) - len(failed)}/{len(cases)}, failures {failed}")
    return int(bool(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("matrix", type=Path)
    parser.add_argument("--seconds", type=int, default=1800)
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("--seconds must be positive")
    raise SystemExit(
        run_matrix(json.loads(args.matrix.read_text("utf-8-sig")), args.seconds)
    )
