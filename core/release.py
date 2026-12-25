"""Manual Windows updates from the project's published GitHub releases."""

import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import requests

from utils.i18n import tr

VERSION = "1.1.0"
REPO = "reykus/minecraft_launcher"
API = f"https://api.github.com/repos/{REPO}/releases/latest"


def check():
    response = requests.get(API, timeout=(5, 15))
    if response.status_code == 404:
        raise ValueError(
            tr(
                "Реліз не опубліковано або репозиторій недоступний",
                "Release unpublished or repository unavailable",
            )
        )
    response.raise_for_status()
    info = response.json()
    tag = info["tag_name"]
    if not re.fullmatch(r"v?\d+\.\d+\.\d+", tag):
        raise ValueError(
            tr(
                "Версію релізу неможливо порівняти. Очікується тег vX.Y.Z",
                "Cannot compare release. Expected tag vX.Y.Z",
            )
            + " • "
            + tag
        )
    if tuple(map(int, tag.lstrip("v").split("."))) <= tuple(
        map(int, VERSION.split("."))
    ):
        return None
    for item in info["assets"]:
        if (
            item["name"] == "ModernMCLauncher.exe"
            and 0 < item.get("size", 0) < 1024**3
            and item["browser_download_url"]
            == f"https://github.com/{REPO}/releases/download/{tag}/ModernMCLauncher.exe"
            and re.fullmatch("sha256:[0-9a-f]{64}", item.get("digest") or "")
        ):
            return tag, item
    raise ValueError(tr("Немає EXE з SHA-256", "Missing EXE with SHA-256"))


def fetch(item, folder):
    with requests.get(
        item["browser_download_url"], stream=True, timeout=(6, 60)
    ) as response:
        response.raise_for_status()
        if urlparse(response.url).scheme != "https":
            raise ValueError("HTTPS")
        with tempfile.NamedTemporaryFile(
            dir=folder, delete=False, suffix=".pending"
        ) as f:
            path = Path(f.name)
            try:
                for chunk in response.iter_content(262144):
                    f.write(chunk)
                    if f.tell() > item["size"]:
                        raise ValueError("Size")
                f.close()
                with path.open("rb") as stream:
                    sha = hashlib.file_digest(stream, "sha256").hexdigest()
                    stream.seek(0)
                    if (
                        path.stat().st_size != item["size"]
                        or stream.read(2) != b"MZ"
                        or "sha256:" + sha != item["digest"]
                    ):
                        raise ValueError("EXE / SHA-256")
                return path, sha
            except BaseException:
                f.close()
                path.unlink(missing_ok=True)
                raise


def schedule(item=None):
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        raise ValueError(
            tr(
                "Встановлення доступне у Windows EXE",
                "Installation requires Windows EXE",
            )
        )
    exe = Path(sys.executable)
    previous = exe.with_suffix(".previous.exe")
    if item:
        source, sha = fetch(item, exe.parent)
    else:
        source = previous
        sha = previous.with_suffix(".sha256").read_text().strip()
        if not source.is_file():
            raise FileNotFoundError(str(source))
    script = """
 $ErrorActionPreference='Stop'
 function Get-LauncherDigest($file) {
 $alg=[System.Security.Cryptography.SHA256]::Create()
 $stream=[IO.File]::OpenRead($file)
 try {return [BitConverter]::ToString($alg.ComputeHash($stream)).Replace('-','')}
 finally {$stream.Dispose();$alg.Dispose()}
 }
 $exe=$env:MC_EXE
 $backup=$env:MC_BACKUP
 $source=$env:MC_SOURCE
 try {
 Wait-Process -Id ([int]$env:MC_PID) -Timeout 90 -ErrorAction SilentlyContinue
 if ((Get-LauncherDigest $source) -ne $env:MC_HASH) { throw 'SHA-256' }
 $copy=$backup+'.tmp'
 [IO.File]::Copy($source,$copy,$true)
 $oldHash=Get-LauncherDigest $exe
 for ($n=0; $n -lt 30; $n++) {
 try { [IO.File]::Replace($copy,$exe,$backup); break } catch { Start-Sleep -Milliseconds 500 }
 }
 if ([IO.File]::Exists($copy)) {throw 'Update failed'}
 [IO.File]::WriteAllText([IO.Path]::ChangeExtension($backup,'sha256'),$oldHash)
 if ($source -ne $backup) {[IO.File]::Delete($source)}
 } catch { [IO.File]::WriteAllText($exe+'.error.txt',[string]$_) }
 """
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        creationflags=subprocess.CREATE_NO_WINDOW,
        env=dict(
            os.environ,
            MC_EXE=str(exe),
            MC_PID=str(os.getpid()),
            MC_SOURCE=str(source),
            MC_BACKUP=str(previous),
            MC_HASH=sha,
        ),
    )
