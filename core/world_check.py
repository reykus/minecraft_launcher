"""Single-player test cases. Never pass the original saves directory to the game."""

import re
from dataclasses import dataclass
from pathlib import Path

from utils.i18n import tr


@dataclass(frozen=True)
class WorldCheck:
    name: str
    seconds: int = 15  # Zero waits for the player's explicit confirmation.
    nickname: str = "ModCheck"


@dataclass(frozen=True)
class WorldCrash:
    joined: bool
    reason: str

    def __str__(self):
        stage = (
            tr("У світі", "In game")
            if self.joined
            else tr("До входу у світ", "Before joining")
        )
        return f"{stage} • {self.reason}"


def _link(path):
    return path.is_symlink() or path.is_junction() or path.resolve() != path


def worlds(source):
    saves = Path(source).resolve() / "saves"
    if _link(saves) or not saves.is_dir():
        return []
    valid = []
    for path in saves.iterdir():
        level = path / "level.dat"
        if not _link(path) and path.is_dir() and not _link(level) and level.is_file():
            valid.append((level.stat().st_mtime_ns, path.name))
    return [name for _, name in sorted(valid, reverse=True)]


def snapshot(source, target, check, cancelled):
    if check.name not in worlds(source):
        raise ValueError(tr("Виберіть доступний світ.", "Select an available world."))
    if check.seconds < 0 or not re.fullmatch(r"[a-zA-Z0-9_]{1,16}", check.nickname):
        raise ValueError(
            tr("Перевірте нікнейм і тривалість.", "Check nickname and duration.")
        )
    world = Path(source).resolve() / "saves" / check.name
    if target.resolve().is_relative_to(world):
        raise ValueError(str(target))
    copy_world(world, target, cancelled)


def copy_world(source, target, cancelled):
    """Refuse redirects and partial copies. Never reuse a previous trial's writes."""
    if cancelled():
        raise InterruptedError(tr("Зупинено", "Cancelled"))
    if _link(source):
        raise ValueError(tr("Посилання у світі", "Link in world") + f" • {source.name}")
    if source.is_dir():
        target.mkdir(parents=True)
        for path in source.iterdir():
            if path.name.lower() != "session.lock":
                copy_world(path, target / path.name, cancelled)
    elif source.is_file():
        with source.open("rb") as src, target.open("xb") as dest:
            while chunk := src.read(1024 * 1024):
                if cancelled():
                    raise InterruptedError(tr("Зупинено", "Cancelled"))
                dest.write(chunk)
    else:
        raise ValueError(str(source))


JOINED = re.compile(
    r"(?im)^(?!.*\[CHAT\]).*?\[Server thread/[^\]]+\].*?"
    r"(?: logged in with entity id | joined the game\b)"
)
LEFT = re.compile(
    r"(?im)^(?!.*\[CHAT\]).*?\[Server thread/[^\]]+\].*?"
    r"(?: left the game\b|Stopping (?:singleplayer |integrated )?server\b)"
)
