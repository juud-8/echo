"""Echo: `read`, the text of the page or document in front (live/pagetext.ps1).

A research step reads a whole review page in ~1 s instead of scrolling it
screenshot by screenshot."""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).with_name("pagetext.ps1")
MAX_CHARS = 7000


def clean(raw: str, limit: int | None = MAX_CHARS) -> tuple[str, str]:
    """(window title, readable text): icon glyphs, blank and repeated lines dropped."""
    lines = raw.replace("\r", "").split("\n")
    title = ""
    if lines and lines[0].startswith("TITLE: "):
        title = lines.pop(0)[7:].strip()
        title = re.sub(r"\s+and \d+ more pages? - .*$|\s+- Personal - Microsoft.*$", "", title)
    out: list[str] = []
    for ln in lines:
        ln = re.sub(r"[\ue000-\uf8ff\u200b-\u200f\ufeff]", "", ln).strip()
        if not re.search(r"\w", ln) or (out and out[-1] == ln):
            continue
        out.append(re.sub(r"\s{2,}", " ", ln))
    text = "\n".join(out)
    if limit is not None and len(text) > limit:
        text = text[:limit].rsplit("\n", 1)[0] + "\n[... more below; scroll down and read again for the rest]"
    return title, text


def part(text: str, start: int, limit: int = MAX_CHARS) -> tuple[str, int]:
    """The piece of a page's whole text from `start` (cut at a line end), and
    where the next `read` goes on. Scrolling does not change what UI Automation
    returns (always the whole page from the top), so a second read continues
    instead (real test 2026-12-21: 15 steps paging through a spec page for the
    weight while every read returned the same top part)."""
    if start >= len(text):
        start = 0
    piece = text[start:start + limit]
    if start + limit < len(text):
        piece = piece.rsplit("\n", 1)[0] if "\n" in piece else piece
    end = start + len(piece)
    head = f"[part from character {start} of {len(text)}]\n" if start else ""
    tail = (f"\n[... {len(text) - end} more characters: read again for the next part, "
            f'or read "word" for just the passages with that word]') if end < len(text) else "\n[end of page]"
    return head + piece + tail, (end if end < len(text) else 0)


def find(text: str, query: str, limit: int = MAX_CHARS, around: int = 350) -> str:
    """The passages of a page's whole text around each place `query` appears
    (case-insensitive; several words: places with any of them)."""
    words = [w for w in re.split(r"\s*\|\s*|\s*,\s*", query.strip()) if w] or [query.strip()]
    spans: list[list[int]] = []
    for w in words:
        for m in re.finditer(re.escape(w), text, re.I):
            a, b = max(0, m.start() - around), min(len(text), m.end() + around)
            if spans and a <= spans[-1][1]:
                spans[-1][1] = max(spans[-1][1], b)
            else:
                spans.append([a, b])
        spans.sort()
    if not spans:
        return f'"{query}" is not on this page (it has {len(text)} characters of text)'
    merged: list[list[int]] = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out, used = [], 0
    for a, b in merged:
        chunk = text[a:b].strip()
        if used + len(chunk) > limit:
            out.append(f"[... {len(merged) - len(out)} more places]")
            break
        out.append(("…" if a else "") + chunk + ("…" if b < len(text) else ""))
        used += len(chunk)
    return f'[{len(merged)} place(s) with "{query}"]\n' + "\n---\n".join(out)


async def read_front(timeout_s: float = 8.0, limit: int | None = MAX_CHARS) -> tuple[str, str]:
    if sys.platform != "win32":
        return "", "read works on Windows only"
    proc = await asyncio.create_subprocess_exec(
        "powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        async with asyncio.timeout(timeout_s):
            raw, _ = await proc.communicate()
    except TimeoutError:
        proc.kill()
        return "", "the page took too long to read"
    title, text = clean(raw.decode("utf-8", "replace"), limit)
    if text in ("NO_DOCUMENT", ""):
        return title, "no readable page or document in front (bring the browser tab forward first)"
    if text == "NO_TEXT":
        return title, "this window does not share its text; read it from the screen instead"
    return title, text


NOTHING = ("no readable page", "this window does not share", "the page took")
LOADING_S = 0.7


async def read_loaded(query: str = "") -> tuple[str, str]:
    """The whole text of the page in front. A page that just opened may share
    no text yet, or only its top, so nothing found means one more look
    (tests/desktop, 2026-12-22: Echo answered without having read the page)."""
    title, text = await read_front(limit=None)
    if text.startswith(NOTHING[0]) or (query and not text.startswith(NOTHING) and find(text, query).startswith(f'"{query}" is not')):
        await asyncio.sleep(LOADING_S)
        later = await read_front(limit=None)
        if not later[1].startswith(NOTHING):
            return later
    return title, text
