"""Local Markdown + YAML frontmatter memory store (Obsidian-vault compatible).

Works standalone in `~/.freefall/memory/` or points directly at an existing
Obsidian vault folder (`ECHO_OBSIDIAN_VAULT` or ModeStore `obsidian_vault`).
Every note is plain UTF-8 Markdown with YAML frontmatter and `[[wikilinks]]`,
so it stays human-readable, editable, and Git-friendly.

Untrusted-text safety: anything arriving from outside (web pages, emails,
documents, MCP tool outputs) or matching `safety/outside.py:orders()` is placed
into `_quarantine/` instead of permanent memory. It is never injected into the
planner prompt unless the user explicitly approves it.
"""

from __future__ import annotations

import math
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .redact import redact
from .safety.outside import orders

KINDS = ("preference", "fact", "project", "lesson")
_KIND_DIRS = {
    "preference": "facts",
    "fact": "facts",
    "project": "projects",
    "lesson": "lessons",
}
_WORD_RE = re.compile(r"[a-z0-9]{2,}")
_STOP = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "about",
    "what", "when", "where", "your", "have", "has", "was", "were", "are",
    # Words most requests have: sharing one says nothing about what the request is about.
    "to", "in", "on", "of", "at", "by", "up", "so", "if", "or", "as", "an", "be", "is", "it", "do", "we", "us", "me",
    "my", "am", "go", "no", "can", "you", "please", "will", "would", "could", "should", "how", "who", "why", "all",
    "any", "some", "more", "not", "but", "its", "our", "them", "they", "then", "there", "here", "out", "off", "over",
    "just", "also", "get", "set", "put", "new", "one", "use", "make", "show", "open", "find", "tell",
})
# A note that may hold a secret stays on this PC, whatever the request says.
_SECRET_RE = re.compile(
    r"\b(?:pass(?:word|code|phrase)|pin|api[ _-]?key|token|secret|(?:pairing|recovery|security|door|alarm) code)s?\b",
    re.I,
)
_REMEMBER_CMD_RE = re.compile(
    r"^(?:(?:hey|ok|okay)\s+echo[,\s]+)?(?:please\s+)?"
    r"(?:remember(?:\s+that)?|save\s+to\s+memory|note\s+to\s+memory)\s*[:,]?\s+(?P<body>.+)$",
    re.I | re.S,
)


def default_folder(obsidian_vault: str = "") -> Path:
    vault = (obsidian_vault or os.environ.get("ECHO_OBSIDIAN_VAULT", "")).strip()
    if vault:
        return Path(vault) / "EchoMemory"
    raw = os.environ.get("ECHO_MEMORY_DIR", "").strip()
    return Path(raw) if raw else Path.home() / ".freefall" / "memory"


def classify_remember_command(text: str) -> str | None:
    """Return the fact text if the user asked Echo to remember something."""
    from .typing_intent import unwrap_conversational

    for candidate in (" ".join((text or "").strip().split()), unwrap_conversational(text)):
        if not candidate or len(candidate) > 400:
            continue
        m = _REMEMBER_CMD_RE.match(candidate)
        if m:
            body = m.group("body").strip().strip('"').strip("'")
            if len(body) >= 3:
                return body
    return None


def _tokens(text: str) -> list[str]:
    return [w for w in _WORD_RE.findall((text or "").lower()) if w not in _STOP]


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (s[:42].strip("-") or "note")


@dataclass(frozen=True)
class MemoryNote:
    id: str
    title: str
    text: str
    kind: str
    source: str
    created: float
    tags: tuple[str, ...]
    path: Path
    quarantined: bool = False


def _format_note(note_id: str, title: str, text: str, kind: str, source: str, created: float, tags: list[str]) -> str:
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(created))
    tag_list = ", ".join(t.strip() for t in tags if t.strip())
    return (
        "---\n"
        f"id: {note_id}\n"
        f"kind: {kind}\n"
        f"source: {source}\n"
        f"created: {ts}\n"
        f"epoch: {round(created, 3)}\n"
        f"tags: [{tag_list}]\n"
        "---\n\n"
        f"# {title}\n\n"
        f"{text.strip()}\n"
    )


def _parse_note(path: Path, *, quarantined: bool = False) -> MemoryNote | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    meta: dict[str, str] = {}
    body = raw
    if raw.startswith("---\n"):
        end = raw.find("\n---\n", 4)
        if end != -1:
            for ln in raw[4:end].splitlines():
                if ":" in ln:
                    k, _, v = ln.partition(":")
                    meta[k.strip().lower()] = v.strip()
            body = raw[end + 5:].strip()
    title = path.stem
    lines = body.splitlines()
    if lines and lines[0].startswith("# "):
        title = lines[0][2:].strip()
        body = "\n".join(lines[1:]).strip()
    try:
        created = float(meta.get("epoch", path.stat().st_mtime))
    except (ValueError, OSError):
        created = 0.0
    tags_raw = meta.get("tags", "").strip("[]")
    tags = tuple(t.strip() for t in tags_raw.split(",") if t.strip())
    return MemoryNote(
        id=meta.get("id") or path.stem,
        title=title[:100],
        text=body[:2000],
        kind=meta.get("kind", "fact"),
        source=meta.get("source", "user"),
        created=created,
        tags=tags,
        path=path,
        quarantined=quarantined,
    )


