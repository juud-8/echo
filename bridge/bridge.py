"""Echo PC bridge: the Echo bar talks to Echo's brain on this PC.

WebSocket on 127.0.0.1 only (8791, and 8792 for the bar), bearer-token auth,
GET /health and the phone page (phone/) without auth. See PROTOCOL-NOTES.md
for the message contract, and phone_link.py for reaching it from a phone.
"""

from __future__ import annotations

import asyncio
import http
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

import panel
import phone_web
import connected_tools
import project_jobs
import saved_jobs
import skills
from freefall_service import FreefallService
from killswitch import EscTwice
from local_model import LocalModel
from screen import HEARTBEAT_S, Grabber

VERSION = "1"
# "freefall" (default): tasks run through Freefall (the brain and the Windows
# client in --serve mode). "legacy": the first bridge agent (agent.py).
ENGINE = os.environ.get("ECHO_ENGINE", "freefall")
FEATURES = [
    "confirm.resolved",
    "live",
    "live.phone",
    "live.cancel_turn",
    "live.undo",
    "screen.quality",
    "ask",
    "task.pause",
    "status",
    "voice",
    "panel",
] if ENGINE == "freefall" else []
if ENGINE != "freefall":
    import agent  # the legacy agent (its imports take seconds; Freefall mode skips them)
PORT = int(os.environ.get("ECHO_BRIDGE_PORT", "8791"))
# The Echo bar (and other programs of this PC's user) connect here only.
LOCAL_PORT = int(os.environ.get("ECHO_LOCAL_PORT", "8792"))
FREEFALL_CONFIG = Path.home() / ".config" / "freefall" / "config.toml"
MODELS = {"haiku": "anthropic:claude-haiku-5-5", "luna": "openai:gpt-6-luna", "deepseek": "deepseek:deepseek-flash"}
HERE = Path(__file__).resolve().parent
APP_EXE = HERE.parent / "app" / "Echo.exe"
TOKEN_FILE = HERE / "token.txt"
log = logging.getLogger("echo")

# Echo: with ECHO_RECORD=1 (the user's own PC), every request and everything
# Echo did or said is kept, one JSON line each, in logs/history/<date>.jsonl,
# so real use can improve Echo. API keys never pass through here (key.set is
# never recorded), the mic level and voice audio are skipped.
RECORD = os.environ.get("ECHO_RECORD") == "1"
DOUBLE_TAP_S = 2.0  # the same request from a phone again within this is one request
_HISTORY_SKIP = {"voice.level", "voice_out", "action.point"}


def restore_cursor() -> None:
    """Bring back the user's own Windows cursor (Echo hides it while it acts).
    Called whenever Echo is not acting: start, takeover/pause, task end, the
    helper process ending, quit. Harmless when it was never hidden."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.user32.SystemParametersInfoW(0x0057, 0, None, 0)  # SPI_SETCURSORS
        # The helper also hides the cursor apps draw themselves (Magnification API).
        mag = ctypes.windll.magnification
        if mag.MagInitialize():
            mag.MagShowSystemCursor(1)
    except Exception:  # noqa: BLE001
        pass


def history(kind: str, **fields) -> None:
    if not RECORD or kind in _HISTORY_SKIP:
        return
    try:
        d = Path(__file__).resolve().parent / "logs" / "history"
        d.mkdir(parents=True, exist_ok=True)
        row = {"t": time.strftime("%H:%M:%S"), "ms": int(time.time() * 1000) % 1000, "kind": kind, **fields}
        with open(d / f"{time.strftime('%Y-%m-%d')}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    except Exception:  # noqa: BLE001
        pass


def load_token() -> str:
    if TOKEN_FILE.exists():
        tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if len(tok) >= 32:
            return tok
    tok = secrets.token_urlsafe(24)  # 32 URL-safe characters
    TOKEN_FILE.write_text(tok + "\n", encoding="utf-8")
    log.info("Generated a new token in %s", TOKEN_FILE)
    return tok


LOCAL_KINDS = {"app.quit", "app.update", "setup.quality", "key.set", "voice.talk", "settings.get", "settings.set"}


_QUESTION_GOAL = re.compile(
    r"\?|\b(?:what|who|where|when|why|how|which|tell\s+me|read\s+me|explain|summarize|convert)\b",
    re.I,
)
_URL_RE = re.compile(r"https?://\S+", re.I)


_SELF_CTRL_BRIDGE: list[tuple[str, str]] = [
    ("hide_bar", r"^(?:please\s+)?(?:hide|hide\s+yourself|hide\s+(?:the\s+)?(?:orb|bar|echo|cursor|cloud)|disappear|vanish|get\s+out\s+of\s+the\s+way|go\s+away|minimize\s+echo|esc[oó]ndete|oc[uú]ltate)(?:\s+please)?[.!]*$"),
    ("show_bar", r"^(?:please\s+)?(?:show|show\s+(?:yourself|up)|show\s+(?:the\s+)?(?:orb|bar|echo|cloud)|un-?hide(?:\s+(?:yourself|echo|the\s+(?:orb|bar|cloud)))?|appear|reappear|come\s+back|where\s+are\s+you|mu[eé]strate|vuelve|aparece)(?:\s+please)?[.!]*$"),
    ("stop_live", r"^(?:please\s+)?(?:stop\s+listening|pause\s+listening|turn\s+off\s+live|go\s+to\s+sleep|deja\s+de\s+escuchar)(?:\s+please)?[.!]*$"),
    ("mute_voice", r"^(?:please\s+)?(?:be\s+quiet|quiet|mute\s+yourself|shut\s+up|stop\s+talking|don'?t\s+talk|c[aá]llate|silencio)(?:\s+please)?[.!]*$"),
    ("unmute_voice", r"^(?:please\s+)?(?:unmute\s+yourself|unmute\s+echo|speak\s+again|talk\s+to\s+me)(?:\s+please)?[.!]*$"),
    ("update_echo", r"^(?:hey\s+echo[,.]?\s+)?(?:please\s+|can\s+you\s+|could\s+you\s+|go\s+ahead\s+and\s+)?(?:update\s+(?:yourself|echo)(?:\s+for\s+me)?|(?:check|look|search)\s+(?:for\s+)?(?:an?\s+|any\s+)?(?:new\s+)?updates?\s+for\s+(?:echo|yourself)|(?:are\s+there|is\s+there|do\s+you\s+have)\s+(?:an?\s+|any\s+)?(?:new\s+)?(?:updates?|versions?)\s+(?:for|of)\s+(?:you|echo)|(?:is\s+there\s+)?a\s+new(?:er)?\s+version\s+of\s+(?:you|echo)|actual[ií]zate|actualiza\s+echo)(?:\s+please)?[.!?]*$"),
    ("clear_ui", r"^(?:please\s+)?(?:clear\s+(?:that|it|the\s+bubble|the\s+screen|the\s+notes?|notes?)|dismiss(?:\s+that)?|quita\s+eso|borra\s+eso)(?:\s+please)?[.!]*$"),
]


UPDATE_MARK = "[[echo.update]]"  # owl_plan.UPDATE_MARK
NOT_FOR_ME = "[[not a request]]"  # owl_plan.NOT_FOR_ME
NEEDS_KEY = "[[needs key]]"  # owl_plan.NEEDS_KEY
PLANNER_KEYS = {"haiku": ("ANTHROPIC_API_KEY", "Anthropic"), "luna": ("OPENAI_API_KEY", "OpenAI"),
                "deepseek": ("DEEPSEEK_API_KEY", "DeepSeek")}


def classify_self_control(text: str) -> str | None:
    s = " ".join((text or "").strip().split())
    if not s or len(s) > 80:
        return None
    for action, pat in _SELF_CTRL_BRIDGE:
        if re.fullmatch(pat, s, re.I):
            return action
    return None


def _short_done_summary(summary: str, goal: str = "") -> str:
    """Keep action completion summaries short ('Done.', no URLs or long recaps),
    while preserving concise factual answers for questions."""
    s = _URL_RE.sub("", (summary or "")).strip()
    s = re.sub(r"\s{2,}", " ", s).strip(" .,:;-")
    if not s or s.lower() in ("done", "completed", "finished", "ok"):
        return "Done."
    if _QUESTION_GOAL.search(goal or ""):
        return s[:240]
    if len(s) > 48 or re.match(r"^(?:opened|navigated|clicked|typed|scrolled|created|saved|switched|set|went)\b", s, re.I):
        return "Done."
    return s[:120]


def is_internal_note(note: str) -> bool:
    """Freefall's own bookkeeping, not words for the user (e.g. "verified
    complete by step_done (p=0.96) without another planner turn")."""
    n = note.strip().lower()
    return n.startswith("verified complete by") or "planner turn" in n or "step_done" in n


