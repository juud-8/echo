"""Night-Shift Curator: idle-time self-improvement drafts from real run logs.

Analyzes Echo's local activity history (repeated successes, repeated failures,
and slow runs) and stages actionable *drafts* for the user to approve or
dismiss:
- `skill_idea`: a successful request repeated 2+ times that isn't saved yet
- `fix_tip`: a request that failed or timed out repeatedly, ready to turn into
  an app tip or memory lesson

Safety invariant: the curator NEVER edits safety gates, prompts, or live code
silently. Everything lands in `drafts/` for human review (or promotion into
MemoryStore / Skills once approved).
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .memory import MemoryStore
from .safety.outside import orders

_NORM_RE = re.compile(r"[^a-z0-9 ]+")


def default_folder() -> Path:
    raw = os.environ.get("ECHO_CURATOR_DIR", "").strip()
    return Path(raw) if raw else Path.home() / ".freefall" / "curator"


def _norm(text: str) -> str:
    return " ".join(_NORM_RE.sub(" ", (text or "").lower()).split())


@dataclass
class Draft:
    id: str
    kind: str  # "skill_idea" | "fix_tip" | "memory"
    title: str
    summary: str
    suggestion: str
    evidence_count: int
    created: float
    status: str = "pending"  # "pending" | "approved" | "dismissed"


class Curator:
    def __init__(self, folder: Path | None = None):
        self.folder = Path(folder) if folder is not None else default_folder()

    @property
    def drafts_dir(self) -> Path:
        return self.folder / "drafts"

    def _save(self, draft: Draft) -> None:
        self.drafts_dir.mkdir(parents=True, exist_ok=True)
        path = self.drafts_dir / f"{draft.id}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(draft), indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def list_drafts(self, *, status: str = "pending") -> list[Draft]:
        if not self.drafts_dir.is_dir():
            return []
        out: list[Draft] = []
        for p in self.drafts_dir.glob("*.json"):
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                d = Draft(**raw)
            except (OSError, ValueError, TypeError):
                continue
            if status == "all" or d.status == status:
                out.append(d)
        return sorted(out, key=lambda d: d.created, reverse=True)

    def run_pass(
        self,
        activity_rows: list[dict[str, Any]],
        *,
        existing_skill_names: set[str] | None = None,
        slow_s: float = 25.0,
        now: float | None = None,
    ) -> list[Draft]:
        """Inspect recent activity rows and stage new drafts without duplicating existing ones."""
        ts = time.time() if now is None else now
        skills = {_norm(s) for s in (existing_skill_names or set())}
        seen_titles = {_norm(d.title) for d in self.list_drafts(status="all")}

        ok_counts: Counter[str] = Counter()
        fail_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        slow_rows: dict[str, list[float]] = defaultdict(list)
        original_text: dict[str, str] = {}

        for row in activity_rows:
            text = str(row.get("text") or "").strip()
            key = _norm(text)
            if not key or len(key) < 4 or orders(text):
                continue
            original_text.setdefault(key, text[:120])
            ok = row.get("ok")
            secs = float(row.get("secs") or 0.0)
            if ok is True:
                ok_counts[key] += 1
                if secs >= slow_s:
                    slow_rows[key].append(secs)
            elif ok is False:
                fail_rows[key].append(row)

        created: list[Draft] = []
        for key, count in ok_counts.items():
            if count < 2 or key in skills:
                continue
            title = f"Save skill: {original_text[key][:60]}"
            if _norm(title) in seen_titles:
                continue
            d = Draft(
                id=uuid.uuid4().hex[:10],
                kind="skill_idea",
                title=title,
                summary=f"Succeeded {count} times recently and is not a saved skill yet.",
                suggestion=f'Say "watch me {original_text[key][:50]}" once so Echo replays it locally with zero planner cost.',
                evidence_count=count,
                created=ts,
            )
            self._save(d)
            created.append(d)
            seen_titles.add(_norm(title))

        for key, rows in fail_rows.items():
            if len(rows) < 2:
                continue
            title = f"Fix repeated failure: {original_text[key][:50]}"
            if _norm(title) in seen_titles:
                continue
            last_res = str(rows[0].get("result") or "")[:140]
            d = Draft(
                id=uuid.uuid4().hex[:10],
                kind="fix_tip",
                title=title,
                summary=f"Failed {len(rows)} times. Last note: {last_res or 'no detail recorded'}",
                suggestion="Review the trace or add an app tip / MCP tool so Echo avoids repeating this failure.",
                evidence_count=len(rows),
                created=ts,
            )
            self._save(d)
            created.append(d)
            seen_titles.add(_norm(title))

        for key, times in slow_rows.items():
            avg_s = sum(times) / len(times)
            title = f"Speed up slow task: {original_text[key][:50]}"
            if _norm(title) in seen_titles:
                continue
            d = Draft(
                id=uuid.uuid4().hex[:10],
                kind="fix_tip",
                title=title,
                summary=f"Succeeded but averaged {avg_s:.0f} s across {len(times)} slow run(s).",
                suggestion="Consider saving this as a skill, using file.*/MCP tools directly, or checking Turbo mode.",
                evidence_count=len(times),
                created=ts,
            )
            self._save(d)
            created.append(d)
            seen_titles.add(_norm(title))

        return created

    def approve(self, draft_id: str, memory: MemoryStore | None = None) -> Draft | None:
        d = self._get(draft_id)
        if d is None:
            return None
        d.status = "approved"
        self._save(d)
        if memory is not None:
            memory.remember(
                f"{d.title} — {d.summary} {d.suggestion}",
                kind="lesson",
                source="verified_run",
                tags=["curator", d.kind],
                title=d.title,
            )
        return d

    def dismiss(self, draft_id: str) -> Draft | None:
        d = self._get(draft_id)
        if d is None:
            return None
        d.status = "dismissed"
        self._save(d)
        return d

    def _get(self, draft_id: str) -> Draft | None:
        path = self.drafts_dir / f"{draft_id}.json"
        if not path.is_file():
            return None
        try:
            return Draft(**json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None
