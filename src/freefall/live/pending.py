"""One Live command and the evidence it still applies after awaits and confirmation."""

from io import BytesIO
import re

from PIL import Image

from ..capture.ring import META_GRACE_S

_VSCODE_UNTITLED = re.compile(r"^.*?\b(Untitled-\d+\s*[-—–]\s*Visual Studio Code)\s*$")
# Editors whose main window title changes dynamically while typing into the same
# OS window (e.g. VS Code renaming "Untitled-1" to the typed first line, or
# Notepad adding a dirty marker). When the foreground program and OS window
# handle (HWND) are both unchanged, a title update is NOT a foreground switch.
_SAME_HWND_TITLE_PROGRAMS = frozenset({"code", "notepad", "notepad++", "cursor", "windsurf", "sublime_text"})


def _clean_title(title):
    """Strip editor unsaved dirty markers ('*list.txt', '● fib.py') and VS Code's
    auto-renamed untitled tab prefix ('● a, b = 0, 1 • Untitled-1 - Visual Studio Code')
    so typing into a document does not abort the next keystroke as a foreground switch."""
    if not isinstance(title, str):
        return title
    cleaned = title.lstrip("*•● \t")
    m = _VSCODE_UNTITLED.match(cleaned)
    return m.group(1) if m else cleaned


def _same_hwnd_editor_title(prev_front, cur_front, prev_window, cur_window) -> bool:
    if not prev_window or prev_window != cur_window:
        return False
    if prev_front[:3] != cur_front[:3]:
        return False
    prog = (prev_front[0] or "").lower().removesuffix(".exe")
    return prog in _SAME_HWND_TITLE_PROGRAMS


def foreground(session):
    state = getattr(session, "state", None) or {}
    return (
        state.get("front_program"),
        state.get("frontmost_bundle"),
        state.get("frontmost_app"),
        _clean_title(state.get("front_title")),
    )


def same_patch(source, latest, x, y):
    if source is None or latest is None or source.seq > latest.seq:
        return False
    if (source.width, source.height) != (latest.width, latest.height):
        return False
    if any(source.meta.get(k) != latest.meta.get(k)
           for k in ("display", "region", "scale", "window", "hold_generation")):
        return False
    if source.jpeg == latest.jpeg:
        return True
    # Compare each endpoint separately, never the bounding box of a drag.
    box = (x - 8, y - 8, x + 9, y + 9)
    with Image.open(BytesIO(source.jpeg)) as a, Image.open(BytesIO(latest.jpeg)) as b:
        return a.crop(box).convert("RGB").tobytes() == b.crop(box).convert("RGB").tobytes()


class InstantScroll(list):
    """Only the local matcher can supply this provenance. JSON tool args stay ordinary lists."""

    def __init__(self, line, session, frame):
        super().__init__([line])
        self.line = line
        self.source = frame
        self.front = foreground(session)
        self.point = (frame.width // 2, frame.height // 2)


class InstantPlan(list):
    """Multi-line safe instant plan routed through _run_plan_lines chunking and gates."""


class PendingLine(list):
    """Preserve the list interface used by live_act and raw. Never serialize this context."""

    def __init__(self, line, agent, job_id, front, frame, targets):
        super().__init__([line])
        self.agent = agent
        self.job_id = job_id
        self.front = front
        self.frame = frame
        self.targets = tuple(targets)

    @property
    def window(self):
        return self.frame.meta.get("window") if self.frame else None

    async def check(self):
        agent = self.agent
        session = agent.s
        latest = session.ring.newest()
        is_open = bool(self) and str(self[0]).lstrip().lower().startswith("open ") and not self.targets
        needs_window = (
            not is_open
            and "capture.crop" in getattr(session, "capabilities", ())
            and getattr(session, "platform", "") == "windows"
        )
        # A new JPEG wakes the ring before its metadata arrives. Allow the
        # normal grace period, then fail closed on missing geometry.
        if needs_window and latest and "window" not in latest.meta:
            await session.ring.wait_for(
                lambda f: f.seq >= latest.seq and "window" in f.meta, META_GRACE_S
            )
        await agent.wait_voice()
        if self.job_id != agent.job_id or agent.closed or agent.heard_stop or agent.steer_notes:
            return "Live request changed"
        latest = session.ring.newest()
        cur_front = foreground(session)
        cur_window = latest.meta.get("window") if latest else None
        if not is_open and self.front != cur_front and not _same_hwnd_editor_title(self.front, cur_front, self.window, cur_window):
            return "Live foreground changed"
        if self.frame:
            if needs_window and not self.window:
                return "Live window unavailable"
            if not is_open and (latest is None or self.window != latest.meta.get("window") or self.window == ""):
                return "Live window changed"
            if getattr(session, "frame_hold", lambda _: None)(self.frame) is not None:
                return "Live capture held"
        for hit, x, y in self.targets:
            if hit.job_id != self.job_id or hit.foreground != self.front or hit.window != self.window:
                return "Live target owner changed"
            if not same_patch(hit.source, latest, x, y):
                return "Live target changed"
        return None


class PressLine(PendingLine):
    """`press #N` right after a click on that element did nothing. Its id counts only in the
    table it was found in, and it never asks: what needs a yes is not pressed twice."""

    never_ask = True

    def __init__(self, line, agent, job_id, front, frame, targets, table):
        super().__init__(line, agent, job_id, front, frame, targets)
        self.table = table

    async def check(self):
        problem = await super().check()
        if not problem and self.agent.resolver.elements.latest is not self.table:
            return "Live element table changed"
        return problem
