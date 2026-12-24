"""Cost-aware model escalation router.

Starts on the fast/cheap tier for everyday desktop actions, and escalates to a
stronger model only when a task gets genuinely complex or gets stuck after
`mode.escalate_after` consecutive failed/no-progress steps.

Respects `private` mode (never routes to third-party cloud APIs) and the user's
daily spending limit (never escalates past the cap).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from . import modes, spending
from .modes import ModeSpec

FAST_ORDER = (
    ("anthropic", "anthropic:claude-haiku-5-5"),
    ("openai", "openai:gpt-6-luna"),
    ("deepseek", "deepseek:deepseek-flash"),
    ("openrouter", "openrouter:anthropic/claude-haiku-5.5"),
)

STRONG_ORDER = (
    ("anthropic", "anthropic:claude-sonnet-5-6"),
    ("openrouter", "openrouter:anthropic/claude-sonnet-5.6"),
    ("openai", "openai:gpt-6-luna"),
    ("deepseek", "deepseek:deepseek-flash"),
)

# Tasks that routinely benefit from a stronger planner on step 1 in balanced/careful mode.
COMPLEX_RE = re.compile(
    r"\b(?:debug|refactor|architect|multi[- ]step|compare\s+(?:all|\d+|several)|"
    r"build\s+a\s+full|audit|diagnose|troubleshoot|blender|after\s*effects|premiere)\b",
    re.I,
)


@dataclass(frozen=True)
class RouteChoice:
    spec: str
    tier: str  # "local" | "fast" | "strong" | "blocked"
    reason: str
    escalated: bool = False


def _first_available(order: tuple[tuple[str, str], ...], available_vendors: set[str]) -> str | None:
    for vendor, spec in order:
        if vendor in available_vendors:
            return spec
    return None


def pick(
    goal: str,
    mode: ModeSpec,
    available_vendors: set[str],
    *,
    stuck_steps: int = 0,
    spent_today: float = 0.0,
    daily_limit: float | None = None,
    local_spec: str = "",
) -> RouteChoice:
    """Choose the best model spec for the current turn."""
    if mode.local_only:
        if local_spec:
            return RouteChoice(spec=local_spec, tier="local", reason="Private mode: using configured local/remote GPU model.")
        if "llamacpp" in available_vendors or "ollama" in available_vendors:
            fallback = "llamacpp:local" if "llamacpp" in available_vendors else "ollama:local"
            return RouteChoice(spec=fallback, tier="local", reason="Private mode: local server only.")
        return RouteChoice(spec="", tier="blocked", reason="Private mode is on, but no local or Tailscale GPU model URL is set.")

    cap = daily_limit if daily_limit is not None else mode.daily_limit_usd
    near_cap = cap is not None and cap > 0 and spent_today >= cap * 0.85

    fast = _first_available(FAST_ORDER, available_vendors)
    strong = _first_available(STRONG_ORDER, available_vendors)

    if mode.primary_tier == "strong" and strong and not near_cap:
        return RouteChoice(spec=strong, tier="strong", reason=f"{mode.label} mode prefers the stronger model.")

    if stuck_steps >= mode.escalate_after and strong and not near_cap and mode.id != "budget":
        return RouteChoice(
            spec=strong,
            tier="strong",
            reason=f"Escalated after {stuck_steps} stuck step{'s' if stuck_steps != 1 else ''}.",
            escalated=True,
        )

    if COMPLEX_RE.search(goal or "") and strong and mode.id in ("balanced", "careful") and not near_cap:
        return RouteChoice(
            spec=strong,
            tier="strong",
            reason="Complex request routed to the stronger model.",
            escalated=True,
        )

    if fast:
        why = "Near daily budget cap; staying on the fast/cheap tier." if near_cap else f"{mode.label} mode starts on the fast tier."
        return RouteChoice(spec=fast, tier="fast", reason=why)

    if local_spec:
        return RouteChoice(spec=local_spec, tier="local", reason="No cloud API key found; using local/remote GPU endpoint.")

    return RouteChoice(spec="", tier="blocked", reason="No planner API key or local GPU endpoint is configured.")


# ---------------------------------------------------------------- what the planner's callers use

LOCAL = frozenset({"ollama", "lmstudio", "vllm", "llamacpp", "fake"})  # a server of the user's own


def own(cfg=None) -> tuple[str, bool]:
    """(the planner the user picked, True when it was set for planning alone: then it stays)."""
    if fixed := os.environ.get("ECHO_PLAN_MODEL") or getattr(cfg, "plan_model", ""):
        return fixed, True
    return getattr(cfg, "provider", "") or "anthropic:claude-haiku-5-5", False


def _vendor(spec: str) -> str:
    vendor = spec.partition(":")[0]
    return spending.NAMES.get(vendor, vendor)


def _stronger(spec: str, base: str) -> bool:
    if base in dict(FAST_ORDER).values():
        return spec not in dict(FAST_ORDER).values()
    new, old = spending.price(spec), spending.price(base)
    return new is not None and old is not None and new.out > old.out


def choose(goal: str = "", cfg=None, *, stuck: int = 0, strong: bool = False) -> RouteChoice:
    """The planner for the next step: the one the user picked, or a stronger one of the same company when the
    mode, the request, `stuck` steps or the caller (`strong`) call for it and the daily limit leaves room.
    Without Echo's mode folder (plain Freefall) it is always the one that was picked."""
    base, fixed = own(cfg)
    if _vendor(base) in LOCAL:
        return RouteChoice(base, "local", "It runs on your own server.")
    if modes.private():
        return RouteChoice("", "blocked", modes.PRIVATE)
    if fixed or not os.environ.get("ECHO_MODE_DIR", "").strip():
        return RouteChoice(base, "fast", "The planner you picked.")
    try:
        top, used = spending.limit(), spending.spent()[0]
    except spending.LimitReached:
        top, used = 0.01, 1.0  # a limit nobody can read: nothing dearer
    found = pick(goal, modes.ModeStore().current_mode(), {_vendor(base)}, stuck_steps=1000 if strong else stuck, spent_today=used, daily_limit=top)
    if found.tier == "strong" and _stronger(found.spec, base):
        return found
    return RouteChoice(base, "fast", found.reason if found.tier == "fast" else "The planner you picked.")


class Route:
    """The planners for one piece of work in the background, each made once."""

    def __init__(self, cfg=None):
        self.cfg, self._made = cfg, {}

    def blocked(self) -> str:
        choice = choose(cfg=self.cfg)
        return choice.reason if choice.tier == "blocked" else ""

    def get(self, strong: bool = False, goal: str = ""):
        from .providers import get_provider

        choice = choose(goal, self.cfg, strong=strong)
        if choice.tier == "blocked":
            raise spending.PrivateMode(choice.reason)
        if choice.spec not in self._made:
            self._made[choice.spec] = get_provider(choice.spec, self.cfg)
        return self._made[choice.spec]
