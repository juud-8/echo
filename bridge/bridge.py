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

import phone_web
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
TAILSCALE = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"

log = logging.getLogger("echo")

# Echo: with ECHO_RECORD=1 (the user's own PC), every request and everything
# Echo did or said is kept, one JSON line each, in logs/history/<date>.jsonl,
# so real use can improve Echo. API keys never pass through here (key.set is
# never recorded), the mic level and voice audio are skipped.
RECORD = os.environ.get("ECHO_RECORD") == "1"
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


LOCAL_KINDS = {"app.quit", "app.update", "key.set", "voice.talk", "settings.get", "settings.set"}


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


def tailscale_dns() -> str | None:
    """This PC's MagicDNS name (None when MagicDNS is off)."""
    try:
        out = subprocess.run([str(TAILSCALE), "status", "--json", "--peers=false"], capture_output=True,
                             text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        d = json.loads(out.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    name = str((d.get("Self") or {}).get("DNSName") or "").rstrip(".")
    return name if name and (d.get("CurrentTailnet") or {}).get("MagicDNSEnabled") else None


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


def tailscale_ip(wait_s: float = 30) -> str | None:
    deadline = time.monotonic() + wait_s
    while True:
        try:
            out = subprocess.run([str(TAILSCALE), "ip", "-4"], capture_output=True, text=True, timeout=10,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            ip = out.stdout.strip().splitlines()[0].strip() if out.returncode == 0 and out.stdout.strip() else ""
            if ip.startswith("100."):
                return ip
        except (OSError, subprocess.SubprocessError, IndexError):
            pass
        if time.monotonic() >= deadline:
            return None
        time.sleep(2)



def friendly_live_error(error):
    """Echo: a Live start/stop error the user can act on, for the PC bar,
    the phone and the glasses (the raw one names WebSocket close codes)."""
    if not error:
        return error
    e = str(error)
    low = e.lower()
    if "credits are depleted" in low or "prepayment" in low or "billing" in low:
        return "Gemini Live is out of credits. Add credits in Google AI Studio, then turn Live on again."
    if "quota" in low or "resource_exhausted" in low or "429" in low:
        return "Gemini Live hit its usage limit. Try again later or check Google AI Studio."
    if "api key" in low or "api_key" in low or "permission" in low or "401" in low or "403" in low:
        return "Gemini Live refused the API key. Check GEMINI_API_KEY with set-keys.ps1."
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
        self._last_task_text: str = ""
        self._last_task_t: float = 0.0
        self._last_task_ok: bool = False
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
                "live": bool(self.ff and self.ff.live), "voice": bool(self.ff and self.ff.voice),
                "recording": bool(self.ff and self.ff.recording),
                "task_id": self.task_id if self.busy else None}

    async def publish_status(self) -> None:
        await self.broadcast(self.status())
        try:
            self.on_status()
        except Exception:  # noqa: BLE001
            log.exception("tray refresh failed")

    # --- Freefall events -> phone messages --------------------------------
    async def on_ff_event(self, ev: dict) -> None:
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
        history(str(kind), task=tid, **{k: v for k, v in ev.items() if k != "ev"})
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
                    self._last_task_ok = True
                    self._last_task_t = time.monotonic()
                    raw_summary = _short_done_summary(raw_summary, self._last_task_text)
                else:
                    self._last_task_ok = False
                await self.broadcast({"type": "task.done", "id": tid, "ok": state == "done",
                                      "summary": raw_summary})
                self.last_say = ""
                self.task_id = None
            await self.publish_status()
        elif kind == "label":
            lbl = str(ev.get("label", ""))
            detail = ev.get("detail")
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
            elif lbl in ("Thinking", "Working"):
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
            elif lbl == "Listening" and self.live_working and self._live_idle is None:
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
            await self.broadcast({"type": "confirm.request", "id": tid, "confirm_id": ev.get("confirm_id"),
                                  "summary": ev.get("summary", "Continue?")})
        elif kind == "confirm.resolved":
            await self.broadcast({"type": "confirm.resolved", "id": tid, "confirm_id": ev.get("confirm_id"),
                                  "approved": bool(ev.get("approved")), "by": ev.get("by", "pc")})
        elif kind == "voice_out":
            if self.live_phone is not None:
                try:
                    await self.live_phone.send_bytes(b"\x03" + bytes.fromhex(str(ev.get("pcm", ""))))
                except ValueError:
                    pass
        elif kind == "interrupted":
            if self.live_phone is not None:
                await self.live_phone.send({"type": "live.interrupted"})
        elif kind == "live":
            if not ev.get("on"):
                self.live_phone = None
            await asyncio.to_thread(self.local_model.live_changed, bool(ev.get("on")))
            await self.broadcast({"type": "live.state", "on": bool(ev.get("on")), "error": friendly_live_error(ev.get("error"))})
            await self.publish_status()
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
            if role == "agent" and text.strip() and self.live_working:
                await self.end_live_task()
            if role == "agent" and text.strip():
                self._last_task_ok = True
                self._last_task_t = time.monotonic()
            if role == "agent" and text.rstrip().endswith(("?", "\uff1f")):
                ask_msg: dict = {"type": "ask", "id": tid, "text": text[:300]}
                choices = ev.get("choices")
                if isinstance(choices, list) and choices:
                    ask_msg["choices"] = [str(x)[:80] for x in choices[:6]]
                await self.broadcast(ask_msg)
        elif kind == "ask":
            text = str(ev.get("text", ""))[:300]
            if text:
                ask_msg = {"type": "ask", "id": tid, "text": text}
                choices = ev.get("choices")
                if isinstance(choices, list) and choices:
                    ask_msg["choices"] = [str(x)[:80] for x in choices[:6]]
                await self.broadcast(ask_msg)
        elif kind == "stopped":
            self.last_say = ""
            if tid:
                await self.broadcast({"type": "task.done", "id": tid, "ok": False, "summary": "Stopped on the PC"})
                self.task_id = None
            self.live_phone = None
            await self.broadcast({"type": "live.state", "on": False, "error": None})
            await self.publish_status()
        elif kind == "error":
            await self.broadcast({"type": "error", "message": str(ev.get("message", ""))[:300]})

    async def start_local_task(self, text: str) -> None:
        """A task typed on the PC (tray menu); the phone sees it too."""
        if self.ff is None or self.busy:
            return
        tid = "pc-" + uuid.uuid4().hex[:8]
        self.task_id = tid
        if not await self.ff.send({"op": "task", "text": text}):
            log.warning("Freefall is not ready: task from the tray dropped")
            return
        self.ff.task_running = True
        log.info("Task %s started from the tray (%d chars)", tid, len(text))
        await self.broadcast({"type": "task.update", "id": tid, "state": "running", "label": "Starting"})
        await self.publish_status()

    async def set_voice(self, on: bool) -> bool:
        if self.ff is None:
            return False
        self.ff.voice = on
        ok = await self.ff.send({"op": "voice", "on": on})
        await self.publish_status()
        return ok

    async def set_live(self, on: bool, speak: bool = False, phone: "Client | None" = None) -> bool:
        """Live on or off. With `phone`, Live hears that phone's microphone
        (the glasses) and speaks back to it; the PC's microphone stays closed."""
        if self.ff is None:
            return False
        if on:
            if self.ff.live:
                if phone is self.live_phone:
                    return True  # already on, same microphone
                # Switch the microphone (PC <-> glasses): end this Live first.
                await self.ff.send({"op": "live", "on": False})
                for _ in range(60):
                    if not self.ff.live:
                        break
                    await asyncio.sleep(0.05)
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
    def _is_duplicate_task(self, text: str) -> bool:
        """True when `text` is near-identical to an active or just-succeeded task."""
        prev = getattr(self, "_last_task_text", "")
        if not prev:
            return False
        age = time.monotonic() - getattr(self, "_last_task_t", 0.0)
        if age > 15.0 or (not self.busy and not getattr(self, "_last_task_ok", False)):
            return False
        stop = {"please", "hey", "echo", "can", "could", "you", "the", "my", "a", "an"}
        a = set(re.findall(r"[a-z0-9]+", prev.lower())) - stop
        b = set(re.findall(r"[a-z0-9]+", text.lower())) - stop
        if not a or not b:
            return prev.strip().lower() == text.strip().lower()
        overlap = len(a & b) / max(len(a), len(b))
        return overlap >= 0.70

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

    async def start_task(self, c: Client, msg: dict) -> None:
        text = str(msg.get("text", "")).strip()
        tid = str(msg.get("id") or uuid.uuid4())[:64]
        history("typed", task=tid, text=text, model=current_model())
        if not text:
            await c.send({"type": "error", "message": "task.start needs text"})
            return
        sc = classify_self_control(text)
        if sc is not None:
            await self._apply_self_control(sc)
            if sc in ("hide_bar", "show_bar", "stop_live", "update_echo"):
                await c.send({"type": "task.done", "id": tid, "ok": True, "summary": "Done."})
                return
        fr = getattr(self, "first_run", None)
        need = {"haiku": "ANTHROPIC_API_KEY", "luna": "OPENAI_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}.get(current_model())
        if fr is not None and need and need not in fr.saved_names():
            # No key for the chosen planner yet: the bar's box turns into a key field.
            prov = {"ANTHROPIC_API_KEY": "Anthropic", "OPENAI_API_KEY": "OpenAI", "DEEPSEEK_API_KEY": "DeepSeek"}[need]
            await c.send({"type": "task.done", "id": tid, "ok": False,
                          "summary": f"Add your {prov} API key in the menu that just opened."})
            await c.send({"type": "key.needed", "name": need})
            return
        if self._is_duplicate_task(text):
            log.info("Ignoring duplicate task.start %s (%r)", tid, text[:80])
            if not self.busy:
                await c.send({"type": "task.done", "id": tid, "ok": True, "summary": "Done."})
            return
        if self.busy:
            await c.send({"type": "error", "message": "busy"})
            return
        self._last_task_text = text
        self._last_task_t = time.monotonic()
        self._last_task_ok = False
        if self.ff is not None and self.ff.live and len(text) <= 4000:
            # Echo: with Live on, typing goes to the same live model as speech
            # (Skydive: one model that watches the screen, typed or spoken).
            if not await self.ff.send({"op": "live_text", "text": text}):
                await c.send({"type": "error", "message": "Freefall is not ready yet"})
                return
            log.info("Typed request sent to Live (%d chars)", len(text))
            await c.send({"type": "task.update", "id": tid, "state": "live", "label": "Sent to Live"})
            return
        if self.ff is not None:
            self.task_id = tid
            if not await self.ff.send({"op": "task", "text": text}):
                await c.send({"type": "error", "message": "Freefall is not ready yet"})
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
                    self.task_id = None
            except asyncio.CancelledError:
                pass

        self._pause_expiry_task = loop.create_task(_expire())

    def stop_task(self, reason: str) -> bool:
        if self.ff is not None:
            if not self.busy and not getattr(self, "paused", False) and not self.live_working:
                return False
            self.paused = False
            self._cancel_pause_expiry()
            log.info("Stopping task %s (%s)", self.task_id, reason)
            loop = asyncio.get_running_loop()
            loop.create_task(self.ff.send({"op": "stop"}))
            if self.live_working:
                loop.create_task(self.end_live_task())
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
                elif kind == "ping":
                    await c.send({"type": "pong"})
                elif kind == "task.start":
                    await self.start_task(c, msg)
                elif kind == "task.stop":
                    if not self.stop_task("task.stop from phone"):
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
                    if self.ff is None or not self.ff.live:
                        await c.send({"type": "error", "message": "Live is off"})
                        continue
                    req = {"op": kind}
                    if kind == "live.undo":
                        steps = msg.get("steps", 1)
                        if type(steps) is not int or not 1 <= steps <= 5:
                            await c.send({"type": "error", "message": "steps must be an integer from 1 to 5"})
                            continue
                        req["steps"] = steps
                    if not await self.ff.send(req):
                        await c.send({"type": "error", "message": "Freefall is not ready yet"})
                elif kind in ("live.start", "live.stop") and self.ff is not None:
                    phone = c if msg.get("source") == "phone" else None
                    # Bar auto-listen must not steal an already-running phone/glasses Live session.
                    if kind == "live.start" and msg.get("auto") and self.ff.live:
                        await c.send({"type": "live.state", "on": True, "error": None})
                        continue
                    if not await self.set_live(kind == "live.start", bool(msg.get("speak")), phone):
                        await c.send({"type": "error", "message": "Freefall is not ready yet"})
                elif kind == "voice.set" and self.ff is not None:
                    if not await self.set_voice(bool(msg.get("on"))):
                        await c.send({"type": "error", "message": "Freefall is not ready yet"})
                elif kind == "status":
                    await c.send(self.status())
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
        elif kind == "settings.set":
            model = str(msg.get("model", ""))
            if model in MODELS and model != current_model() and self.ff is not None:
                if self.busy or self.ff.live:
                    await c.send({"type": "error", "message": "Stop the task or Live first"})
                    return
                set_model(model)
                log.info("Model set to %s from the Echo bar; restarting Freefall", MODELS[model])
                await self.ff.restart()
            await self.broadcast_local(self.settings_msg())

    async def end_live_task(self) -> None:
        """A spoken (Live) task finished: the bar drops its Stop pill."""
        if self._live_idle is not None and self._live_idle is not asyncio.current_task():
            self._live_idle.cancel()
        self._live_idle = None
        if self.live_working:
            self.live_working = False
            await self.broadcast_local({"type": "task.done", "id": "live", "ok": True, "summary": ""})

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
        """Check for updates (Echo menu): the latest GitHub release, installed silently if newer."""
        import updater

        async def label(text: str) -> None:
            await c.send({"type": "task.update", "id": "update", "state": "running", "label": text})

        async def done(ok: bool, text: str) -> None:
            await c.send({"type": "task.done", "id": "update", "ok": ok, "summary": text})

        await label("Checking for updates")
        try:
            info = await asyncio.to_thread(updater.check)
        except Exception as exc:  # noqa: BLE001
            log.warning("update check failed: %s", exc)
            await done(False, "Couldn't reach GitHub to check for updates.")
            return
        if not info["newer"]:
            await done(True, f"Echo is up to date (v{info['current']}).")
            return
        if not updater.installed():
            await done(True, f"Echo v{info['latest']} is out: github.com/{updater.REPO}/releases")
            return
        if self.busy:
            await done(False, f"Echo v{info['latest']} is ready to install: finish the task first.")
            return
        loop = asyncio.get_running_loop()
        last = [-1]

        def prog(pct: int) -> None:
            if pct // 5 != last[0]:
                last[0] = pct // 5
                asyncio.run_coroutine_threadsafe(label(f"Updating to v{info['latest']} · {pct}%"), loop)

        try:
            exe = await asyncio.to_thread(updater.download, info["url"], prog)
        except Exception as exc:  # noqa: BLE001
            log.warning("update download failed: %s", exc)
            await done(False, "The update download stopped. Try again in a bit.")
            return
        log.info("Installing Echo v%s", info["latest"])
        await done(True, f"Installing v{info['latest']}: Echo restarts by itself.")
        await asyncio.sleep(1.0)
        updater.run_installer(exe)

    async def broadcast_local(self, msg: dict) -> bool:
        local = [c for c in self.clients if c.local]
        for c in local:
            await c.send(msg)
        return bool(local)

    def process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        path = request.path.split("?", 1)[0]
        if path == "/health":
            body = json.dumps({"ok": True, "name": socket.gethostname(), "version": VERSION}).encode()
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
    quit_event = asyncio.Event()
    hub.quit = quit_event.set
    tray = None
    if hub.ff is not None and os.environ.get("ECHO_TRAY", "1") == "1":
        from tray import Tray

        tray = Tray(hub, hub.loop, quit_event.set)
        hub.on_status = tray.refresh
        tray.start()
    from first_run import FirstRun

    def _models_ready() -> None:
        async def swap():
            import importlib
            import local_model as lm
            await asyncio.to_thread(hub.local_model.stop)
            importlib.reload(lm)
            hub.local_model = lm.LocalModel()
            if hub.ff is not None:
                if getattr(hub, "model_watch", None):
                    hub.model_watch.cancel()
                hub.model_watch = asyncio.create_task(hub.local_model.watch(lambda: bool(hub.ff and hub.ff.live)))
            log.info("first run: local model switched on")
        hub.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(swap()))

    def _key_saved() -> None:
        if hub.ff is not None:
            hub.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(hub.ff.restart()))

    def _set_planner(model: str) -> bool:
        if model not in MODELS or hub.ff is None or hub.busy or hub.ff.live:
            return False
        if model != current_model():
            set_model(model)
            log.info("Planner set to %s from Echo settings; restarting Freefall", MODELS[model])
            hub.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(hub.ff.restart()))
            hub.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(
                hub.broadcast_local({"type": "settings", "model": model})))
        return True

    hub.first_run = FirstRun(_models_ready, _key_saved, current_model, _set_planner)
    async def _setup_progress() -> None:
        # First run: model download progress in the pill under the cloud.
        fr = hub.first_run
        last = None
        while fr.state["phase"] == "downloading":
            st = fr.state
            pct = int(st["done"] * 100 / st["total"]) if st["total"] else 0
            if pct != last:
                last = pct
                await hub.broadcast_local({"type": "task.update", "id": "setup", "state": "running",
                                           "label": f"Getting Echo ready · {pct}%"})
            await asyncio.sleep(1.0)
        ok = fr.state["phase"] == "ready"
        await hub.broadcast_local({"type": "task.done", "id": "setup", "ok": ok,
                                   "summary": "Echo is ready." if ok else "Download paused: it resumes next start."})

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
        hub.model_watch = asyncio.create_task(hub.local_model.watch(lambda: bool(hub.ff and hub.ff.live)))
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