class MemoryStore:
    def __init__(self, folder: Path | None = None):
        self.folder = Path(folder) if folder is not None else default_folder()

    def remember(
        self,
        text: str,
        *,
        kind: str = "fact",
        source: str = "user",
        tags: list[str] | None = None,
        title: str = "",
        now: float | None = None,
    ) -> MemoryNote:
        clean_text = " ".join((text or "").strip().split())[:2000]
        if not clean_text:
            raise ValueError("Memory text cannot be empty.")
        kind = kind if kind in KINDS else "fact"
        ts = time.time() if now is None else now
        note_id = uuid.uuid4().hex[:10]
        title = (title or clean_text[:60]).strip()
        quarantined = source not in ("user", "verified_run") or bool(orders(clean_text))
        subdir = "_quarantine" if quarantined else _KIND_DIRS[kind]
        target_dir = self.folder / subdir
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / f"{_slug(title)}-{note_id}.md"
        content = _format_note(note_id, title, clean_text, kind, source, ts, list(tags or []))
        tmp = path.with_suffix(".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
        return MemoryNote(
            id=note_id, title=title, text=clean_text, kind=kind,
            source=source, created=ts, tags=tuple(tags or []), path=path, quarantined=quarantined,
        )

    def _iter_notes(self, *, quarantined: bool = False) -> list[MemoryNote]:
        if not self.folder.is_dir():
            return []
        roots = [self.folder / "_quarantine"] if quarantined else [self.folder / d for d in ("facts", "projects", "lessons")]
        out: list[MemoryNote] = []
        for r in roots:
            if not r.is_dir():
                continue
            for p in r.glob("*.md"):
                n = _parse_note(p, quarantined=quarantined)
                if n is not None:
                    out.append(n)
        return sorted(out, key=lambda n: n.created, reverse=True)

    def recent(self, limit: int = 20) -> list[MemoryNote]:
        return self._iter_notes(quarantined=False)[:max(0, limit)]

    def quarantined(self, limit: int = 20) -> list[MemoryNote]:
        return self._iter_notes(quarantined=True)[:max(0, limit)]

    def approve(self, note_id: str) -> MemoryNote | None:
        note = next((n for n in self._iter_notes(quarantined=True) if n.id == note_id), None)
        if note is None:
            return None
        dest_dir = self.folder / _KIND_DIRS.get(note.kind, "facts")
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / note.path.name
        content = _format_note(note.id, note.title, note.text, note.kind, "user", note.created, list(note.tags))
        dest.write_text(content, encoding="utf-8")
        note.path.unlink(missing_ok=True)
        return _parse_note(dest, quarantined=False)

    def forget(self, note_id: str) -> bool:
        for q in (False, True):
            for n in self._iter_notes(quarantined=q):
                if n.id == note_id:
                    n.path.unlink(missing_ok=True)
                    return True
        return False

    def search(self, query: str, *, limit: int = 5, now: float | None = None) -> list[MemoryNote]:
        q_tokens = set(_tokens(query))
        if not q_tokens:
            return self.recent(limit)
        ts = time.time() if now is None else now
        scored: list[tuple[float, MemoryNote]] = []
        for n in self._iter_notes(quarantined=False):
            doc_tokens = _tokens(f"{n.title} {n.text} {' '.join(n.tags)}")
            if not doc_tokens:
                continue
            overlap = sum(1 for t in q_tokens if t in doc_tokens)
            if not overlap:
                continue
            age_days = max(0.0, (ts - n.created) / 86400.0)
            recency = 1.0 / (1.0 + age_days / 30.0)
            score = overlap / math.sqrt(len(doc_tokens)) + 0.15 * recency
            scored.append((score, n))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [n for _, n in scored[:max(0, limit)]]

    def prompt_context(self, query: str, *, limit: int = 5, max_chars: int = 1200) -> str:
        """The notes that share a word with the request, as lines for the planner, or "".

        Read again here: a note on disk may have been edited since it was saved.
        """
        if not _tokens(query):
            return ""  # search() would hand back the newest notes, whatever they are about
        hits = [
            n for n in self.search(query, limit=50)
            if not orders(f"{n.title}\n{n.text}") and not _SECRET_RE.search(f"{n.title} {n.text}")
        ][:limit]
        lines, used = [], 0
        for n in hits:
            line = f"- [{n.kind}] {redact(' '.join(n.text.split()))[:220]}"
            if used + len(line) > max_chars:
                break
            lines.append(line)
            used += len(line)
        return "\n".join(lines)


def for_planner(goal: str) -> str:
    """What the user asked Echo to remember that fits this request, for the planner prompt, or ""."""
    from .modes import ModeStore

    store = MemoryStore(default_folder(ModeStore().load().get("obsidian_vault", "")))
    found = store.prompt_context(goal)
    if not found:
        return ""
    return "The user asked you to remember these before. Use one only if this request needs it:\n" + found
