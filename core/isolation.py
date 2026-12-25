"""Reproduce startup and in-world failures with disposable game directories."""

import ctypes
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from core.insights import metadata
from core.minecraft_runner import MinecraftRunner
from core.mod_info import READ_ERRORS
from core.mods import jars
from core.world_check import JOINED, LEFT, WorldCrash, copy_world, snapshot
from utils.i18n import tr


class WorldNotLoaded(TimeoutError):
    """A reduced set may be unable to load a modded save at all."""


def failure(log, code):
    # Prefer the specific dependency message over generic errors.
    for pattern in (
        r"(?im)(?:requires .*?which is missing|incompatible mod set!|dependency .*?not found).*",
        r"(?im)(?:caused by: |exception in thread [^ ]+ )([\w.$]+(?:Error|Exception))",
        r"(?im)(?:\[.*?/(?:FATAL|ERROR)\]: )(.{1,160})",
    ):
        matches = re.findall(pattern, log)
        if matches:
            return matches[-1].strip()[:180]
    return f"exit {code}"


def _reduce(current, problem, test):
    """Minimize a failure, trying the same signature before other sub-failures."""
    parts = 2
    while len(current) > 1:
        ordered = sorted(current)
        chunks = [set(ordered[i::parts]) for i in range(parts)]
        candidates = chunks + [current - c for c in chunks] if parts > 2 else chunks
        alternative = None
        for group in candidates:
            subset, result = test(group)
            if not subset < current or not result:
                continue
            if result == problem:
                current = subset
                break
            # A combined loader message can change when one of several broken
            # mods is removed. Keep the smaller, independently failing set.
            if not isinstance(problem, WorldCrash) and (
                alternative is None or len(subset) < len(alternative[0])
            ):
                alternative = (subset, result)
        else:
            if alternative:
                current, problem = alternative
            elif parts >= len(current):
                break
            else:
                parts = min(len(current), parts * 2)
                continue
        parts = 2
    return current, problem


