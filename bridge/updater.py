"""Check for updates: compares this install with the latest GitHub release of deegolol/echo and,
when a newer one exists, downloads its EchoSetup.exe and runs it silently (it closes Echo, updates
the files in place and starts Echo again). Keys and models are kept: they live outside the app files
or are skipped when already present."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Callable

REPO = "deegolol/echo"
HERE = Path(__file__).resolve().parent
API = f"https://api.github.com/repos/{REPO}/releases/latest"


def current() -> str:
    try:
        return (HERE / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "0"


def _v(s: str) -> tuple:
    return tuple(int(p) if p.isdigit() else 0 for p in s.lstrip("vV").split("."))


# Dev only (never in the public copy): a local fake release, to watch the update
# card end to end without installing anything.
TEST_API = os.environ.get("ECHO_UPDATE_TEST_API", "")


def installed() -> bool:
    """True when Echo runs from the installer's folder (not a source checkout)."""
    if TEST_API:
        return True
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Echo"
    return HERE.parent.resolve() == base.resolve() and (base / "unins000.exe").is_file()


def latest() -> tuple[str, str | None]:
    req = urllib.request.Request(TEST_API or API, headers={"Accept": "application/vnd.github+json", "User-Agent": "echo-updater"})
    with urllib.request.urlopen(req, timeout=15) as r:
        rel = json.load(r)
    url = next((a["browser_download_url"] for a in rel.get("assets", []) if a.get("name") == "EchoSetup.exe"), None)
    return str(rel.get("tag_name", "")), url


def check() -> dict:
    tag, url = latest()
    cur = current()
    return {"current": cur, "latest": tag.lstrip("vV"), "url": url, "newer": bool(url) and _v(tag) > _v(cur)}


def download(url: str, on_progress: Callable[[int], None]) -> Path:
    dest = Path(tempfile.gettempdir()) / "EchoSetup-update.exe"
    req = urllib.request.Request(url, headers={"User-Agent": "echo-updater"})
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
        size = int(r.headers.get("Content-Length") or 0)
        done = last = 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            done += len(chunk)
            pct = done * 100 // size if size else 0
            if pct != last:
                last = pct
                on_progress(pct)
    if size and done < size:
        raise OSError("the update did not download completely")
    return dest


def run_installer(path: Path) -> None:
    if TEST_API:
        return
    subprocess.Popen([str(path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                     creationflags=0x00000008 | 0x00000200)  # detached, own process group
