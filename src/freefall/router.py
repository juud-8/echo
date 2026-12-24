"""Cost-aware model escalation router.

Starts on the fast/cheap tier for everyday desktop actions, and escalates to a
stronger model only when a task gets genuinely complex or gets stuck after
`mode.escalate_after` consecutive failed/no-progress steps.

Respects `private` mode (never routes to third-party cloud APIs) and the user's
daily spending limit (never escalates past the cap).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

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