def minimize(files, dependencies, probe, cancelled, *, world=None):
    """Search for multiple failure sets, including overlapping conflicts."""
    all_files = frozenset(files)
    seen = {}
    reports = []
    uncertain = set()
    attempts = 0
    failures = {}
    excluded = set()
    visited = set()
    pending = [all_files]

    def closure(group):
        active = set(group)
        todo = list(group)
        while todo:
            needed = (dependencies.get(todo.pop(), set()) & all_files) - active
            active.update(needed)
            todo.extend(needed)
        return frozenset(active)

    def test(group):
        nonlocal attempts
        if cancelled():
            raise InterruptedError(tr("Зупинено", "Cancelled"))
        key = closure(group)
        if key not in seen:
            attempts += 1
            try:
                seen[key] = probe(key, attempts)
            except WorldNotLoaded as exc:
                if key == all_files:
                    raise
                uncertain.add(key)
                seen[key] = exc
        return key, seen[key]

    def without(group, blocked):
        # If a required library is excluded, its dependents can't run alone.
        return frozenset(f for f in group if not (requires[f] & blocked))

    requires = {f: closure({f}) for f in all_files}
    try:
        _, first = test(all_files)
        if not first:
            if world:
                return tr(
                    "Вхід у світ підтверджено. Збій не повторився.",
                    "Joined the world. The crash did not recur.",
                )
            return tr(
                "З усіма модами гра стартувала. Збій не повторився.",
                "Startup succeeded with all mods. Failure not reproduced.",
            )
        _, base = test([])
        if base and world and first != base:
            uncertain.add(frozenset())
        elif base:
            if world:
                return (
                    tr(
                        "Той самий збій повторився навіть без модів. Перевірте світ, версію гри та завантажувач.",
                        "The same failure occurred without mods. Check the world, game version and loader.",
                    )
                    + "\n"
                    + str(base)
                )
            return (
                tr(
                    "Гра падає навіть без модів. Перевірте Java, завантажувач і конфігурацію.",
                    "Startup fails even without mods. Check Java, loader and configuration.",
                )
                + "\n"
                + base
            )
        while pending:
            if cancelled():
                raise InterruptedError(tr("Зупинено", "Cancelled"))
            active = pending.pop()
            if active in visited:
                continue
            visited.add(active)
            known = next((group for group in failures if group <= active), None)
            if known is None:
                _, problem = test(active)
                if not problem:
                    continue
                if world and (
                    not active
                    or isinstance(problem, WorldNotLoaded)
                    or problem == base
                    or (first.joined and not problem.joined)
                ):
                    uncertain.add(active)
                    continue
                group, reason = _reduce(active, problem, test)
                # Retain shared required libraries in subsequent test runs.
                suspects = frozenset(
                    f
                    for f in group
                    if not any(f in requires[g] and g not in requires[f] for g in group)
                )
                # If removing a mod prevents the world from loading, keep it
                # for subsequent trials instead of declaring it the culprit.
                blocked = set()
                if world:
                    for suspect in suspects:
                        smaller = without(group, {suspect})
                        if seen.get(smaller) is not None:
                            blocked.add(suspect)
                            uncertain.add(smaller)
                    if suspects - blocked:
                        suspects = suspects - blocked
                failures[group] = suspects
                excluded.update(suspects)
                title = (
                    tr("Окремий збій", "Individual failure")
                    if len(suspects) == 1
                    else tr("Конфлікт або спільний збій", "Conflict or joint failure")
                )
                line = f"{len(reports) + 1}. {title}\n" + "\n".join(sorted(suspects))
                dependencies_only = group - suspects - blocked
                if dependencies_only:
                    line += (
                        "\n"
                        + tr("Залежності: ", "Dependencies: ")
                        + ", ".join(sorted(dependencies_only))
                    )
                if blocked:
                    line = (
                        tr("Потребує підтвердження", "Needs verification")
                        + " • "
                        + line
                    )
                    line += (
                        "\n"
                        + tr("Непевний результат без ", "Inconclusive without ")
                        + ", ".join(sorted(blocked))
                    )
                reports.append(line + "\n" + str(reason))
            else:
                suspects = failures[known]
            # Each independent failure left in the pack needs its own pass.
            # For A+B also try removing only A and only B to detect A+C.
            if len(suspects) > 1:
                pending.extend(without(active, {f}) for f in sorted(suspects))
            pending.append(without(active, suspects))
        remaining = without(all_files, excluded)
        _, result = test(remaining)
        note = (
            (
                tr(
                    "Решта збірки пройшла перевірку у світі.",
                    "Remaining set passed the world check.",
                )
                if world
                else tr(
                    "Решта збірки запустилася.", "Remaining set started successfully."
                )
            )
            if result is None
            else tr("Залишився невизначений збій.", "An unresolved failure remains.")
        )
        skipped = all_files - remaining - excluded
        if skipped:
            note += (
                "\n"
                + tr("Пропущені залежні моди: ", "Skipped dependent mods: ")
                + ", ".join(sorted(skipped))
            )
        if uncertain:
            note += "\n" + tr(
                "У частині спроб світ не відкрився або стався інший збій. Для світу можуть бути потрібні вилучені моди.",
                "Some trials could not load the world or produced a different failure. The world may require the removed mods.",
            )
    except InterruptedError:
        if not reports:
            raise
        note = tr(
            "Перевірку зупинено. Результати неповні.", "Check stopped. Partial results."
        )
    except TimeoutError as exc:
        note = tr("Перевірка не завершена. ", "Check incomplete. ") + str(exc)
    return "\n\n".join(reports + [note, tr("Запусків: ", "Launches: ") + str(attempts)])


def stop_game(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        user = ctypes.windll.user32

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def close(hwnd, _):
            pid = ctypes.c_ulong()
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == process.pid and user.IsWindowVisible(hwnd):
                user.PostMessageW(hwnd, 16, 0, 0)
            return True

        user.EnumWindows(close, 0)
    else:
        process.terminate()
    try:
        # Modded integrated servers may still be flushing chunks after the
        # client window closes. Allow the save to finish before forcing exit.
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def _tail(path):
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 256000))
            return stream.read().decode("utf8", "replace")
    except FileNotFoundError:
        return ""


def _crash_reason(folder, log, code):
    # Every trial starts with an empty crash-reports folder.
    for path in sorted((folder / "crash-reports").glob("crash-*.txt"), reverse=True):
        with path.open("rb") as f:
            report = f.read(64000).decode("utf8", "replace")
        errors = re.findall(
            r"(?m)^(?:Caused by: )?([\w.$]+(?:Error|Exception))\b", report
        )
        if errors:
            frames = re.findall(
                r"(?m)^\s+at ([^(\n]+)\(", report.split("Caused by: ")[-1]
            )
            return errors[-1] + (" • " + frames[0] if frames else "")
    return failure(log, code)


