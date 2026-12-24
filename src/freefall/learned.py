"""What Echo learned to do by itself: requests that worked, kept as named steps, and
tasks the user showed it once ("watch me ..."). One file on this PC, in the data folder.

The brain adds and replays them (live/workflows.py), the panel lists and forgets them
(bridge/skills.py), so this needs the standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from .app_notes import AppStore

SCHEMA_VERSION = 1
MOST = 64
# Windows names a program by its file; people and `open` use these.
APPS = {
    "explorer": "File Explorer", "msedge": "Microsoft Edge", "chrome": "Google Chrome", "winword": "Word",
    "powerpnt": "PowerPoint", "olk": "Outlook", "code": "Visual Studio Code", "mspaint": "Paint", "obs64": "OBS Studio",
    "ms-teams": "Microsoft Teams", "windowsterminal": "Terminal", "onenote": "OneNote", "taskmgr": "Task Manager",
    "snippingtool": "Snipping Tool", "acrobat": "Adobe Acrobat",
}


def folder() -> Path:
    """Where the brain keeps its data unless a config file says otherwise (config.data_dir)."""
    return Path(os.environ.get("FREEFALL_DATA_DIR", "").strip() or Path.home() / ".freefall").expanduser()


def app_name(app: str) -> str:
    app = str(app or "").strip()
    return APPS.get(app.lower()) or (app if app != app.lower() else app.capitalize())


def place(title: str) -> str:
    """A mark for the document or page a window shows, to know it again. The name itself is not kept."""
    name = re.sub(r"^[*•●\s]+|\(\d+\)|\s+and \d+ more\b.*$", "", str(title or ""))
    name = re.split(r"\s+[-–—]\s+", name.strip())[0].strip().casefold()
    return hashlib.sha256(name.encode()).hexdigest()[:16] if name else ""


def key(wf: dict[str, Any]) -> str:
    """The same for the same skill in every process (its `id` is not)."""
    return hashlib.sha1(f"{wf.get('app')}|{str(wf.get('intent')).casefold()}".encode()).hexdigest()[:12]


def shown(wf: dict[str, Any]) -> str:
    """Its request, with a gap where the user says something else each time."""
    return re.sub(r"\{\w+\}", "…", str(wf.get("intent") or "")).strip()


def values(wf: dict[str, Any], rest: str | None) -> list[str] | None:
    """What the user said after the name of a taught skill, one for each gap; None: not enough."""
    n = len(wf.get("params") or [])
    said = [v.strip() for v in (rest or "").split(",", n - 1)] if n else []
    return said if len(said) == n and all(said) else None


def how_to_say(wf: dict[str, Any]) -> str:
    labels = [str(x) for x in wf.get("labels") or []]
    return f"{shown(wf)}: {', '.join(labels)}" if labels else shown(wf)


class Learned(AppStore):
    """The personal store: workflows.json in the data folder."""

    def __init__(self, root: str | Path | None = None):
        super().__init__(Path(root or folder()) / "workflows.json")

    def read_personal(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
            return []
        wfs = data.get("workflows")
        return [w for w in wfs if isinstance(w, dict)] if isinstance(wfs, list) else []

    def _write_personal(self, workflows: list[dict[str, Any]]) -> None:
        # Full: what the user showed Echo stays, the oldest it learned by itself goes.
        room = MOST - sum(1 for w in workflows if w.get("taught"))
        kept = []
        for w in workflows:
            if w.get("taught") or room > 0:
                kept.append(w)
                room -= not w.get("taught")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": SCHEMA_VERSION, "store": "personal", "workflows": kept[:MOST]}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def forget(self, which: str) -> bool:
        with self._locked():
            have = self.read_personal()
            left = [w for w in have if key(w) != which]
            if len(left) == len(have):
                return False
            self._write_personal(left)
        return True

    def rename(self, which: str, new_name: str) -> bool:
        clean_name = " ".join((new_name or "").strip().split())[:80]
        if not clean_name:
            return False
        with self._locked():
            have = self.read_personal()
            changed = False
            for w in have:
                if key(w) == which:
                    w["name"] = clean_name
                    w["task"] = clean_name
                    changed = True
                    break
            if changed:
                self._write_personal(have)
        return changed

    def update_step(self, which: str, index: int, new_step: str) -> bool:
        step = (new_step or "").strip()
        if not step or "\n" in step:
            return False
        with self._locked():
            have = self.read_personal()
            for w in have:
                if key(w) == which:
                    steps = list(w.get("steps") or [])
                    if 0 <= index < len(steps):
                        steps[index] = step
                        w["steps"] = steps
                        self._write_personal(have)
                        return True
                    return False
        return False

    def delete_step(self, which: str, index: int) -> bool:
        with self._locked():
            have = self.read_personal()
            for w in have:
                if key(w) == which:
                    steps = list(w.get("steps") or [])
                    if len(steps) > 1 and 0 <= index < len(steps):
                        steps.pop(index)
                        w["steps"] = steps
                        self._write_personal(have)
                        return True
                    return False
        return False

    def taught(self, request: str) -> tuple[dict[str, Any], list[str] | None] | None:
        """The task the user showed under this name, and what they said for its gaps (None: too little)."""
        if not isinstance(request, str) or "\n" in request:
            return None
        for wf in self.read_personal():
            if not wf.get("taught") or not isinstance(wf.get("pattern"), str):
                continue
            try:
                m = re.fullmatch(wf["pattern"], request.strip())
            except re.error:
                continue
            if m and (wf.get("params") or not m["rest"]):
                return wf, values(wf, m["rest"])
        return None
