"""Specialist agent team coordinator with an exclusive desktop UI lease.

Keeps multi-agent execution clean and safe on a single Windows desktop:
- At most ONE agent holds the mouse/keyboard/foreground lease (`hands`) at a time.
- Up to 3 headless `worker` agents can run in parallel (`background.py`).
- `front_desk`, `researcher`, `curator`, and `verifier` stay non-intrusive.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

MAX_WORKERS = 3


@dataclass(frozen=True)
class AgentRole:
    id: str
    label: str
    summary: str
    needs_ui: bool = False
    read_only: bool = False


ROLES: tuple[AgentRole, ...] = (
    AgentRole("front_desk", "Front Desk", "Voice, routing, quick answers, and status narration."),
    AgentRole("hands", "Screen Operator", "Clicks, types, and drives live desktop apps (exclusive UI lease).", needs_ui=True),
    AgentRole("worker", "Background Worker", "Runs headless file.* and MCP tool jobs without touching your mouse (up to 3)."),
    AgentRole("researcher", "Researcher", "Read-only memory, page-text, and lookup specialist.", read_only=True),
    AgentRole("curator", "Night-Shift Curator", "Turns repeated/failed runs into draft skills and memory notes.", read_only=True),
    AgentRole("verifier", "Verifier", "Checks real file/window results before Echo says Done.", read_only=True),
)

ROLE_MAP = {r.id: r for r in ROLES}

_FILE_ONLY_RE = re.compile(
    r"\b(?:move|copy|rename|organize|sort|list|mkdir|create folder|make a folder|write file)\b.*\b(?:desktop|documents|downloads|pictures|music|videos|folder|files?)\b",
    re.I,
)
_RESEARCH_RE = re.compile(
    r"^(?:show me|walk me through|how do i|where is|what does|summari[sz]e|research|look up|find out|remember)\b",
    re.I,
)
_CURATOR_RE = re.compile(r"\b(?:run curator|self[- ]improve|audit my runs|review my tasks)\b", re.I)


def classify_role(goal: str, *, advisor_mode: bool = False, headless_only: bool = False) -> str:
    text = " ".join((goal or "").strip().split())
    if _CURATOR_RE.search(text):
        return "curator"
    if advisor_mode:
        return "researcher"
    if headless_only:
        return "worker"
    if _RESEARCH_RE.search(text):
        return "researcher"
    if _FILE_ONLY_RE.search(text):
        return "worker"
    return "hands"


class TeamCoordinator:
    """Tracks the exclusive UI lease and active specialist tasks."""

    def __init__(self, max_workers: int = MAX_WORKERS) -> None:
        self.max_workers = max_workers
        self.ui_holder: tuple[str, str, float] | None = None  # (role_id, task_label, since)
        self.workers: dict[str, tuple[str, float]] = {}  # task_id -> (label, since)
        self.last_curator_run: float = 0.0

    def try_acquire_ui(self, role_id: str, task_label: str, *, now: float | None = None) -> bool:
        if self.ui_holder is not None and self.ui_holder[0] != role_id:
            return False
        self.ui_holder = (role_id, task_label[:120], time.time() if now is None else now)
        return True

    def release_ui(self, role_id: str | None = None) -> None:
        if self.ui_holder is None:
            return
        if role_id is None or self.ui_holder[0] == role_id:
            self.ui_holder = None

    def register_worker(self, task_id: str, label: str, *, now: float | None = None) -> bool:
        if len(self.workers) >= self.max_workers and task_id not in self.workers:
            return False
        self.workers[task_id] = (label[:120], time.time() if now is None else now)
        return True

    def finish_worker(self, task_id: str) -> None:
        self.workers.pop(task_id, None)

    def snapshot(self) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for r in ROLES:
            state = "Idle"
            tone = ""
            if r.id == "hands" and self.ui_holder is not None:
                state = f"Active: {self.ui_holder[1]}"
                tone = "wait"
            elif r.id == "worker" and self.workers:
                state = f"{len(self.workers)}/{self.max_workers} running"
                tone = "ok"
            elif r.id == "curator" and self.last_curator_run:
                state = f"Last run: {time.strftime('%Y-%m-%d %H:%M', time.localtime(self.last_curator_run))}"
                tone = "ok"
            elif r.id == "front_desk":
                state = "Ready"
                tone = "ok"
            rows.append({
                "id": r.id,
                "label": r.label,
                "summary": r.summary,
                "state": state,
                "tone": tone,
            })
        return rows