def monitor(
    process,
    folder,
    cancelled,
    timeout=150,
    *,
    world=None,
    notify=None,
    confirm=None,
    offer_skip=None,
):
    """Only time spent after joining counts towards a world trial."""
    start = time.monotonic()
    ready = left = last_update = None
    manual = threading.Event()
    skip = threading.Event()
    try:
        if offer_skip:
            offer_skip(skip)
        while True:
            if cancelled():
                raise InterruptedError(tr("Зупинено", "Cancelled"))
            code = process.poll()
            now = time.monotonic()
            log = _tail(folder / "logs/launcher.log")
            if world or not log:
                log = _tail(folder / "logs/latest.log") + "\n" + log
            if world and ready is None and JOINED.search(log):
                ready = now
                if offer_skip:
                    offer_skip(None)
            incompatible = (
                "Incompatible mods found!" in log and "which is missing" in log
            )
            crashed = any((folder / "crash-reports").glob("crash-*.txt"))
            if code is not None or incompatible or crashed:
                if code == 0 and not crashed and not incompatible:
                    raise TimeoutError(
                        tr(
                            "Гру закрито до завершення перевірки.",
                            "Game closed before the check completed.",
                        )
                    )
                reason = _crash_reason(folder, log, code or 1)
                return WorldCrash(ready is not None, reason) if world else reason
            if not world:
                if ready is None and re.search(
                    r"Game took .* seconds to start|Created: .*atlas/(?:gui|blocks)\.png|Sound engine started|OpenAL initialized on device",
                    log,
                ):
                    ready = now
                if ready is not None and now - ready >= 12:
                    return None
            elif ready is None and skip.is_set():
                raise WorldNotLoaded(
                    tr("Світ не відкрився.", "World could not be opened.")
                )
            elif left is not None or LEFT.search(log):
                # A crash can shut down the integrated server before Java exits.
                left = now if left is None else left
                if now - left >= 8:
                    raise TimeoutError(
                        tr(
                            "Вихід зі світу до завершення перевірки. Спробу не зараховано.",
                            "Left the world before the check finished. Trial inconclusive.",
                        )
                    )
            elif ready is not None:
                elapsed = int(now - ready)
                if world.seconds == 0:
                    if last_update is None:
                        notify(
                            tr(
                                "Повторіть дію у світі. Якщо гра працює, натисніть «Без збою».",
                                "Repeat the action in game. If it works, click “No crash”.",
                            )
                        )
                        confirm(manual)
                        last_update = 0
                    if manual.is_set():
                        return None
                elif elapsed >= world.seconds:
                    return None
                elif elapsed != last_update:
                    last_update = elapsed
                    remaining = world.seconds - elapsed
                    notify(
                        tr(
                            f"У світі • ще {remaining} с",
                            f"In game • {remaining} s left",
                        )
                    )
            if ready is None and now - start >= timeout:
                if world:
                    raise WorldNotLoaded(
                        tr(
                            "Вхід у світ не підтверджено.",
                            "World entry was not confirmed.",
                        )
                    )
                raise TimeoutError(
                    tr("Немає підтвердження старту.", "Startup was not confirmed.")
                )
            time.sleep(0.5)
    finally:
        try:
            if confirm and world and not world.seconds:
                confirm(None)
            if offer_skip:
                offer_skip(None)
        finally:
            stop_game(process)


def copy_settings(source, dest):
    for name in (
        "config",
        "defaultconfigs",
        "kubejs",
        "scripts",
        "resourcepacks",
        "shaderpacks",
        "options.txt",
    ):
        item = source / name
        if not item.exists() or item.is_symlink() or item.resolve().parent != source:
            continue
        if item.is_dir():

            def skip(base, children):
                return [
                    n
                    for n in children
                    if (Path(base) / n).is_symlink()
                    or (Path(base) / n).resolve().parent != Path(base)
                ]

            shutil.copytree(item, dest / name, ignore=skip)
        else:
            shutil.copy2(item, dest / name)
    options = dest / "options.txt"
    lines = options.read_text("utf8").splitlines() if options.exists() else []
    lines = [
        line
        for line in lines
        if not line.startswith(
            ("soundCategory_master:", "onboardAccessibility:", "fullscreen:")
        )
    ]
    options.write_text(
        "\n".join(
            lines
            + [
                "soundCategory_master:0.0",
                "onboardAccessibility:false",
                "fullscreen:false",
            ]
        )
        + "\n",
        "utf8",
    )


