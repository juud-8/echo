"""The capabilities the planner has (live/capability.py), in the order the prompt lists them.

Only file.* so far. The other families are still wired by hand in owl_plan.py,
agent.py, offscreen.py and background.py; they move here one at a time.
"""

from __future__ import annotations

from . import files
from .capability import Capability, Command

ALL: tuple[Capability, ...] = (files.CAPABILITY,)

NAMES = "|".join(c.name for c in ALL)  # for a regex: any line of theirs, whatever its verb
PATTERN = "|".join(c.pattern for c in ALL)  # only the commands they have


def of(line: str) -> Capability | None:
    """The capability this line is for, also with a verb it does not have."""
    low = (line or "").strip().lower()
    return next((c for c in ALL if low.startswith(c.name + ".")), None)


def command(line: str) -> Command | None:
    cap = of(line)
    return cap.command(line) if cap else None


def reads(line: str) -> bool:
    """True only for a command known to change nothing."""
    c = command(line)
    return bool(c and c.reads)


def background_lines() -> set[str]:
    """The prompt lines of everything that works without the screen."""
    return {ln for c in ALL if not c.screen for ln in c.lines}
