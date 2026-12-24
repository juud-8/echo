"""Task window ledger & safe cleanup for Echo.

Tracks ONLY windows, floating notes, and helper apps that Echo itself opened
during a task. Pre-existing user windows are never recorded as closable and
are never touched by cleanup.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

TRANSIENT_APPS = frozenset({
    "calculator",
    "calculatorapp",
    "applicationframehost",
    "explorer",
    "notepad",
    "mspaint",
    "snippingtool",
    "screensketch",
})

_TIDY_CMD_RE = re.compile(
    r"^(?:(?:hey|ok|okay)\s+echo[,\s]+)?(?:please\s+)?"
    r"(?:tidy(?:\s+up)?|clean\s+up|close\s+(?:what\s+you\s+opened|extra\s+(?:windows|boxes)|your\s+(?:windows|boxes|notes))"
    r"|clear\s+(?:the\s+)?(?:boxes|popups|leftovers))[.!?]*$",
    re.I,
)


def classify_tidy_command(text: str) -> bool:
    from .typing_intent import unwrap_conversational

    for candidate in (" ".join((text or "").strip().split()), unwrap_conversational(text)):
        if candidate and len(candidate) <= 96 and _TIDY_CMD_RE.match(candidate):
            return True
    return False


@dataclass(frozen=True)
class OpenedWindow:
    hwnd: int
    app: str
    title: str = ""
    transient: bool = True
    opened_at: float = field(default_factory=time.time)


class WindowLedger:
    """Per-task ledger of Echo-opened helper windows and floating note IDs."""

    def __init__(self) -> None:
        self.pre_existing: set[int] = set()
        self.opened: dict[int, OpenedWindow] = {}
        self.notes: set[str] = set()
        self.restore_hwnd: int = 0

    def begin_task(self, current_hwnds: set[int], foreground_hwnd: int = 0) -> None:
        self.pre_existing = set(current_hwnds)
        self.opened.clear()
        self.notes.clear()
        self.restore_hwnd = int(foreground_hwnd or 0)

    def record_note(self, note_id: str) -> None:
        nid = (note_id or "").strip()
        if nid and nid != "all":
            self.notes.add(nid)

    def clear_note(self, note_id: str) -> None:
        if note_id == "all":
            self.notes.clear()
        else:
            self.notes.discard(note_id)

    def record_window(self, hwnd: int, app: str, title: str = "", *, transient: bool | None = None) -> bool:
        """Record a window only if it did not exist before the task started."""
        if not hwnd or hwnd in self.pre_existing:
            return False
        app_key = re.sub(r"(?i)\.exe$", "", (app or "").strip()).lower()
        is_transient = (app_key in TRANSIENT_APPS) if transient is None else bool(transient)
        self.opened[hwnd] = OpenedWindow(hwnd=hwnd, app=app_key, title=title[:160], transient=is_transient)
        return True

    def closable(self) -> list[OpenedWindow]:
        """Only Echo-opened transient windows that were NOT present before the task."""
        return [
            w for w in self.opened.values()
            if w.transient and w.hwnd not in self.pre_existing
        ]

    def reset(self) -> None:
        self.opened.clear()
        self.notes.clear()


def prune_empty_runs(runs_dir: Path, *, max_age_s: float = 0.0, now: float | None = None) -> int:
    """Remove 0-byte `.jsonl` run logs left behind by aborted/idle starts."""
    if not runs_dir.is_dir():
        return 0
    ts = time.time() if now is None else now
    removed = 0
    for p in runs_dir.glob("*.jsonl"):
        try:
            st = p.stat()
            if st.st_size == 0 and (max_age_s <= 0 or (ts - st.st_mtime) >= max_age_s):
                os.unlink(p)
                removed += 1
        except OSError:
            continue
    return removed