def run(
    data,
    ram,
    java_options,
    notify,
    cancelled,
    *,
    world=None,
    retries=1,
    resume=False,
    confirm=None,
    offer_skip=None,
):
    source = Path(data["path"]).resolve()
    files = {p.name: p for p in jars(data)}
    if not files:
        return tr("Немає увімкнених модів.", "No enabled mods.")
    owners = {}
    required = {}
    for name, path in files.items():
        try:
            ids, required[name] = metadata(path, data.get("loader_type"))
            owners.update(dict.fromkeys(ids, name))
        except READ_ERRORS:
            continue
    dependencies = {
        name: {owners[k] for k in keys if k in owners}
        for name, keys in required.items()
    }
    with TemporaryDirectory(prefix="ModernMC-test-", ignore_cleanup_errors=True) as tmp:
        from core import storage

        base = Path(tmp)
        storage.require(
            base,
            sum(
                storage.size(source / n)
                for n in (
                    "mods",
                    "config",
                    "resourcepacks",
                    "shaderpacks",
                    "kubejs",
                    "scripts",
                    "defaultconfigs",
                )
            )
            + (
                2 * storage.size(source / "saves" / world.name)
                if world and Path(world.name).name == world.name
                else 0
            ),
        )
        trial = {**data, "path": str(base), "_diagnostic": True}
        notify(tr("Підготовка діагностичної копії", "Preparing a diagnostic copy"))
        if world:
            if world.seconds == 0 and not confirm:
                raise ValueError("Missing confirmation handler")
            notify(tr("Копіювання світу", "Copying world") + f" • {world.name}")
            snapshot(source, base / "snapshot", world, cancelled)
            trial["_world"] = world.name
        java = MinecraftRunner.prepare(
            trial, {"setStatus": lambda s: None}, **java_options
        )

        def probe(group, number):
            notify(
                tr(
                    f"Запуск {number} • модів {len(group)} із {len(files)}",
                    f"Launch {number} • {len(group)} of {len(files)} mods",
                )
            )
            with TemporaryDirectory(dir=base, ignore_cleanup_errors=True) as work:
                folder = Path(work)
                copy_settings(source, folder)
                (folder / "mods").mkdir()
                for name in group:
                    if cancelled():
                        raise InterruptedError(tr("Зупинено", "Cancelled"))
                    shutil.copy2(files[name], folder / "mods" / name)
                if cancelled():
                    raise InterruptedError(tr("Зупинено", "Cancelled"))
                if world:
                    copy_world(
                        base / "snapshot", folder / "saves" / world.name, cancelled
                    )
                    notify(
                        tr(
                            f"Запуск {number} • Якщо з’явиться меню, відкрийте копію «{world.name}».",
                            f"Launch {number} • If the menu appears, open the copy of “{world.name}”.",
                        )
                    )
                process = MinecraftRunner.launch_instance(
                    {**trial, "path": work},
                    world.nickname if world else "ModCheck",
                    ram,
                    java,
                )
                return monitor(
                    process,
                    folder,
                    cancelled,
                    timeout=600 if world else 150,
                    world=world,
                    notify=lambda msg: notify(f"#{number}  •  {msg}"),
                    confirm=confirm,
                    offer_skip=offer_skip if world and number > 1 else None,
                )

        import json

        from core.mods import fingerprint
        from utils.settings import save_json

        checkpoint = source / ".diagnosis.json"
        signature = [
            fingerprint(source / "mods"),
            repr(world),
            data.get("version"),
            data.get("loader_version"),
            retries,
            ram,
        ]
        if world:
            signature.append(
                (source / "saves" / world.name / "level.dat").stat().st_mtime_ns
            )
        signature.append(
            [
                (p.relative_to(source).as_posix(), p.stat().st_mtime_ns)
                for p in sorted((source / "config").rglob("*"))
                if p.is_file()
            ]
        )
        signature = json.loads(json.dumps(signature))
        results = {}
        if resume and checkpoint.is_file():
            saved = json.loads(checkpoint.read_text("utf8"))
            if saved["signature"] == signature:
                results = saved["results"]
        counter = 0

        def repeat(group, number):
            nonlocal counter
            key = json.dumps(sorted(group))
            for i in range(retries):
                counter += 1
                token = key + str(i)
                if token not in results:
                    result = probe(group, counter)
                    results[token] = (
                        [result.joined, result.reason]
                        if isinstance(result, WorldCrash)
                        else result
                    )
                    save_json(checkpoint, {"signature": signature, "results": results})
                value = results[token]
                if value:
                    return WorldCrash(*value) if isinstance(value, list) else value
            return None

        report = minimize(files, dependencies, repeat, cancelled, world=world)
        if (
            not cancelled()
            and tr("Перевірку не завершено", "Check incomplete") not in report
        ):
            checkpoint.unlink(missing_ok=True)
        return (
            (tr("Світ", "World") + f" • {world.name}\n\n" + report) if world else report
        )