def new_token() -> str:
    tok = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(tok + "\n", encoding="utf-8")
    return tok


def current_model() -> str:
    try:
        text = FREEFALL_CONFIG.read_text(encoding="utf-8")
    except OSError:
        return "haiku"
    for line in text.splitlines():
        if line.strip().startswith("provider") and "=" in line:
            value = line.split("=", 1)[1].strip().strip('"')
            return next((k for k, v in MODELS.items() if v == value), "haiku")
    return "haiku"


# Echo's settings for a new install (Freefall's own defaults are for the Mac
# app: an OpenRouter planner and Gemini Live). Written once, never over a
# file the user has.
DEFAULT_CONFIG = """\
# Echo settings (Freefall config). API keys are not stored here: Echo keeps them
# in your Windows user environment (Echo menu > API keys).
provider = "anthropic:claude-haiku-5-5"
decider = "openai:gpt-6-luna"
confirmations = true
max_tokens = 4000
# The local Echo Vision model, started by Echo while it works.
grounder = "minicpm:http://127.0.0.1:8081/v1"
live_provider = "local:owl"
operator = "owl:http://127.0.0.1:8081/v1"
"""


def ensure_config() -> None:
    """A new install has no config file: write Echo's. One without a planner
    line gets Claude Haiku (what the Echo menu shows by default)."""
    try:
        if not FREEFALL_CONFIG.exists():
            FREEFALL_CONFIG.parent.mkdir(parents=True, exist_ok=True)
            FREEFALL_CONFIG.write_text(DEFAULT_CONFIG, encoding="utf-8")
            return
        text = FREEFALL_CONFIG.read_text(encoding="utf-8")
        if not _provider_line(text.splitlines()):
            FREEFALL_CONFIG.write_text(_with_provider(text, MODELS["haiku"]), encoding="utf-8")
    except OSError as exc:
        log.warning("could not write %s: %s", FREEFALL_CONFIG, exc)


def _provider_line(lines: list[str]) -> int | None:
    """Index of the top-level `provider = ...` line (not one inside a [table])."""
    for i, ln in enumerate(lines):
        t = ln.strip()
        if t.startswith("["):
            return None
        if t.startswith("provider") and t[len("provider"):].lstrip().startswith("="):
            return i
    return None


def _with_provider(text: str, value: str) -> str:
    lines = text.splitlines()
    i = _provider_line(lines)
    if i is not None:
        lines[i] = f'provider = "{value}"'
    else:
        lines.insert(0, f'provider = "{value}"')  # before any [table], so it stays top-level
    return "\n".join(lines) + "\n"


def set_model(model: str) -> None:
    ensure_config()
    text = FREEFALL_CONFIG.read_text(encoding="utf-8")
    FREEFALL_CONFIG.write_text(_with_provider(text, MODELS[model]), encoding="utf-8")


def friendly_live_error(error):
    """Echo: a Live start/stop error the user can act on, for the PC bar,
    the bar (the raw one names WebSocket close codes)."""
    if not error:
        return error
    e = str(error)
    low = e.lower()
    if "credits are depleted" in low or "prepayment" in low or "billing" in low:
        return "Gemini Live is out of credits. Add credits in Google AI Studio, then turn Live on again."
    if "quota" in low or "resource_exhausted" in low or "429" in low:
        return "Gemini Live hit its usage limit. Try again later or check Google AI Studio."
    if "api key" in low or "api_key" in low or "permission" in low or "401" in low or "403" in low:
        gemini = "gemini" in low or os.environ.get("ECHO_LIVE_PROVIDER", "").startswith("gemini")
        who = "Gemini Live" if gemini else PLANNER_KEYS.get(current_model(), ("", "The AI service"))[1]
        return f"{who} refused the API key. Paste a new one: right-click the Echo cloud, then API keys."
    return e[:200]

class Client:
    def __init__(self, ws: ServerConnection):
        self.ws = ws
        self.addr = ws.remote_address[0] if ws.remote_address else "?"
        self.fps = 0.0
        self.max_width = 800
        self.jpeg_quality = 60
        self.stream_version = 0
        self.stream_task: asyncio.Task | None = None
        # This PC's own programs (the Echo bar) on the loopback-only port.
        self.local = ws.local_address is not None and ws.local_address[0] == "127.0.0.1" \
            and ws.local_address[1] == LOCAL_PORT

    async def send(self, msg: dict) -> None:
        try:
            await self.ws.send(json.dumps(msg, ensure_ascii=False))
        except ConnectionClosed:
            pass

    async def send_bytes(self, data: bytes) -> None:
        try:
            await self.ws.send(data)
        except ConnectionClosed:
            pass


