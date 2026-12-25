"""Opt-in repair of the ModernFix class audit on affected instances only."""

import re
import tempfile
from pathlib import Path

from utils.i18n import tr

SETTING = re.compile(
    rb"(?m)^([ \t]*mixin\.perf\.clear_mixin_classinfo[ \t]*=[ \t]*)true(?=[ \t]*\r?$)"
)


def _file(data):
    root = Path(data["path"]).resolve()
    path = root / "config" / "modernfix-mixins.properties"
    if path.resolve() != path or path.is_symlink():
        raise ValueError(str(path))
    return path


def audit_failed(log):
    lines = [line for line in log.splitlines() if "[CHAT]" not in line]
    return any("Could not force-load " in line for line in lines) and any(
        "org.embeddedt.modernfix.util.ClassInfoManager.doClear(" in line
        for line in lines
    )


def offer(data, log):
    if not audit_failed(log):
        return None
    try:
        path = _file(data)
        if path.stat().st_size > 1024 * 1024:
            return None
        content = path.read_bytes()
    except (OSError, ValueError):
        return None
    return content if SETTING.search(content) else None


def repair(data, original):
    path = _file(data)
    history = path.parent.parent / ".mod-history"
    if history.resolve() != history or history.is_symlink():
        raise ValueError(str(history))
    if not original or not SETTING.search(original) or path.read_bytes() != original:
        raise ValueError(
            tr(
                "Налаштування змінилися. Повторіть діагностику.",
                "Settings changed. Run diagnostics again.",
            )
        )
    history.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="modernfix-", dir=history))
    backup = folder / path.name
    backup.write_bytes(original)
    replacement = folder / "replacement.tmp"
    replacement.write_bytes(SETTING.sub(rb"\g<1>false", original))
    replacement.replace(path)
    return backup
