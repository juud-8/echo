"""Echo: what was asked, how it went, how long it took and what it cost.

Kept on this PC only, for the user to read and clear. Passwords, keys and
card numbers are taken out before anything is written.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from . import spending
from .redact import redact
from .safety.outside import secrets_in

KEEP = 300
HIDDEN = "•••"
_WORD = (r"(?:pass ?words?|pass ?codes?|pass ?phrases?|passwort|kennwort|mot de passe|contraseñas?|clave|cvv2?|cvc2?"
         r"|security codes?|(?:api|secret|access|recovery) keys?)")
_VALUE = r"[^\s,;?!.][^\s,;]*"
_AFTER = [re.compile(p, re.I) for p in (
    # "password hunter2", "password: x". Not "password manager" or "password for the bank".
    rf"\b({_WORD}(?:\s*[:=])?\s+|{_WORD}[:=])(?!(?:manager|field|box|page|reset|protected|settings?|and|for|in|into|on|of|from|or|the|my|a"
    rf"|please|then|with|required|is|to|as|e?mails?|generator|screen|prompt|dialog|window|file|list)\b){_VALUE}",
    # "the passcode to use is swordfish"
    rf"\b({_WORD}\b[^.,;:?!]{{0,40}}?\s(?:is|as|to|ist|est|es)\s+)(?!(?:the|a|an|my|use|be|in|on|for|not|wrong|correct|required|log|sign|open)\b){_VALUE}",
    # "pin 4821", "token is ab12": these words mean other things too, so only what has a digit in it.
    rf"\b((?:pin(?: code)?|tokens?|codes?)\b(?:\s+(?:is|to|as))?\s*[:=]?\s*)(?=[^\s,;]*\d){_VALUE}",
)]
_MENTION = re.compile(rf"\b{_WORD}\b", re.I)
_QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|(?<!\w)'[^']*'(?!\w)")


def clean(text: str, limit: int = 300) -> str:
    text = " ".join(redact(str(text or "")).split())
    if _MENTION.search(text):
        text = _QUOTED.sub(HIDDEN, text)
    for p in _AFTER:
        text = p.sub(rf"\1{HIDDEN}", text)
    for s in secrets_in(text):
        text = text.replace(s, HIDDEN)
        if s.isdigit():  # a card number written in groups
            text = re.sub(r"[ -]?".join(s), HIDDEN, text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


class Activity:
    """One open request at a time, the finished ones in activity.jsonl."""

    def __init__(self, folder: Path):
        self.folder, self.path, self.open = folder, folder / "activity.jsonl", None

    def begin(self, text: str, by: str) -> None:
        """`by`: pc, phone, voice or schedule."""
        text = clean(text)
        if not text:
            return
        if self.open is not None:
            if self.open["text"] == text:
                return  # the brain repeats what was typed
            self.end(None, "You changed this request.")
        self.open = {"t": time.time(), "by": by, "text": text}

    def drop(self) -> None:
        """It was not for Echo after all."""
        self.open = None

    def end(self, ok: bool | None, result: str = "") -> dict | None:
        row, self.open = self.open, None
        if row is None:
            return None
        now = time.time()
        usd, _, unknown = spending.spent(row["t"], now, self.folder, job="")
        return self._keep({**row, "ok": ok, "result": clean(result), "secs": round(now - row["t"], 1), "usd": round(usd, 6), "unpriced": unknown,
                           "models": spending.models(row["t"], now, self.folder, job="")})

    def add(self, text: str, by: str, ok: bool | None, result: str, *, job: str = "", began: float = 0.0) -> dict:
        """Something that took no time and no call: a job that was saved, or one that could not run.
        Or with `job`: one that ran in the background, next to the open request."""
        now = time.time()
        began = began or now
        usd, _, unknown = spending.spent(began, now, self.folder, job=job) if job else (0, 0, 0)
        return self._keep({"t": began, "by": by, "text": clean(text), "ok": ok, "result": clean(result), "secs": round(now - began, 1),
                           "usd": round(usd, 6), "unpriced": unknown, "models": spending.models(began, now, self.folder, job=job) if job else []})

    def _keep(self, row: dict) -> dict:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            if self.path.stat().st_size > KEEP * 1000:
                self._write(self.rows(KEEP)[::-1])
        except OSError:
            pass
        return row

    def rows(self, n: int = 50) -> list[dict]:
        """Newest first."""
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()[-n:]
        except OSError:
            return []
        out = []
        for ln in reversed(lines):
            try:
                row = json.loads(ln)
                if isinstance(row, dict) and "text" in row and "t" in row:
                    out.append(row)
            except ValueError:
                continue
        return out

    def _write(self, rows: list[dict]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        os.replace(tmp, self.path)

    def clear(self) -> None:
        """Everything but today's sums, which the daily limit needs (numbers only)."""
        self.path.unlink(missing_ok=True)
        today = spending._file(self.folder, time.time())
        for f in self.folder.glob("spending-*.jsonl"):
            if f != today:
                f.unlink(missing_ok=True)