class Hub:
    # For a phone that connects later: Echo's open question, and what an undo can take back.
    asking: dict | None = None
    asking_until = 0.0
    undo_left, ended = 0, -1e9

    def __init__(self, token: str):
        self.token = token
        self.clients: set[Client] = set()
        # Live with the phone's microphone: the phone that started it hears the
        # agent; its audio goes to Freefall in place of the PC's microphone.
        self.live_phone: Client | None = None
        # A spoken task is running (the bar shows Stop); the timer that ends it after a lasting Listening.
        self.live_working = False
        self._live_idle: asyncio.Task | None = None
        self.wmcp = agent.WindowsMCP() if ENGINE != "freefall" else None
        self.client_api = agent.make_client() if ENGINE != "freefall" else None
        self.quit = lambda: None  # main() sets it: Quit from the bar
        self.task: asyncio.Task | None = None
        self.task_id: str | None = None
        self.pending: dict[str, asyncio.Future] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.grab_lock = asyncio.Lock()
        self.grabber = Grabber()
        self.ff = (FreefallService(self.on_ff_event, os.environ.get("ECHO_SERVICE_MODE", "drive"))
                   if ENGINE == "freefall" else None)
        self.last_say = ""
        self.activity = panel.activity.Activity(panel.FOLDER)
        self.jobs = saved_jobs.SavedJobs(self)
        self.projects = project_jobs.Projects(self)
        self.tools = connected_tools.Tools(self)
        self.skills = skills.Skills(self)
        self.mode_store = panel.modes.ModeStore()
        self.trust = panel.modes.SessionTrust()
        self.ledger = panel.tidy.WindowLedger()
        self.memory = panel.memory.MemoryStore(panel.memory.default_folder(self.mode_store.load().get("obsidian_vault", "")))
        self.curator = panel.curator.Curator()
        self.team = panel.team.TeamCoordinator()
        self.watching = ""  # the task the user is showing Echo ("watch me ...")
        self._last_task_text: str = ""
        self._last_sent: tuple[str, list[str], float] = ("", [], -1e9)
        self.on_status = lambda: None  # the tray icon refreshes itself here
        # Echo: the local computer-use model (Holo4) runs only around Live.
        self.local_model = LocalModel()

    @property
    def busy(self) -> bool:
        if self.ff is not None:
            return self.ff.task_running
        return self.task is not None and not self.task.done()

    def status(self) -> dict:
        return {"type": "status", "engine": ENGINE, "busy": self.busy,
                "live": bool(self.ff and self.ff.live and not self.ff.quiet), "voice": bool(self.ff and self.ff.voice),
                "recording": bool(self.ff and self.ff.recording),
                "task_id": self.task_id if self.busy else None, "undo": self.can_undo()}

    def can_undo(self) -> int:
        """Edits of the last request that an undo can still take back."""
        return 0 if self.busy or self.live_working or time.monotonic() - self.ended > 600 else self.undo_left

    async def undo_closed(self, c: Client, steps: int) -> None:
        """An undo while Live is off (a typed request closes it after a moment): open it for this."""
        why = ""
        if self.busy or self.live_working:
            why = "I'm still working. Stop me first, then undo."
        elif not self.can_undo():
            why = "There is nothing I can undo."
        elif saved_jobs.idle_s() < time.monotonic() - self.ended - 2:
            why = "Somebody has used the PC since then, so I didn't press undo there."
            log.info("Undo refused: last input %.1f s ago, the request ended %.1f s ago", saved_jobs.idle_s(), time.monotonic() - self.ended)
        if why:
            await c.send({"type": "note", "text": why})
            return
        self.log_begin("Undo", "pc" if c.local else "phone")
        if not await self.start_typed(f"undo-{uuid.uuid4().hex[:8]}", "undo", {"op": "live.undo", "steps": steps}):
            await self.log_end(False, "Echo is not ready yet.")
            await c.send({"type": "error", "message": "Echo is not ready yet. Try again in a moment."})

    # --- questions ------------------------------------------------------------
    def keep_question(self, msg: dict, seconds: float) -> None:
        self.asking, self.asking_until = msg, time.monotonic() + seconds

    def open_question(self) -> dict | None:
        left = self.asking_until - time.monotonic()
        if self.asking is None or left <= 0:
            return self.jobs.question()
        return {**self.asking, "countdown_s": round(left)} if "countdown_s" in self.asking else self.asking

    # --- the activity list --------------------------------------------------
    def log_begin(self, text: str, by: str) -> None:
        if self.asking is not None and self.asking["type"] == "ask":
            self.asking = None  # this is the answer, or something new
        now = self.activity.open
        if now is not None:
            if by == "voice" and (self.live_working or self.busy):
                return  # an answer, or one more detail, for the request that runs
            if now["by"] == "voice" and not (self.live_working or self.busy):
                self.activity.drop()  # talk that Echo did not act on
            if by not in ("schedule", "project") and now["text"] != panel.activity.clean(text):
                self.jobs.finished(False, "You asked for something else.")
                self.projects.finished(False, "You asked for something else.")
        self.activity.begin(text, by)
        if hasattr(self, "ledger") and hasattr(self, "team"):
            import tidy as bridge_tidy

            self.ledger.begin_task(bridge_tidy.list_windows(), bridge_tidy.foreground_hwnd())
            role = panel.team.classify_role(text, advisor_mode=self.mode_store.current_mode().read_only)
            self.team.try_acquire_ui(role, text[:80])

    async def log_end(self, ok: bool, result: str = "") -> None:
        result = result or ("Done." if ok else "Stopped.")
        if self.activity.end(ok, result) is not None:
            self.jobs.finished(ok, result)
            self.projects.finished(ok, result)
            if hasattr(self, "team"):
                self.team.release_ui()
            if hasattr(self, "mode_store") and self.mode_store.load().get("auto_tidy"):
                import tidy as bridge_tidy

                await bridge_tidy.tidy_now(self, restore_focus=True)
            await self.panel_changed("activity")
            await self.panel_changed("jobs")
            await self.panel_changed("projects")
            await self.panel_changed("agents")

    async def panel_changed(self, tab: str) -> None:
        await self.broadcast({"type": "panel.changed", "tab": tab})

    async def publish_status(self) -> None:
        await self.broadcast(self.status())
        try:
            self.on_status()
        except Exception:  # noqa: BLE001
            log.exception("tray refresh failed")

    # --- Freefall events -> phone messages --------------------------------
    async def on_ff_event(self, ev: dict) -> None:
        # Overheard talk, not a request: Echo rests without a word. Something typed was meant for Echo.
        if any(NOT_FOR_ME in str(ev.get(f, "")) for f in ("text", "summary", "detail", "note")):
            typed = time.monotonic() - getattr(self, "_typed_t", -1e9) < 60
            for f in ("text", "summary", "detail", "note"):
                if NOT_FOR_ME in str(ev.get(f, "")):
                    ev[f] = "I didn't find a task in that." if typed else ""
            if not typed:
                self.activity.drop()
            if self.live_working and not typed:
                await self.end_live_task()
            if ev.get("ev") in ("say", "transcript") and not ev.get("text"):
                return
        # A spoken request, and no API key for the planner yet.
        if any(NEEDS_KEY in str(ev.get(f, "")) for f in ("text", "summary", "detail", "note")):
            await self.ask_for_key()
            await self.end_live_task(ok=False)
            for f in ("text", "summary", "detail", "note"):
                if NEEDS_KEY in str(ev.get(f, "")):
                    ev[f] = ""
            if ev.get("ev") in ("say", "transcript"):
                return
        # The planner decided "update" meant Echo itself (owl_plan.UPDATE_MARK).
        if any(UPDATE_MARK in str(ev.get(f, "")) for f in ("text", "summary", "detail")):
            if time.monotonic() - getattr(self, "_update_asked", 0.0) > 15:
                self._update_asked = time.monotonic()
                await self._apply_self_control("update_echo")
            for f in ("text", "summary", "detail"):
                if UPDATE_MARK in str(ev.get(f, "")):
                    ev[f] = str(ev[f]).replace(UPDATE_MARK, "").strip()
            if ev.get("ev") in ("say", "transcript") and not ev.get("text"):
                return
        kind, tid = ev.get("ev"), self.task_id
        history(str(kind), task=tid, **{k: v for k, v in ev.items() if k not in ("ev", "picture", "task")})  # no pictures of the screen on disk
        if (kind == "label" and ev.get("label") == "Paused") or kind == "stopped" or (
                kind == "task" and ev.get("state") in ("done", "stopped", "failed")):
            restore_cursor()  # you took over, or Echo stopped: never leave your cursor hidden
        if kind == "action.point":
            keys = ("x", "y", "w", "h", "screen_w", "screen_h")
            if (all(type(ev.get(k)) is int for k in keys)
                    and 0 <= ev["x"] < ev["screen_w"] and 0 <= ev["y"] < ev["screen_h"]
                    and ev["w"] > 0 and ev["h"] > 0):
                await self.broadcast({"type": kind, **{k: ev[k] for k in keys}})
        elif kind == "task":
            state = str(ev.get("state", ""))
            ended = state in ("done", "stopped", "failed")
            await self.broadcast({"type": "task.update", "id": tid, "state": state if ended else "running",
                                  "label": {"done": "Done", "stopped": "Stopped", "failed": "Failed"}.get(
                                      state, str(ev.get("title", ""))[:120])})
            if ended:
                note = str(ev.get("note") or "")
                if is_internal_note(note):
                    note = ""
                raw_summary = str(note or self.last_say or {"done": "Done."}.get(state, state.capitalize()))[:300]
                if state == "done":
                    raw_summary = _short_done_summary(raw_summary, self._last_task_text)
                await self.broadcast({"type": "task.done", "id": tid, "ok": state == "done",
                                      "summary": raw_summary})
                await self.log_end(state == "done", raw_summary)
                self.last_say = ""
                self.task_id = None
            await self.publish_status()
        elif kind == "label":
            lbl = str(ev.get("label", ""))
            detail = ev.get("detail")
            if lbl == "Paused" and not detail:
                lbl = "Listening"  # a stop was carried out; a pause that waits for "continue" says so
            if lbl == "Paused":
                self.paused = True
                shown_detail = str(detail or "Paused · say continue")
                await self.broadcast({
                    "type": "task.paused",
                    "paused": True,
                    "detail": shown_detail,
                })
                await self.broadcast({
                    "type": "task.update",
                    "id": tid,
                    "state": "paused",
                    "label": shown_detail,
                })
                self._schedule_pause_expiry(tid)
                self._quiet_hold()
            elif lbl in ("Thinking", "Working"):
                self._quiet_hold()
                was_paused = getattr(self, "paused", False)
                if was_paused:
                    self.paused = False
                    self._cancel_pause_expiry()
                    await self.broadcast({"type": "task.paused", "paused": False})
                if not self.busy and not was_paused and self.ff is not None and self.ff.live:
                    # A spoken (Live) task: the bar shows its Stop pill while Echo works.
                    if self._live_idle is not None:
                        self._live_idle.cancel()
                        self._live_idle = None
                    if not self.live_working:
                        self.live_working = True
                        await self.broadcast_local({"type": "task.update", "id": "live", "state": "running",
                                                    "label": "Working"})
                if self.busy or was_paused:
                    shown = str(detail).strip() if detail else (lbl if lbl != "Working" else "")
                    await self.broadcast({
                        "type": "task.update",
                        "id": tid,
                        "state": "running",
                        "label": shown or "Thinking…",
                    })
            elif lbl == "Listening" and getattr(self, "paused", False):
                self.paused = False
                self._cancel_pause_expiry()
                await self.broadcast({"type": "task.paused", "paused": False})
            if lbl == "Listening" and self.live_working and self._live_idle is None:
                # Listening comes for a moment between every batch of clicks: only a
                # Listening that lasts means the spoken task is over.
                # Echo's reply ends it at once (transcript below); this is the fallback.
                async def idle() -> None:
                    await asyncio.sleep(8.0)
                    self._live_idle = None
                    await self.end_live_task()

                self._live_idle = asyncio.create_task(idle())
        elif kind == "say":
            self.last_say = str(ev.get("text", ""))[:300]
            await self.broadcast({"type": "say", "id": tid, "text": self.last_say})
        elif kind == "confirm":
            msg = {"type": "confirm.request", "id": tid, "confirm_id": ev.get("confirm_id"),
                   "summary": ev.get("summary", "Continue?")}
            wait = ev.get("countdown_s")
            if isinstance(wait, (int, float)) and wait > 0:
                msg["countdown_s"] = round(wait)
            await self.broadcast_local(msg)
            if isinstance(ev.get("picture"), str) and isinstance(ev.get("at"), list):  # the button it is about
                msg = {**msg, "picture": ev["picture"], "at": ev["at"]}
            self.keep_question(msg, msg.get("countdown_s", 3600))
            await self.broadcast_phones(msg)
        elif kind == "confirm.resolved":
            if self.asking is not None and self.asking.get("confirm_id") == ev.get("confirm_id"):
                self.asking = None
            await self.broadcast({"type": "confirm.resolved", "id": tid, "confirm_id": ev.get("confirm_id"),
                                  "approved": bool(ev.get("approved")), "by": ev.get("by", "pc")})
            await self.jobs.ask_again()
        elif kind == "voice_out":
            if self.live_phone is not None:
                try:
                    await self.live_phone.send_bytes(b"\x03" + bytes.fromhex(str(ev.get("pcm", ""))))
                except ValueError:
                    pass
        elif kind == "interrupted":
            if self.live_phone is not None:
                await self.live_phone.send({"type": "live.interrupted"})
        elif kind == "watch":
            self.watching = str(ev.get("task") or "")[:80] if ev.get("on") else ""
            await self.panel_changed("skills")
        elif kind == "live":
            if not ev.get("on"):
                self.live_phone = None
                if self.watching:
                    self.watching = ""
                    await self.panel_changed("skills")
            quiet = self.ff is not None and self.ff.quiet
            if quiet and ev.get("on"):  # only for a typed request: the bar's Live stays off
                return
            await asyncio.to_thread(self.local_model.live_changed, bool(ev.get("on")))
            if quiet:
                self.ff.quiet = False
                await self.typed_done(ok=False)
            await self.broadcast({"type": "live.state", "on": bool(ev.get("on")), "error": friendly_live_error(ev.get("error"))})
            await self.publish_status()
            if ev.get("on") and os.environ.get("ECHO_LIVE_PROVIDER", "local").split(":", 1)[0] in ("", "local"):
                self._voice_check = asyncio.create_task(self.check_voice())
        elif kind == "voice.level":
            await self.broadcast_local({"type": "voice.level", "level": float(ev.get("level", 0.0))})
        elif kind == "voice":
            if ev.get("heard") and not self.busy:
                # The brain turns the recording into a task; give it an id.
                self.task_id = "pc-" + uuid.uuid4().hex[:8]
            await self.publish_status()
        elif kind == "transcript":
            role = ev.get("role")
            text = str(ev.get("text", ""))
            await self.broadcast({"type": "live.transcript", "role": role, "text": text})
            if role == "user":
                sc = classify_self_control(text)
                if sc is not None:
                    await self._apply_self_control(sc)
                elif text.strip():
                    self.log_begin(text, "voice")
            if role == "agent" and text.strip():
                had, self.undo_left, self.ended = self.undo_left, int(ev.get("undo") or 0), time.monotonic()
                await self.end_live_task(ok=ev.get("ok") is not False, summary=text[:300])
                self._quiet_hold(180.0 if text.rstrip().endswith("?") else 20.0)  # time to answer it
                if self.undo_left or had:
                    await self.publish_status()
            if role == "agent" and text.rstrip().endswith(("?", "\uff1f")):
                ask_msg: dict = {"type": "ask", "id": tid, "text": text[:300]}
                choices = ev.get("choices")
                if isinstance(choices, list) and choices:
                    ask_msg["choices"] = [str(x)[:80] for x in choices[:6]]
                self.keep_question(ask_msg, 180)
                await self.broadcast(ask_msg)
        elif kind == "ask":
            text = str(ev.get("text", ""))[:300]
            if text:
                ask_msg = {"type": "ask", "id": tid, "text": text}
                choices = ev.get("choices")
                if isinstance(choices, list) and choices:
                    ask_msg["choices"] = [str(x)[:80] for x in choices[:6]]
                self.keep_question(ask_msg, 180)
                await self.broadcast(ask_msg)
        elif kind == "stopped":
            self.stop_background()  # Esc twice stops everything
            self.last_say, self.asking = "", None
            await self.log_end(False)
            if tid:
                await self.broadcast({"type": "task.done", "id": tid, "ok": False, "summary": "Stopped on the PC"})
                self.task_id = None
            self.live_phone = None
            if self.ff is not None:
                self.ff.quiet = False
            await self.end_live_task(ok=False)
            await self.broadcast({"type": "live.state", "on": False, "error": None})
            await self.publish_status()
        elif kind == "error":
            await self.broadcast({"type": "error", "message": str(ev.get("message", ""))[:300]})
            if "brain stopped" in str(ev.get("message", "")):
                self.asking = None
                await self.log_end(False, "Echo's brain stopped, so this did not finish.")

    async def check_voice(self, tries: int = 30) -> None:
        """Live just came on: when Echo cannot hear or speak, say what is wrong and how to fix it."""
        fr = getattr(self, "first_run", None)
        pct = fr.speech_pct() if fr is not None else None
        if pct is not None:
            await self.broadcast({"type": "note", "text": f"I can't hear you yet: my speech model is still downloading ({pct}%). "
                                                          "Until then, type to me."})
            return
        health = None
        for _ in range(tries):
            health = await asyncio.to_thread(self.local_model.speech_health)
            if health and "loading" not in (health.get("stt"), health.get("tts")):
                break
            await asyncio.sleep(1)
        problems = health.get("problems", []) if health else [
            "Speech isn't running, so I can't hear you. To see why, run doctor.ps1 in the Echo folder."]
        for text in problems[:2]:
            log.warning("voice: %s", text)
        if problems:
            await self.broadcast({"type": "note", "text": str(problems[0])[:240]})

    async def start_local_task(self, text: str) -> None:
        """A task typed on the PC (tray menu); the phone sees it too."""
        if self.ff is None or self.busy:
            return
        tid = "pc-" + uuid.uuid4().hex[:8]
        self.log_begin(text, "pc")
        if await self.start_typed(tid, text):
            return
        self.task_id = tid
        await asyncio.to_thread(self.local_model.start, False)
        if not await self.ff.send({"op": "task", "text": text}):
            log.warning("Freefall is not ready: task from the tray dropped")
            await self.log_end(False, "Echo was not ready yet.")
            return
        self.ff.task_running = True
        log.info("Task %s started from the tray (%d chars)", tid, len(text))
        await self.broadcast({"type": "task.update", "id": tid, "state": "running", "label": "Starting"})
        await self.publish_status()

    async def start_typed(self, tid: str, text: str, op: dict | None = None) -> bool:
        """A typed request while Live is off: the same brain as Live, with the microphone closed.
        It goes off again by itself a little after the task. False: it could not start."""
        ff = self.ff
        if len(text) > 4000 or ff.quiet:
            return False
        ff.quiet = True
        try:
            await asyncio.to_thread(self.local_model.start, False)
            if await ff.send({"op": "live", "on": True, "speak": False, "source": "phone"}):
                for _ in range(160):
                    if ff.live or not ff.quiet:
                        break
                    await asyncio.sleep(0.05)
                if ff.live and ff.quiet and await ff.send(op or {"op": "live_text", "text": text}):
                    log.info("Typed request %s started (%d chars)", tid, len(text))
                    self._typed_tid = tid
                    self._quiet_hold()
                    await self.broadcast({"type": "task.update", "id": tid, "state": "running", "label": "Thinking"})
                    return True
        except Exception:  # noqa: BLE001
            log.exception("typed request: Live did not start")
        await ff.send({"op": "live", "on": False})
        ff.quiet = False
        return False

    def _quiet_hold(self, seconds: float = 90.0) -> None:
        """Keep the typed request's session open this long after the last sign of work."""
        if self.ff is None or not self.ff.quiet:
            return
        if (old := getattr(self, "_quiet_timer", None)) is not None:
            old.cancel()

        async def off() -> None:
            await asyncio.sleep(seconds)
            while self.live_working or getattr(self, "paused", False) or getattr(self, "watching", ""):
                await asyncio.sleep(2.0)
            if self.ff.quiet:
                await self.ff.send({"op": "live", "on": False})

        self._quiet_timer = asyncio.create_task(off())

    async def typed_done(self, ok: bool = True, summary: str = "") -> None:
        """The typed request got its answer: whoever sent it hears that it is over."""
        tid, self._typed_tid = getattr(self, "_typed_tid", None), None
        if tid:
            await self.broadcast({"type": "task.done", "id": tid, "ok": ok, "summary": summary})

    async def ask_for_key(self) -> None:
        """Say that Echo needs an API key, and open the key field (not again and again for talk it overhears)."""
        name, prov = PLANNER_KEYS.get(current_model(), ("ANTHROPIC_API_KEY", "Anthropic"))
        now = time.monotonic()
        if now - getattr(self, "_key_asked", -1e9) < 60:
            return
        self._key_asked = now
        await self.broadcast_local({"type": "note", "text": f"I need an {prov} API key to do that. Paste it in the menu."
                                    .replace("an DeepSeek", "a DeepSeek")})
        await self.broadcast_local({"type": "key.needed", "name": name})

    def model_wanted(self) -> bool:
        """The local click model must be running: Live is on, or a task is."""
        return bool(self.ff and (self.ff.live or self.busy))

    async def set_voice(self, on: bool) -> bool:
        if self.ff is None:
            return False
        self.ff.voice = on
        ok = await self.ff.send({"op": "voice", "on": on})
        await self.publish_status()
        return ok

    async def set_live(self, on: bool, speak: bool = False, phone: "Client | None" = None) -> bool:
        """Live on or off. With `phone`, Live hears that phone's microphone
        and speaks back to it; the PC's microphone stays closed."""
        if self.ff is None:
            return False
        if on:
            if self.ff.live:
                if phone is self.live_phone and not self.ff.quiet:
                    return True  # already on, same microphone
                # Switch the microphone (another client): end this Live first.
                await self.ff.send({"op": "live", "on": False})
                for _ in range(60):
                    if not self.ff.live:
                        break
                    await asyncio.sleep(0.05)
            self.ff.quiet = False
            self.live_phone = phone
            await asyncio.to_thread(self.local_model.live_changed, True)
            return await self.ff.send({"op": "live", "on": True, "speak": speak,
                                       "source": "phone" if phone is not None else "pc"})
        return await self.ff.send({"op": "live", "on": False})

    async def phone_audio(self, c: "Client", data: bytes) -> None:
        if c is self.live_phone and self.ff is not None and self.ff.live and len(data) > 1:
            await self.ff.send({"op": "audio", "pcm": data[1:].hex()})

    async def broadcast(self, msg: dict) -> None:
        for c in list(self.clients):
            await c.send(msg)

    async def broadcast_phones(self, msg: dict) -> None:
        for c in [c for c in self.clients if not c.local]:
            await c.send(msg)

    # --- confirmations --------------------------------------------------
    async def confirm(self, task_id: str, summary: str) -> bool:
        if not self.clients:
            log.warning("No client connected to approve: %s", summary)
            return False
        cid = uuid.uuid4().hex[:12]
        fut = asyncio.get_running_loop().create_future()
        self.pending[cid] = fut
        await self.broadcast({"type": "confirm.request", "id": task_id, "confirm_id": cid, "summary": summary})
        try:
            return bool(await asyncio.wait_for(fut, agent.CONFIRM_TIMEOUT_S))
        except asyncio.TimeoutError:
            return False
        finally:
            self.pending.pop(cid, None)

    def reply(self, cid: str, approved: bool) -> bool:
        if self.jobs.answer(cid, approved, "phone"):
            return True
        if self.ff is not None:
            # The client answers or says it was already settled (first answer wins).
            asyncio.get_running_loop().create_task(
                self.ff.send({"op": "confirm", "confirm_id": cid, "approved": bool(approved)}))
            return True
        fut = self.pending.get(cid)
        if fut and not fut.done():
            fut.set_result(bool(approved))
            return True
        return False

    # --- tasks --------------------------------------------------------------
    def _is_duplicate_task(self, tid: str, text: str) -> bool:
        """The phone sent one request twice: the same id again, or the same words
        within a moment. Similar words are not enough: "move photo 2" right
        after "move photo 1" is a new request."""
        polite = {"please", "hey", "echo", "can", "could", "you"}
        words = [w for w in re.findall(r"\w+", text.casefold()) if w not in polite] or [text]
        last_id, last_words, t = getattr(self, "_last_sent", ("", [], -1e9))
        self._last_sent = (tid, words, time.monotonic())
        return tid == last_id or (words == last_words and time.monotonic() - t < DOUBLE_TAP_S)

    async def _apply_self_control(self, action: str) -> None:
        if action in ("hide_bar", "show_bar"):
            await self.broadcast_local({"type": "echo.control", "action": action})
        elif action == "stop_live" and self.ff is not None and self.ff.live:
            await self.set_live(False)
        elif action == "update_echo":
            # "Update yourself", "any updates?": the same as the menu's update item,
            # its progress shown under the cloud.
            hub = self

            class _Bar:
                async def send(self, msg: dict) -> None:
                    await hub.broadcast_local(msg)

            asyncio.create_task(self.update(_Bar()))

    def key_missing(self) -> bool:
        """The chosen planner needs an API key that is not there yet."""
        fr, need = getattr(self, "first_run", None), PLANNER_KEYS.get(current_model(), ("", ""))[0]
        return bool(fr is not None and need and need not in fr.saved_names())

    async def start_task(self, c: Client, msg: dict) -> None:
        text = str(msg.get("text", "")).strip()
        tid = str(msg.get("id") or uuid.uuid4())[:64]
        self._typed_t = time.monotonic()
        history("typed", task=tid, text=text, model=current_model())
        if not text:
            await c.send({"type": "error", "message": "task.start needs text"})
            return
        said = project_jobs.projects.take(text, self.projects.folder) if getattr(c, "by", "") not in ("schedule", "project") else None
        if said is not None:  # "start a project: ...", "how is my project going?"
            self.activity.add(text, "pc" if c.local else "phone", True, said)
            if c.local:
                await c.send({"type": "note", "text": said})
            await c.send({"type": "task.done", "id": tid, "ok": True, "summary": said})
            await self.panel_changed("projects")
            await self.panel_changed("activity")
            return
        sc = classify_self_control(text)
        if sc is not None:
            await self._apply_self_control(sc)
            if sc in ("hide_bar", "show_bar", "stop_live", "update_echo"):
                await c.send({"type": "task.done", "id": tid, "ok": True, "summary": "Done."})
                return
        if panel.tidy.classify_tidy_command(text):
            import tidy as bridge_tidy

            res = await bridge_tidy.tidy_now(self)
            await c.send({"type": "task.done", "id": tid, "ok": True, "summary": (
                f"Tidied up ({res['closed_windows']} closed, {res['cleared_notes']} notes, {res['pruned_logs']} empty logs)."
            )})
            return
        if (new_mode := panel.modes.classify_mode_command(text)) is not None:
            spec = self.mode_store.set_mode(new_mode)
            await self.panel_changed("modes")
            await c.send({"type": "task.done", "id": tid, "ok": True, "summary": f"Switched to {spec.label} mode."})
            return
        if (fact := panel.memory.classify_remember_command(text)) is not None:
            note = self.memory.remember(fact, source="user")
            await self.panel_changed("memory")
            summary = "Saved to quarantine for review." if note.quarantined else "Remembered."
            await c.send({"type": "task.done", "id": tid, "ok": True, "summary": summary})
            return
        if panel.team.classify_role(text) == "curator":
            names = {str(w.get("name") or w.get("task") or "") for w in self.skills.store.read_personal()}
            drafts = self.curator.run_pass(self.activity.rows(200), existing_skill_names=names)
            self.team.last_curator_run = time.time()
            await self.panel_changed("memory")
            await self.panel_changed("agents")
            await c.send({"type": "task.done", "id": tid, "ok": True, "summary": f"Curator found {len(drafts)} draft(s)."})
            return
        kept = saved_jobs.jobs.take(text, self.jobs.folder) if getattr(c, "by", "") not in ("schedule", "project") else None
        if kept is not None:  # "every weekday at 8, open my mail": for later, not for now
            self.activity.add(text, "pc" if c.local else "phone", kept.startswith("Saved."), kept)
            if c.local:
                await c.send({"type": "note", "text": kept})
            await c.send({"type": "task.done", "id": tid, "ok": kept.startswith("Saved."), "summary": kept})
            await self.panel_changed("jobs")
            await self.panel_changed("activity")
            return
        fr = getattr(self, "first_run", None)
        need, prov = PLANNER_KEYS.get(current_model(), ("", ""))
        if fr is not None and need and need not in fr.saved_names():
            # No key for the chosen planner yet: the bar's box turns into a key field.
            await c.send({"type": "task.done", "id": tid, "ok": False,
                          "summary": f"I need an {prov} API key to do that. Paste it in the menu I just opened."
                          .replace("an DeepSeek", "a DeepSeek")})
            await c.send({"type": "key.needed", "name": need})
            return
        if not c.local and self._is_duplicate_task(tid, text):  # a phone can send twice; asking again on the PC means it
            log.info("Ignoring task.start %s: sent twice (%d chars)", tid, len(text))
            return  # the first one answers
        if self.busy:
            await c.send({"type": "error", "message": "busy"})
            return
        fr = getattr(self, "first_run", None)
        if fr is not None and fr.vision_missing():
            await c.send({"type": "task.done", "id": tid, "ok": False, "summary": ""})
            await c.send({"type": "note", "text": f"I'm still getting ready ({fr.message()['pct'] or 0}%). Ask me again when I'm done."})
            return
        self._last_task_text = text
        self.log_begin(text, getattr(c, "by", "pc" if c.local else "phone"))
        if self.ff is not None and self.ff.live and len(text) <= 4000:
            # Echo: with Live on, typing goes to the same live model as speech
            # (Skydive: one model that watches the screen, typed or spoken).
            if not await self.ff.send({"op": "live_text", "text": text}):
                await c.send({"type": "error", "message": "Freefall is not ready yet"})
                await self.log_end(False, "Echo was not ready yet.")
                return
            log.info("Typed request sent to Live (%d chars)", len(text))
            self._typed_tid = tid
            self._quiet_hold()
            await c.send({"type": "task.update", "id": tid, "state": "live", "label": "Sent to Live"})
            return
        if self.ff is not None:
            if await self.start_typed(tid, text):
                return
            self.task_id = tid
            await asyncio.to_thread(self.local_model.start, False)  # clicks need it, Live or not
            if not await self.ff.send({"op": "task", "text": text}):
                await c.send({"type": "error", "message": "Freefall is not ready yet"})
                await self.log_end(False, "Echo was not ready yet.")
                return
            self.ff.task_running = True
            log.info("Task %s started (Freefall, %d chars)", tid, len(text))
            await self.broadcast({"type": "task.update", "id": tid, "state": "running", "label": "Starting"})
            await self.publish_status()
            return
        model = msg.get("model") or agent.DEFAULT_MODEL
        if model not in agent.MODELS:
            await c.send({"type": "error", "message": f"unknown model {model}; using {agent.DEFAULT_MODEL}"})
            model = agent.DEFAULT_MODEL
        t = agent.AgentTask(tid, text, model, self.client_api, self.wmcp, self.broadcast, self.confirm)
        self.task_id = tid
        self.task = asyncio.create_task(t.run(), name=f"task-{tid}")
        log.info("Task %s started (%s, %d chars)", tid, model, len(text))
        self.task.add_done_callback(lambda _t: log.info("Task %s ended", tid))

    def _cancel_pause_expiry(self) -> None:
        t = getattr(self, "_pause_expiry_task", None)
        if t is not None and not t.done():
            t.cancel()
        self._pause_expiry_task = None

    def _schedule_pause_expiry(self, tid: str, ttl_s: float = 600.0) -> None:
        self._cancel_pause_expiry()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _expire() -> None:
            try:
                await asyncio.sleep(ttl_s)
                if getattr(self, "paused", False):
                    self.paused = False
                    await self.broadcast({"type": "task.paused", "paused": False})
                    await self.broadcast({
                        "type": "task.done",
                        "id": tid,
                        "ok": False,
                        "summary": "Paused task expired",
                    })
                    await self.log_end(False, "Paused for too long.")
                    self.task_id = None
            except asyncio.CancelledError:
                pass

        self._pause_expiry_task = loop.create_task(_expire())

    def stop_background(self) -> bool:
        """The saved jobs and the project that run without the screen."""
        jobs, project = self.jobs.stop_quiet(), self.projects.stop()
        return jobs or project

    def stop_task(self, reason: str) -> bool:
        if self.ff is not None:
            if not self.busy and not getattr(self, "paused", False) and not self.live_working:
                return self.stop_background()  # nothing on the screen: then it is meant for these
            self.paused = False
            self._cancel_pause_expiry()
            log.info("Stopping task %s (%s)", self.task_id, reason)
            loop = asyncio.get_running_loop()
            loop.create_task(self.ff.send({"op": "stop"}))
            if self.live_working:
                loop.create_task(self.end_live_task(ok=False, summary="Stopped."))
            return True
        if self.busy:
            log.info("Stopping task %s (%s)", self.task_id, reason)
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_result(False)
            self.task.cancel()
            return True
        return False

    def stop_from_hook(self) -> None:
        """Esc twice on the PC (hook thread)."""
        if self.loop:
            self.loop.call_soon_threadsafe(self.stop_task, "Esc twice on the PC")
            self.loop.call_soon_threadsafe(self.stop_background)

    # --- screen stream ----------------------------------------------------
    async def stream(self, c: Client) -> None:
        last_sent = 0.0
        sent_version = -1
        try:
            while c.fps > 0:
                interval = 1.0 / c.fps
                t0 = time.monotonic()
                version = c.stream_version
                force = version != sent_version or (t0 - last_sent) >= HEARTBEAT_S
                async with self.grab_lock:
                    jpeg = await asyncio.to_thread(self.grabber.grab, c.max_width, c.jpeg_quality, force)
                if jpeg is not None and version == c.stream_version:
                    sent_version = version
                    await c.ws.send(b"\x01" + jpeg)
                    last_sent = time.monotonic()
                await asyncio.sleep(max(0.0, interval - (time.monotonic() - t0)))
        except (ConnectionClosed, asyncio.CancelledError):
            pass
        except Exception as exc:  # noqa: BLE001
            log.warning("Screen stream stopped: %r", exc)
            await c.send({"type": "error", "message": "screen stream failed"})

    def set_stream(self, c: Client, fps: float, max_width: int | None = None, quality: str = "normal") -> None:
        if quality not in ("normal", "high") or (max_width is not None and type(max_width) is not int):
            raise ValueError("invalid stream options")
        high = quality == "high"
        if max_width is None:
            max_width = 1920 if high else 800
        c.fps = max(1.0, min(8.0, float(fps)))
        c.max_width = max(320, min(3840 if high else 1600, max_width))
        c.jpeg_quality = 88 if high else 60
        c.stream_version += 1
        if c.stream_task is None or c.stream_task.done():
            c.stream_task = asyncio.create_task(self.stream(c), name="screen")

    def stop_stream(self, c: Client) -> None:
        c.fps = 0
        if c.stream_task:
            c.stream_task.cancel()
            c.stream_task = None

    # --- connection -------------------------------------------------------
    async def handler(self, ws: ServerConnection) -> None:
        c = Client(ws)
        self.clients.add(c)
        log.info("Client connected from %s", c.addr)
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    if raw[:1] == b"\x02":
                        await self.phone_audio(c, raw)
                    continue
                try:
                    msg = json.loads(raw)
                    kind = msg.get("type")
                except (ValueError, AttributeError):
                    await c.send({"type": "error", "message": "bad json"})
                    continue
                if kind == "hello":
                    await c.send({"type": "hello", "name": socket.gethostname(), "version": VERSION, "busy": self.busy,
                                  "engine": ENGINE, "features": FEATURES})
                    if self.ff is not None:
                        await c.send(self.status())
                        if (question := self.open_question()) is not None:
                            if not c.local:
                                await c.send(question)
                            elif not str(question.get("id", "")).startswith(saved_jobs.OURS):  # those are in the panel on the PC
                                await c.send({k: v for k, v in question.items() if k not in ("picture", "at")})
                    if c.local and not getattr(self, "_announced", False):
                        self._announced = True
                        asyncio.create_task(self.announce_update(c))
                elif kind == "ping":
                    await c.send({"type": "pong"})
                elif kind == "task.start":
                    await self.start_task(c, msg)
                elif kind == "task.stop":
                    if not self.stop_task("Stop in the bar" if c.local else "Stop on the phone"):
                        await c.send({"type": "error", "message": "no task running"})
                elif kind == "task.resume":
                    self.paused = False
                    self._cancel_pause_expiry()
                    if self.ff is not None:
                        await self.ff.send({"op": "resume"})
                        await self.broadcast({"type": "task.paused", "paused": False})
                        await self.broadcast({
                            "type": "task.update",
                            "id": self.task_id or "live",
                            "state": "running",
                            "label": "Resuming…",
                        })
                    else:
                        await c.send({"type": "error", "message": "no paused task"})
                elif kind == "confirm.reply":
                    if not self.reply(str(msg.get("confirm_id", "")), bool(msg.get("approved"))):
                        await c.send({"type": "error", "message": "unknown or expired confirm_id"})
                elif kind == "screen.subscribe":
                    try:
                        self.set_stream(c, msg.get("fps", 2), msg.get("max_width"), msg.get("quality", "normal"))
                    except (TypeError, ValueError):
                        await c.send({"type": "error", "message": "bad screen.subscribe"})
                elif kind == "screen.unsubscribe":
                    self.stop_stream(c)
                elif kind in ("live.cancel_turn", "live.undo"):
                    if self.ff is None or not self.ff.live and kind == "live.cancel_turn":
                        await c.send({"type": "error", "message": "Live is off"})
                        continue
                    req = {"op": kind}
                    if kind == "live.undo":
                        steps = msg.get("steps", 1)
                        if type(steps) is not int or not 1 <= steps <= 5:
                            await c.send({"type": "error", "message": "steps must be an integer from 1 to 5"})
                            continue
                        req["steps"] = steps
                        if not self.ff.live:
                            await self.undo_closed(c, steps)
                            continue
                        self.log_begin("Undo", "pc" if c.local else "phone")
                    if not await self.ff.send(req):
                        await c.send({"type": "error", "message": "Freefall is not ready yet"})
                elif kind in ("live.start", "live.stop") and self.ff is not None:
                    phone = c if msg.get("source") == "phone" else None
                    # Bar auto-listen must not steal an already-running Live session.
                    if kind == "live.start" and msg.get("auto") and self.ff.live and not self.ff.quiet:
                        await c.send({"type": "live.state", "on": True, "error": None})
                        continue
                    if not await self.set_live(kind == "live.start", bool(msg.get("speak")), phone):
                        await c.send({"type": "error", "message": "Freefall is not ready yet"})
                elif kind == "voice.set" and self.ff is not None:
                    if not await self.set_voice(bool(msg.get("on"))):
                        await c.send({"type": "error", "message": "Freefall is not ready yet"})
                elif kind == "status":
                    await c.send(self.status())
                elif await panel.handle(self, c, str(kind), msg):
                    pass
                elif c.local and kind in LOCAL_KINDS:
                    await self.local_request(c, kind, msg)
                else:
                    await c.send({"type": "error", "message": f"unknown type {kind!r}"})
        except ConnectionClosed:
            pass
        finally:
            self.stop_stream(c)
            self.clients.discard(c)
            if c is self.live_phone:  # its microphone is gone: Live ends
                self.live_phone = None
                if self.ff is not None and self.ff.live:
                    await self.ff.send({"op": "live", "on": False})
            log.info("Client from %s disconnected", c.addr)

    # --- the Echo bar (loopback port only) ---------------------------------
    async def local_request(self, c: "Client", kind: str, msg: dict) -> None:
        if kind == "key.set":
            # From the bar's key field. The key is never logged or echoed back.
            fr = getattr(self, "first_run", None)
            name = str(msg.get("name", ""))
            ok = fr is not None and await asyncio.to_thread(fr.save_key, str(msg.get("key", "")).strip(), name)
            msg = None
            label = {"ANTHROPIC_API_KEY": "Anthropic", "OPENAI_API_KEY": "OpenAI", "DEEPSEEK_API_KEY": "DeepSeek",
                     "GEMINI_API_KEY": "Gemini"}.get(name, "API")
            await c.send({"type": "note", "text": f"{label} key saved" if ok else f"That doesn't look like a {label} key"})
            await self.broadcast_local(self.settings_msg())
        elif kind == "setup.quality":
            fr = getattr(self, "first_run", None)
            if fr is not None:
                await asyncio.to_thread(fr.set_quality, str(msg.get("quality", "")))
                await self.broadcast_local(fr.message())
        elif kind == "app.update":
            asyncio.create_task(self.update(c))
        elif kind == "app.quit":
            log.info("Quit from the Echo bar")
            restore_cursor()
            self.quit()
        elif kind == "voice.talk" and self.ff is not None:
            await self.ff.send({"op": "talk"})
        elif kind == "settings.get":
            await c.send(self.settings_msg())
            if getattr(self, "first_run", None) is not None:
                await c.send(self.first_run.message())
        elif kind == "settings.set":
            model = str(msg.get("model", ""))
            if model in MODELS and model != current_model() and self.ff is not None:
                if self.busy or self.live_working or (self.ff.live and not self.ff.quiet):
                    await c.send({"type": "error", "message": "Stop the task or Live first"})
                    return
                set_model(model)
                log.info("Model set to %s from the Echo bar; restarting Freefall", MODELS[model])
                await self.ff.restart()
            await self.broadcast_local(self.settings_msg())

    async def end_live_task(self, ok: bool = True, summary: str = "") -> None:
        """A request in Live finished: the bar drops its Stop pill, and whoever typed it hears how it went."""
        if self._live_idle is not None and self._live_idle is not asyncio.current_task():
            self._live_idle.cancel()
        self._live_idle = None
        if self.live_working:
            self.live_working = False
            await self.broadcast_local({"type": "task.done", "id": "live", "ok": ok, "summary": ""})
            self._quiet_hold(20.0)
        await self.log_end(ok, summary)
        await self.typed_done(ok=ok, summary=summary)

    def settings_msg(self) -> dict:
        fr = getattr(self, "first_run", None)
        return {"type": "settings", "model": current_model(), "keys": fr.saved_names() if fr is not None else [],
                "update": getattr(self, "update_ver", "")}

    async def watch_updates(self) -> None:
        """Tell the bar when a newer Echo is on GitHub: shortly after start, then every 6 hours.
        Nothing is downloaded until the user picks Install the update in the menu."""
        import updater

        await asyncio.sleep(float(os.environ.get("ECHO_UPDATE_FIRST_S", "20")))
        log.info("Checking GitHub for a newer Echo (this is v%s)", updater.current())
        while True:
            try:
                info = await asyncio.to_thread(updater.check)
                if info["newer"] and info["latest"] != getattr(self, "update_ver", ""):
                    self.update_ver = info["latest"]
                    log.info("Echo v%s is available (this is v%s)", info["latest"], info["current"])
                    await self.broadcast_local({"type": "update.available", "version": info["latest"]})
            except Exception as exc:  # noqa: BLE001 - offline, rate limit: try again later
                log.info("update check skipped: %s", exc)
            await asyncio.sleep(6 * 3600)

    async def update(self, c) -> None:
        """Check for updates (Echo menu, or "update yourself"): the latest GitHub release,
        installed silently if newer. The bar shows it as a card: a spinner while it
        checks, a filling bar while it downloads, then a check or a cross."""
        import updater

        async def card(phase: str, text: str, pct: float = 0.0) -> None:
            await c.send({"type": "update.progress", "phase": phase, "text": text, "pct": pct})

        await card("check", "Checking for updates")
        try:
            info = await asyncio.to_thread(updater.check)
        except Exception as exc:  # noqa: BLE001
            log.warning("update check failed: %s", exc)
            await card("failed", "Couldn't reach GitHub")
            return
        if not info["newer"]:
            await card("latest", f"You're on the latest Echo (v{info['current']})")
            return
        if not updater.installed():
            await card("latest", f"v{info['latest']} is on GitHub")
            return
        if self.busy:
            await card("failed", "Finish the task, then update")
            return
        loop = asyncio.get_running_loop()
        last = [-1]
        ver = info["latest"]

        def prog(pct: int) -> None:
            if pct != last[0]:
                last[0] = pct
                asyncio.run_coroutine_threadsafe(card("download", f"Updating to v{ver}", pct), loop)

        await card("download", f"Updating to v{ver}", 0)
        try:
            exe = await asyncio.to_thread(updater.download, info["url"], prog)
        except Exception as exc:  # noqa: BLE001
            log.warning("update download failed: %s", exc)
            await card("failed", "Download stopped. Try again soon")
            return
        log.info("Installing Echo v%s", ver)
        await card("install", "Installing… back in a few seconds", 100)
        # The new version says it is in when it starts (see announce_update).
        try:
            (HERE / "logs" / "updated_from.txt").write_text(updater.current(), encoding="utf-8")
        except OSError:
            pass
        await asyncio.sleep(1.6)
        updater.run_installer(exe)
        if updater.TEST_API:
            # Dev run: nothing installs; play the first start of the new version.
            (HERE / "logs" / "updated_from.txt").write_text("0.0.0", encoding="utf-8")
            await asyncio.sleep(2.5)
            await self.announce_update(c, test_version=ver)
            return
        # The installer closes Echo within seconds; still here means it never started.
        await asyncio.sleep(90)
        await card("failed", "The update didn't start. Try again")

    async def announce_update(self, c, test_version: str = "") -> None:
        """The first start after an update: a check under the cloud, then what's new."""
        import updater

        marker = HERE / "logs" / "updated_from.txt"
        last = HERE / "logs" / "last_version.txt"  # what ran here before, however it was updated
        now = test_version or updater.current()

        def read(f: Path) -> str:
            try:
                return f.read_text(encoding="utf-8").strip()
            except OSError:
                return ""

        old = read(marker) or read(last)
        if not old:
            # 1.0.3 wrote neither. Its tour file is old; on a fresh install it is seconds old.
            try:
                if time.time() - (HERE.parent / "tour-seen").stat().st_mtime > 600:
                    old = "1.0.3"
            except OSError:
                pass
        try:
            last.write_text(now, encoding="utf-8")
            marker.unlink(missing_ok=True)
        except OSError:
            return  # it could not be remembered: don't say it at every start
        if not old or old == now:
            return
        await asyncio.sleep(0.4 if test_version else 1.2)  # let the cloud appear first
        await c.send({"type": "update.progress", "phase": "done", "text": f"Updated to v{now}!", "pct": 100})
        try:
            news = (HERE / "WHATSNEW.txt").read_text(encoding="utf-8").strip()
        except OSError:
            news = ""
        if news:
            await asyncio.sleep(3.4)  # after the card folds away
            await c.send({"type": "note", "text": news})


    async def broadcast_local(self, msg: dict) -> bool:
        local = [c for c in self.clients if c.local]
        for c in local:
            await c.send(msg)
        return bool(local)

    def process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        path = request.path.split("?", 1)[0]
        if path == "/health":
            # Anyone on the tailnet can read this: it says that Echo runs, not on which PC.
            body = json.dumps({"ok": True, "app": "echo", "version": VERSION}).encode()
            return Response(200, "OK", Headers([("Content-Type", "application/json"),
                                                 ("Content-Length", str(len(body))),
                                                 ("Cache-Control", "no-store")]), body)
        page = phone_web.respond(path, request, self.token)
        if page is not None:
            return page
        if path != "/v1":
            return connection.respond(http.HTTPStatus.NOT_FOUND, "Not found\n")
        if not phone_web.authorized(request, self.token):
            log.warning("Rejected unauthenticated connection from %s", connection.remote_address)
            return connection.respond(http.HTTPStatus.UNAUTHORIZED, "Unauthorized\n")
        return None


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout),
                                  logging.FileHandler(HERE / "logs" / "bridge.log", encoding="utf-8")])
    restore_cursor()  # a crash or kill last time may have left it hidden
    ensure_config()  # before Freefall starts: it reads this file
    hub = Hub(load_token())
    hub.loop = asyncio.get_running_loop()
    hub.update_watch = asyncio.create_task(hub.watch_updates())
    hub.jobs_watch = asyncio.create_task(hub.jobs.loop())
    hub.projects_watch = asyncio.create_task(hub.projects.loop())
    quit_event = asyncio.Event()
    hub.quit = quit_event.set
    tray = None
    if hub.ff is not None and os.environ.get("ECHO_TRAY", "1") == "1":
        from tray import Tray

        tray = Tray(hub, hub.loop, quit_event.set)
        hub.on_status = tray.refresh
        tray.start()
    from first_run import FirstRun

    async def restart_when_free() -> None:
        while hub.busy or hub.live_working:  # never cut a task off
            await asyncio.sleep(0.5)
        await hub.ff.restart()

    def _models_ready() -> None:
        async def swap():
            import importlib
            import local_model as lm
            await asyncio.to_thread(hub.local_model.stop)
            had_stream = bool(lm.STREAM_URL)
            importlib.reload(lm)
            hub.local_model = lm.LocalModel()
            if hub.model_wanted():  # Live was already on: nothing else starts it (2026-12-21)
                await asyncio.to_thread(hub.local_model.start)
            if hub.ff is not None:
                if getattr(hub, "model_watch", None):
                    hub.model_watch.cancel()
                hub.model_watch = asyncio.create_task(hub.local_model.watch(hub.model_wanted))
            if lm.STREAM_URL and not had_stream and hub.ff is not None:
                await restart_when_free()  # the brain reads the stream's address when it starts
            log.info("first run: local model switched on")
        hub.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(swap()))

    def _key_saved() -> None:
        if hub.ff is not None:
            hub.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(restart_when_free()))

    hub.first_run = FirstRun(_models_ready, _key_saved)
    async def _setup_progress() -> None:
        # First run: model download progress in the pill under the cloud.
        fr = hub.first_run
        last = None
        while fr.state["phase"] != "ready":
            st = fr.state
            if st["phase"] == "error":
                if last != "error":
                    last = "error"
                    await hub.broadcast_local(fr.message())
                    why = st["error"]
                    await hub.broadcast_local({"type": "task.done", "id": "setup", "ok": False, "summary": ""})
                    await hub.broadcast_local({"type": "note", "text": why[:1].upper() + why[1:] if "disk" in why
                                               else "The download stopped. It goes on at the next start."})
                await asyncio.sleep(1.0)  # picking the other model starts it again
                continue
            pct = int(st["done"] * 100 / st["total"]) if st["total"] else 0
            if pct != last:
                last = pct
                await hub.broadcast_local(fr.message())
                await hub.broadcast_local({"type": "task.update", "id": "setup", "state": "running",
                                           "label": f"Getting Echo ready · {pct}%"})
            await asyncio.sleep(1.0)
        await hub.broadcast_local(fr.message())
        await hub.broadcast_local({"type": "task.done", "id": "setup", "ok": True, "summary": "Echo is ready."})

    if hub.first_run.models:
        hub.first_run.start_downloads()
        asyncio.create_task(_setup_progress())

    hosts = ["127.0.0.1"]
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", PORT))
        except OSError:
            hosts = []
            log.warning("127.0.0.1:%d is taken by another program: only the Echo bar port is open.", PORT)

    # Freefall's client has its own Esc-twice kill switch; the legacy agent
    # gets this one.
    esc = EscTwice(hub.stop_from_hook)
    if hub.ff is not None:
        await hub.ff.start()
        log.info("Freefall service starting (engine freefall)")
        hub.model_watch = asyncio.create_task(hub.local_model.watch(hub.model_wanted))
    else:
        log.info("Esc-twice kill switch: %s", "on" if esc.start() else "UNAVAILABLE")
        t0 = time.perf_counter()
        try:
            await hub.wmcp.ensure()
            log.info("Windows-MCP ready in %.1fs (%d tools)", time.perf_counter() - t0, len(hub.wmcp.claude_tools))
        except Exception as exc:  # noqa: BLE001
            log.error("Windows-MCP failed to start (will retry on first task): %s", exc)

    async with serve(hub.handler, hosts, PORT, process_request=hub.process_request,
                     select_subprotocol=phone_web.select_subprotocol,
                     max_size=1 << 20, ping_interval=20, ping_timeout=20) as server, \
            serve(hub.handler, "127.0.0.1", LOCAL_PORT, process_request=hub.process_request,
                  max_size=1 << 20, ping_interval=20, ping_timeout=20):
        for h in hosts:
            log.info("Listening on ws://%s:%d/v1  (health: http://%s:%d/health)", h, PORT, h, PORT)
        log.info("Echo bar port: ws://127.0.0.1:%d/v1", LOCAL_PORT)
        try:
            await quit_event.wait()
        finally:
            if tray is not None:
                tray.close()
            hub.stop_task("shutdown")
            esc.stop()
            if hub.ff is not None:
                await hub.ff.close()
            restore_cursor()
            if hub.wmcp is not None:
                await hub.wmcp.close()
            hub.grabber.close()
            await asyncio.to_thread(hub.local_model.stop)


if __name__ == "__main__":
    (HERE / "logs").mkdir(exist_ok=True)
    # One Echo at a time (a second start from the shortcut just exits).
    import win32api
    import win32event
    import winerror

    _mutex = win32event.CreateMutex(None, False, "Local\\EchoPC" + ("" if PORT == 8791 else f"-{PORT}"))
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        sys.exit(0)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
