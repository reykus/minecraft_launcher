import hashlib
import re
import shutil
import threading
import time
from pathlib import Path

import requests

from utils.settings import DATA_DIR

state = threading.local()


def batch(files):
    state.total = sum(f.get("size", f.get("fileSize", 0)) for f in files)
    state.done = 0
    state.start = time.monotonic()
    state.network = 0
    state.last = 0


def selected(files):
    optional = [
        i["path"]
        for i in files
        if "path" in i and (i.get("env") or {}).get("client") == "optional"
    ]
    chosen = state.choose(optional) if optional and hasattr(state, "choose") else set()
    return [
        i
        for i in files
        if (i.get("env") or {}).get("client") not in ("unsupported", "optional")
        or i.get("path") in chosen
    ]


def tick(count=0, net=True):
    if not hasattr(state, "report"):
        return
    state.check()
    while state.pause.is_set():
        time.sleep(0.15)
        state.check()
        state.start += 0.15
    state.done += count
    if net:
        state.network += count
    now = time.monotonic()
    if now - state.last < 0.25 and state.done < state.total:
        return
    state.last = now
    speed = state.network / max(0.01, now - state.start)
    remaining = max(0, state.total - state.done)
    eta = str(round(remaining / speed)) if speed and state.total else "?"
    total = f"{state.total / 1048576:.1f}" if state.total else "?"
    state.report(
        f"{state.done / 1048576:.1f} / {total} MiB   •   {speed / 1048576:.2f} MiB/s   •   ~{eta} s"
    )


def fetch(url, path, sha, headers):
    if not re.fullmatch("[a-fA-F0-9]{128}", sha):
        raise ValueError("SHA-512")
    if not hasattr(state, "total"):
        batch([])
    before = state.done
    for attempt in range(3):
        try:
            return _transfer(url, path, sha, headers)
        except requests.HTTPError as error:
            if (
                error.response is None
                or error.response.status_code not in (408, 500, 502, 503, 504)
                or attempt == 2
            ):
                raise
        except (
            requests.ConnectionError,
            requests.Timeout,
            requests.exceptions.ChunkedEncodingError,
        ):
            if attempt == 2:
                raise
        # A resumed response credits its offset again. Keep actual network
        # traffic for the speed estimate, but count completed bytes only once.
        state.done = before
        for _ in range(5 * (attempt + 1)):
            tick()
            time.sleep(0.1)


def _transfer(url, path, sha, headers):
    cache = Path(DATA_DIR, "partial")
    cache.mkdir(exist_ok=True)
    from core.storage import require

    part = cache / (sha.lower() + ".part")
    if part.is_symlink():
        raise ValueError(str(part))
    offset = part.stat().st_size if part.exists() else 0
    tick()
    with requests.get(
        url,
        headers={**headers, **({"Range": f"bytes={offset}-"} if offset else {})},
        stream=True,
        timeout=(8, 40),
    ) as response:
        if response.status_code == 416 and offset:
            part.unlink()
            return _transfer(url, path, sha, headers)
        response.raise_for_status()
        require(cache, int(response.headers.get("Content-Length", 0)))
        if response.status_code == 206:
            if not response.headers.get("Content-Range", "").startswith(
                f"bytes {offset}-"
            ):
                raise ValueError("Range")
            tick(offset, False)
        else:
            offset = 0
        with part.open("ab" if offset else "wb") as stream:
            for chunk in response.iter_content(262144):
                stream.write(chunk)
                if stream.tell() > 1024**3:
                    raise ValueError("File > 1 GiB")
                tick(len(chunk))
    with part.open("rb") as stream:
        if hashlib.file_digest(stream, "sha512").hexdigest() != sha.lower():
            invalid = True
        else:
            invalid = False
    if invalid:
        part.unlink()
        raise ValueError("SHA-512 • " + path.name)
    with part.open("rb") as src, path.open("xb") as dest:
        shutil.copyfileobj(src, dest)
    part.unlink()
