"""Echo: a flight recorder for the planner, on the user's own PC only.

With ECHO_RECORD_DIR set (the Echo bridge sets it when ECHO_RECORD=1), every
planner step of a task is kept in its own folder:

    <dir>/<YYYY-MM-DD>/<HHMMSS>-<goal words>/
        steps.jsonl      one line per step: what the planner was told, what it
                         answered, the lines it chose, thinking, image size, ms
        step-NN.jpg      the exact screenshot the planner saw at that step

Nothing is sent anywhere; it is for improving Echo from real use. API keys
never reach the planner, so they never reach this folder either. Off unless
the variable is set; a failure here never stops a task.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

_lock = threading.Lock()
_tasks: dict[str, tuple[Path, int, float]] = {}  # goal -> (folder, steps so far, last use)
_NEW_AFTER_S = 120.0  # the same goal again after this long is a new task


def _root() -> Path | None:
    d = os.environ.get("ECHO_RECORD_DIR", "").strip()
    return Path(d) if d else None


def _slug(goal: str) -> str:
    words = re.sub(r"[^A-Za-z0-9 ]+", " ", goal.split("\n")[0]).split()[:7]
    return "-".join(words).lower()[:60] or "task"


def _folder(goal: str) -> tuple[Path, int] | None:
    root = _root()
    if root is None:
        return None
    key = goal.split("\n")[0].strip()
    now = time.time()
    with _lock:
        got = _tasks.get(key)
        if got is None or now - got[2] > _NEW_AFTER_S:
            t = time.localtime(now)
            folder = root / time.strftime("%Y-%m-%d", t) / f"{time.strftime('%H%M%S', t)}-{_slug(key)}"
            folder.mkdir(parents=True, exist_ok=True)
            got = (folder, 0, now)
        folder, n, _ = got
        _tasks[key] = (folder, n + 1, now)
        return folder, n + 1


def planner_step(goal: str, system: str, text: str, frame, raw: str, **meta) -> None:
    """One planner look: the screenshot it saw, its prompt and its reply."""
    try:
        got = _folder(goal)
        if got is None:
            return
        folder, n = got
        jpeg = getattr(frame, "jpeg", None)
        if jpeg:
            (folder / f"step-{n:02d}.jpg").write_bytes(jpeg)
        row = {
            "step": n,
            "at": time.strftime("%H:%M:%S"),
            "goal": goal,
            "image": f"step-{n:02d}.jpg" if jpeg else None,
            "image_wh": f"{getattr(frame, 'width', 0)}x{getattr(frame, 'height', 0)}",
            "prompt": text,
            "reply": raw,
            **meta,
        }
        if n == 1:
            (folder / "system-prompt.txt").write_text(system, encoding="utf-8")
        with open(folder / "steps.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def note_confirm(what: str, reason: str, risk=None) -> None:
    """A safety question Echo asked, and why (into the newest task's folder)."""
    try:
        root = _root()
        if root is None:
            return
        with _lock:
            newest = max(_tasks.values(), key=lambda v: v[2], default=None)
        folder = newest[0] if newest else root
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "confirms.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.strftime("%H:%M:%S"), "what": what[:300], "reason": reason[:300],
                                "risk": risk}, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 - recording never breaks a task
        pass
