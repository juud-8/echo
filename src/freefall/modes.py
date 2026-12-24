"""Echo mode presets, settings persistence, and per-session trust grants.

Presets gather knobs that were previously spread across environment variables
(thinking effort, read-only/headless flags, auto-tidy, escalation, daily
spending cap, and local-only routing) into one clear choice in the bar and on
the phone.

Safety invariant: NO mode disables prompt-injection checks (`safety/outside.py`)
for untrusted web pages, emails, documents, or external MCP tool outputs.
`handsoff` relaxes only user-requested local friction (for example, trusted
apps or tools you explicitly whitelisted for this session).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ModeSpec:
    id: str
    label: str
    summary: str
    thinking: str = "low"  # "off" | "low" | "medium" | "high"
    read_only: bool = False
    headless_only: bool = False
    local_only: bool = False
    relax_local_confirms: bool = False
    auto_tidy: bool = False
    daily_limit_usd: float | None = None
    escalate_after: int = 2  # stuck steps before router bumps to stronger model
    terse: bool = False
    verify_done: bool = False
    primary_tier: str = "fast"  # "fast" | "strong" | "local"


MODES: dict[str, ModeSpec] = {
    "balanced": ModeSpec(
        id="balanced",
        label="Balanced",
        summary="Fast planner with low thinking, normal checks, and automatic escalation when stuck.",
        thinking="low",
        escalate_after=2,
        primary_tier="fast",
    ),
    "turbo": ModeSpec(
        id="turbo",
        label="Turbo",
        summary="Fastest and cheapest: thinking off, terse replies, auto-tidy on.",
        thinking="off",
        auto_tidy=True,
        escalate_after=3,
        terse=True,
        primary_tier="fast",
    ),
    "careful": ModeSpec(
        id="careful",
        label="Careful",
        summary="Stronger model with medium thinking and extra verification before saying done.",
        thinking="medium",
        escalate_after=1,
        verify_done=True,
        primary_tier="strong",
    ),
    "handsoff": ModeSpec(
        id="handsoff",
        label="Hands-off",
        summary="Fewer prompts on your own local apps and vetted tools; untrusted screen text still asks.",
        thinking="low",
        relax_local_confirms=True,
        auto_tidy=True,
        escalate_after=2,
        primary_tier="fast",
    ),
    "advisor": ModeSpec(
        id="advisor",
        label="Advisor",
        summary="Read-only: answers, reads, and points on screen without clicking or typing.",
        thinking="low",
        read_only=True,
        escalate_after=2,
        primary_tier="fast",
    ),
    "private": ModeSpec(
        id="private",
        label="Private",
        summary="Local or private Tailscale GPU endpoint only. Zero third-party cloud API calls.",
        thinking="off",
        local_only=True,
        escalate_after=99,
        primary_tier="local",
    ),
    "background": ModeSpec(
        id="background",
        label="Background",
        summary="Headless file and MCP tool jobs only. Never steals your mouse or keyboard.",
        thinking="low",
        headless_only=True,
        auto_tidy=True,
        escalate_after=2,
        primary_tier="fast",
    ),
    "budget": ModeSpec(
        id="budget",
        label="Budget",
        summary="Cheap-first routing with a $0.25/day cap and auto-tidy enabled.",
        thinking="off",
        auto_tidy=True,
        daily_limit_usd=0.25,
        escalate_after=4,
        terse=True,
        primary_tier="fast",
    ),
}

DEFAULT_MODE = "balanced"
PRIVATE = "Private mode is on, so I send nothing to a cloud model. Pick another mode for this: right-click the cloud, then Modes."

_MODE_ALIASES: dict[str, str] = {
    "balanced": "balanced",
    "default": "balanced",
    "normal": "balanced",
    "turbo": "turbo",
    "fast": "turbo",
    "speed": "turbo",
    "careful": "careful",
    "deep": "careful",
    "thorough": "careful",
    "hands-off": "handsoff",
    "hands off": "handsoff",
    "handsoff": "handsoff",
    "autonomous": "handsoff",
    "adult": "handsoff",
    "power": "handsoff",
    "advisor": "advisor",
    "read-only": "advisor",
    "read only": "advisor",
    "readonly": "advisor",
    "private": "private",
    "offline": "private",
    "local": "private",
    "background": "background",
    "headless": "background",
    "quiet": "background",
    "budget": "budget",
    "cheap": "budget",
    "saver": "budget",
}

_MODE_CMD_RE = re.compile(
    r"^(?:(?:hey|hi|ok|okay)\s+echo[,\s]+|(?:echo)[,\s]+)?"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+|go\s+ahead\s+and\s+)?"
    r"(?:(?:switch|change|set|go|turn|put(?:\s+(?:it|yourself))?)"
    r"\s+(?:to|into|in|on)?\s*(?:the\s+)?(?P<name>hands[- ]off|read[- ]only|[a-z]+)\s+mode"
    r"|(?P<direct>hands[- ]off|read[- ]only|turbo|careful|deep|advisor|private|offline|background|budget|balanced|normal)\s+mode)"
    r"(?:[,\s]+(?:for\s+me|please|echo|right\s+now))*[.!?]*$",
    re.I,
)


def resolve_mode(name: str | None) -> ModeSpec:
    if not name:
        return MODES[DEFAULT_MODE]
    key = _MODE_ALIASES.get(name.strip().lower(), DEFAULT_MODE)
    return MODES[key]


def classify_mode_command(text: str) -> str | None:
    """Return canonical mode id if `text` is a short mode-switch command."""
    from .typing_intent import unwrap_conversational

    for candidate in (" ".join((text or "").strip().split()), unwrap_conversational(text)):
        if not candidate or len(candidate) > 96:
            continue
        m = _MODE_CMD_RE.match(candidate)
        if m:
            raw = (m.group("name") or m.group("direct") or "").strip().lower()
            if hit := _MODE_ALIASES.get(raw):
                return hit
        if hit := _MODE_ALIASES.get(candidate.removesuffix(" mode").strip().lower()):
            if candidate.lower().endswith(" mode"):
                return hit
    return None


def env_for_mode(mode: ModeSpec) -> dict[str, str]:
    """Environment overrides that align the brain/providers with `mode`."""
    env = {
        "ECHO_MODE": mode.id,
        "ECHO_PLAN_THINKING": mode.thinking,
        "FREEFALL_ANTHROPIC_THINKING": mode.thinking,
        "ECHO_AUTO_TIDY": "1" if mode.auto_tidy else "0",
        "ECHO_READ_ONLY": "1" if mode.read_only else "0",
        "ECHO_HEADLESS_ONLY": "1" if mode.headless_only else "0",
        "ECHO_LOCAL_ONLY": "1" if mode.local_only else "0",
    }
    if mode.local_only:
        env["ECHO_PLAN_CLOUD"] = "never"
    return env


@dataclass
class SessionTrust:
    """Temporary, in-memory trust grants scoped to this Echo session only."""

    apps: set[str] = field(default_factory=set)
    domains: set[str] = field(default_factory=set)
    tools: set[str] = field(default_factory=set)

    def grant(self, kind: str, value: str) -> bool:
        val = (value or "").strip().lower()
        if not val or len(val) > 120:
            return False
        bucket = {"app": self.apps, "domain": self.domains, "tool": self.tools}.get(kind)
        if bucket is None:
            return False
        bucket.add(val)
        return True

    def revoke(self, kind: str, value: str) -> bool:
        val = (value or "").strip().lower()
        bucket = {"app": self.apps, "domain": self.domains, "tool": self.tools}.get(kind)
        if bucket is None or val not in bucket:
            return False
        bucket.remove(val)
        return True

    def clear(self) -> None:
        self.apps.clear()
        self.domains.clear()
        self.tools.clear()

    def is_trusted(self, kind: str, value: str) -> bool:
        val = (value or "").strip().lower()
        bucket = {"app": self.apps, "domain": self.domains, "tool": self.tools}.get(kind)
        return bool(bucket and val in bucket)

    def summary(self) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for kind, bucket in (("app", self.apps), ("domain", self.domains), ("tool", self.tools)):
            for v in sorted(bucket):
                out.append({"kind": kind, "value": v})
        return out


def default_folder() -> Path:
    raw = os.environ.get("ECHO_MODE_DIR", "").strip()
    return Path(raw) if raw else Path.home() / ".freefall" / "mode"


class ModeStore:
    """Persists active mode, auto-tidy flag, remote GPU URL, and Obsidian vault path."""

    def __init__(self, folder: Path | None = None):
        self.folder = Path(folder) if folder is not None else default_folder()

    @property
    def path(self) -> Path:
        return self.folder / "mode.json"

    def load(self) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "active": DEFAULT_MODE,
            "auto_tidy": False,
            "remote_gpu_url": "",
            "remote_gpu_model": "",
            "obsidian_vault": "",
        }
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return defaults
        if not isinstance(data, dict):
            return defaults
        mode = resolve_mode(str(data.get("active", DEFAULT_MODE)))
        return {
            "active": mode.id,
            "auto_tidy": bool(data.get("auto_tidy", mode.auto_tidy)),
            "remote_gpu_url": str(data.get("remote_gpu_url", "") or "").strip()[:300],
            "remote_gpu_model": str(data.get("remote_gpu_model", "") or "").strip()[:160],
            "obsidian_vault": str(data.get("obsidian_vault", "") or "").strip()[:400],
        }

    def save(self, state: dict[str, Any]) -> dict[str, Any]:
        self.folder.mkdir(parents=True, exist_ok=True)
        mode = resolve_mode(str(state.get("active", DEFAULT_MODE)))
        clean = {
            "active": mode.id,
            "auto_tidy": bool(state.get("auto_tidy", mode.auto_tidy)),
            "remote_gpu_url": str(state.get("remote_gpu_url", "") or "").strip()[:300],
            "remote_gpu_model": str(state.get("remote_gpu_model", "") or "").strip()[:160],
            "obsidian_vault": str(state.get("obsidian_vault", "") or "").strip()[:400],
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(clean, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        return clean

    def current_mode(self) -> ModeSpec:
        return resolve_mode(self.load()["active"])

    def set_mode(self, mode_id: str) -> ModeSpec:
        state = self.load()
        mode = resolve_mode(mode_id)
        state["active"] = mode.id
        state["auto_tidy"] = mode.auto_tidy
        self.save(state)
        return mode

    def update(self, **fields: Any) -> dict[str, Any]:
        state = self.load()
        state.update(fields)
        return self.save(state)


def private() -> bool:
    """May nothing go to a cloud model right now? The mode file says it, wherever the mode was changed."""
    if os.environ.get("ECHO_MODE_DIR", "").strip():
        return ModeStore().current_mode().local_only
    return os.environ.get("ECHO_LOCAL_ONLY") == "1"


def follow() -> None:
    """Make this program do what the mode file says: the menu, a typed command and the phone change only the file.
    Without Echo's mode folder (plain Freefall) nothing changes."""
    if not os.environ.get("ECHO_MODE_DIR", "").strip():
        return
    mode = ModeStore().current_mode()
    if mode.id == os.environ.get("ECHO_MODE"):
        return
    env, was_private = env_for_mode(mode), os.environ.get("ECHO_LOCAL_ONLY") == "1"
    if mode.local_only and not was_private:
        os.environ["ECHO_PLAN_CLOUD_OWN"] = os.environ.get("ECHO_PLAN_CLOUD", "always")
    elif was_private and not mode.local_only:  # back to what the user had before Private turned the cloud off
        env["ECHO_PLAN_CLOUD"] = os.environ.pop("ECHO_PLAN_CLOUD_OWN", "") or "always"
    os.environ.update(env)
