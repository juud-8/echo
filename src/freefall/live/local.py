"""Echo: Live with no cloud model. The user's request goes straight to the
local operator (GUI-Owl on this PC: sees the screen, decides, clicks and
types), then Live's own done() screen check runs. A failed check retries
once with what went wrong. Replies are text (transcripts); speech in comes
from local speech-to-text when the `stt` callable is set.

Spec: `local` or `local:<anything>` (the operator itself is cfg.operator,
e.g. "owl:http://127.0.0.1:8081/v1").
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import os
import re
import time
from typing import AsyncIterator, Sequence

from .. import instant as _instant
from ..early_start import (
    ClauseTracker,
    adaptive_end_ms,
    extract_instant_reversible,
    final_confirms_partial,
)
from ..types import Frame, ToolSpec
from . import winctl
from .base import LiveEvent
from .pending import InstantPlan, InstantScroll

RETRIES = 1
POPUP_RETRIES = 3  # a warning still on screen says what went wrong: worth more tries


QUESTION_S = 120.0  # how long a question Echo asked waits for its answer
NOISE = {"thank you", "thanks", "you", "bye", "okay", "ok", "hmm", "uh", "um"}


_SELF_CTRL_PATTERNS: list[tuple[str, str]] = [
    ("hide_bar", r"^(?:please\s+)?(?:hide|hide\s+yourself|hide\s+(?:the\s+)?(?:orb|bar|echo|cursor)|go\s+away|minimize\s+echo|esc[oó]ndete|oc[uú]ltate)(?:\s+please)?[.!]*$"),
    ("show_bar", r"^(?:please\s+)?(?:show\s+yourself|show\s+(?:the\s+)?(?:orb|bar|echo)|come\s+back|mu[eé]strate|vuelve)(?:\s+please)?[.!]*$"),
    ("stop_live", r"^(?:please\s+)?(?:stop\s+listening|pause\s+listening|turn\s+off\s+live|go\s+to\s+sleep|deja\s+de\s+escuchar)(?:\s+please)?[.!]*$"),
    ("mute_voice", r"^(?:please\s+)?(?:be\s+quiet|quiet|mute\s+yourself|shut\s+up|stop\s+talking|don'?t\s+talk|c[aá]llate|silencio)(?:\s+please)?[.!]*$"),
    ("unmute_voice", r"^(?:please\s+)?(?:unmute\s+yourself|unmute\s+echo|speak\s+again|talk\s+to\s+me)(?:\s+please)?[.!]*$"),
    ("update_echo", r"^(?:hey\s+echo[,.]?\s+)?(?:please\s+|can\s+you\s+|could\s+you\s+|go\s+ahead\s+and\s+)?(?:update\s+(?:yourself|echo)(?:\s+for\s+me)?|(?:check|look|search)\s+(?:for\s+)?(?:an?\s+|any\s+)?(?:new\s+)?updates?\s+for\s+(?:echo|yourself)|(?:are\s+there|is\s+there|do\s+you\s+have)\s+(?:an?\s+|any\s+)?(?:new\s+)?(?:updates?|versions?)\s+(?:for|of)\s+(?:you|echo)|(?:is\s+there\s+)?a\s+new(?:er)?\s+version\s+of\s+(?:you|echo)|actual[ií]zate|actualiza\s+echo)(?:\s+please)?[.!?]*$"),
    ("clear_ui", r"^(?:please\s+)?(?:clear\s+(?:that|it|the\s+bubble|the\s+screen|the\s+notes?|notes?)|dismiss(?:\s+that)?|quita\s+eso|borra\s+eso)(?:\s+please)?[.!]*$"),
]


# Teaching requests: open the place AND point at the thing, so never an instant open.
_log = logging.getLogger(__name__)
_CLOSES = re.compile(r"\b(?:close|quit|exit|shut)\b", re.I)
_SHOW_ME = re.compile(
    r"\b(?:show\s+me|where\s+(?:is|are|do|can|to)|point\s+(?:at|to)|how\s+(?:do|can|would)\s+i|teach\s+me|"
    r"guide\s+me|walk\s+me|mu[eé]strame|d[oó]nde\s+(?:est[aá]|se)|c[oó]mo\s+(?:se|puedo))\b",
    re.I,
)


# A question about what is in front of the user ("Is this kettle any good?", "Summarise this page").
_ABOUT_THE_SCREEN = re.compile(
    r"\b(?:this|these|here|on\s+(?:the|my)\s+screen|(?:the|my)\s+(?:page|screen|window)|est[aeo]s?|aqu[ií]|(?:la|mi)\s+(?:p[aá]gina|pantalla|ventana))\b",
    re.I,
)


def classify_self_control(text: str) -> str | None:
    """Route voice/text requests about Echo itself BEFORE the planner so Echo
    controls its own UI/voice/Live state without touching any user application."""
    import re as _re

    s = " ".join((text or "").strip().split())
    if not s or len(s) > 80:
        return None
    for action, pat in _SELF_CTRL_PATTERNS:
        if _re.fullmatch(pat, s, _re.I):
            return action
    return None


def _short_done_reply(summary: str, goal: str = "") -> str:
    """Short spoken/shown completion: 'Done.' for actions (no URLs/long recaps),
    short direct answer when the user asked a question."""
    import re as _re

    s = _re.sub(r"https?://\S+", "", (summary or "")).strip()
    s = _re.sub(r"\s{2,}", " ", s).strip(" .,:;-")
    if not s or s.lower() in ("done", "completed", "finished", "ok"):
        return "Done."
    if _re.search(r"\?|\b(?:what|who|where|when|why|how|which|tell\s+me|read\s+me|explain|describe|summari[sz]e|sum\s+up|convert|translate"
                  r"|resum(?:e|en|ir)\s+(?:est[aeo]s?|el|la)|traduce|describe|explica|dime|l[eé]eme)\b", goal or "", _re.I):
        return s[:220]
    if len(s) > 48 or _re.match(r"^(?:opened|navigated|clicked|typed|scrolled|created|saved|switched|set|went)\b", s, _re.I):
        return "Done."
    return s[:120]


class Vad:
    """Energy voice-activity detection: an utterance is speech above an
    adaptive noise floor, ended by END_MS of quiet, with PRE_MS of pre-roll."""

    # Echo (user, 2026-12-21: a quiet first request or a short "continue" got
    # no reply): MIN_MS 350 -> 250 and a lower start bar (700 -> 450), and once
    # speech started a quieter bar keeps a soft last syllable in it.
    END_MS, PRE_MS, MIN_MS, MAX_MS = 600, 300, 250, 30_000
    START_RMS, KEEP_RMS = 450.0, 300.0
    # Echo (BRIEF-13/20 #8): after this much quiet, what was said so far is
    # transcribed at once (adapted from RealtimeSTT early silence preview);
    # the early transcript also tunes `end_ms` (360 ms complete vs 850 ms hold).
    EARLY_MS = 180
    # Echo (BRIEF-15): rolling partial snapshots during longer continuous speech.
    PARTIAL_START_MS = 700
    PARTIAL_STEP_MS = 400

    def __init__(self):
        self.floor = 300.0
        self.speech = bytearray()
        self.pre = bytearray()
        self.voiced_ms = 0.0
        self.quiet_ms = 0.0
        self.end_ms = float(self.END_MS)
        self.last_partial_voiced_ms = 0.0
        self.active = False

    @staticmethod
    def rms(pcm: bytes) -> float:
        import array
        import math

        a = array.array("h")
        a.frombytes(pcm[: len(pcm) // 2 * 2])
        return math.sqrt(sum(v * v for v in a) / len(a)) if a else 0.0

    def feed(self, pcm: bytes, rate: int) -> bytes | None:
        ms = len(pcm) / 2 / rate * 1000
        level = self.rms(pcm)
        bar = max(self.START_RMS, self.floor * 2.5) if not self.active else max(self.KEEP_RMS, self.floor * 1.8)
        loud = level > bar
        if level <= max(self.START_RMS, self.floor * 2.5):
            self.floor = 0.95 * self.floor + 0.05 * level
        if not self.active:
            self.pre += pcm
            keep = int(rate * 2 * self.PRE_MS / 1000)
            del self.pre[: max(0, len(self.pre) - keep)]
            if loud:
                self.active, self.speech, self.voiced_ms, self.quiet_ms = True, bytearray(self.pre), ms, 0.0
                self.end_ms = float(self.END_MS)
                self.last_partial_voiced_ms = 0.0
            return None
        self.speech += pcm
        if loud:
            self.voiced_ms += ms
            self.quiet_ms = 0.0
            self.end_ms = float(self.END_MS)
        else:
            self.quiet_ms += ms
        total = len(self.speech) / 2 / rate * 1000
        if self.quiet_ms >= self.end_ms or total >= self.MAX_MS:
            self.active = False
            self.end_ms = float(self.END_MS)
            self.pre = bytearray()
            out, self.speech = bytes(self.speech), bytearray()
            return out if self.voiced_ms >= self.MIN_MS else None
        return None


class SpeechUnavailable(RuntimeError):
    """The speech server is up but this half of it cannot work; the text says why and what to do."""


def _speech_answer(r):
    if r.status_code == 503:
        raise SpeechUnavailable(str(r.json().get("error") or "Speech is not available.")[:300])
    r.raise_for_status()
    return r


def _speech_error(what: str, exc: Exception) -> str:
    return f"{what}: {exc if isinstance(exc, SpeechUnavailable) else type(exc).__name__}"


def _spoken_parts(text: str) -> list[str]:
    """Whole sentences, so a long reply starts playing after its first one. Short ones stay together."""
    parts: list[str] = []
    for s in re.split(r"(?<=[.!?…])\s+(?=[^a-z\s])", text.strip()):
        if parts and len(parts[-1]) < 40:
            parts[-1] += " " + s
        elif s:
            parts.append(s)
    return parts


async def http_stt(pcm: bytes, rate: int, url: str = "") -> str:
    """Transcribe on this PC (local-ai/stt_server.py, Parakeet v3 on the CPU)."""
    import os

    import httpx

    url = url or os.environ.get("ECHO_STT_URL", "http://127.0.0.1:8793")
    async with httpx.AsyncClient(timeout=20, trust_env=False) as c:
        r = _speech_answer(await c.post(f"{url}/transcribe", params={"rate": rate}, content=pcm))
        return r.json().get("text", "")


async def http_tts(text: str, url: str = "") -> bytes:
    """Speak on this PC (local-ai/stt_server.py /speak, Kokoro on the CPU)."""
    import os

    import httpx

    url = url or os.environ.get("ECHO_STT_URL", "http://127.0.0.1:8793")
    async with httpx.AsyncClient(timeout=20, trust_env=False) as c:
        r = _speech_answer(await c.post(f"{url}/speak", content=text.encode("utf-8")[:4000]))
        return r.content


class LocalLiveBackend:
    max_fps = 2.0
    audio_rate = 16_000
    prefers_crops = False
    streams_frames = False

    # Echo: a question in a reply while working does not stop the task.
    keeps_working_on_questions = True
    says_results = True  # it says how the request ended itself: `done` need not say it as well

    def __init__(self, model: str = "owl", stt=None, tts=None, interpreter=None, *, early_start: bool = True):
        self.model = model or "owl"
        # The Live agent (set by it): hold(), steer(), stop_task(),
        # open_confirm(), voice_confirm(), recent_steps().
        self.host = None
        # async (heard, state, confirm_open, question_open) -> voice move;
        # None: every utterance is a new request (the old behaviour).
        self.interpreter = interpreter
        self.pause_stt = True
        self.early_start = early_start
        self._busy = False
        self._question = ""
        self._question_t = 0.0
        self.name = f"local:{self.model}"
        self.stt = stt  # async (pcm16 bytes, rate) -> str | None, or None
        self.tts = tts  # async (text) -> PCM16 24 kHz, or None
        self._q: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self._ids = itertools.count(1)
        self._goal = ""
        self._tries = 0
        self._phase: dict[str, str] = {}  # call id -> "operate" | "done"
        self.vad = Vad()
        self._early: asyncio.Task | None = None  # speech-to-text started in the pause
        self._partial_task: asyncio.Task | None = None  # rolling partial STT during long speech
        self._clauses = ClauseTracker()
        self._spec_gen: int = -1
        self._spec_clause: str = ""
        self._spec_mode: str = ""
        self._spec_call_id: str = ""
        self._spec_done: bool = False
        self._spec_ok: bool = False
        self._spec_summary: str = ""
        self._spec_extending: bool = False
        self._spec_done_ev: asyncio.Event | None = None
        self._finalizing_gen: int = -1
        self._last_voiced_t: float | None = None
        self._final_task: asyncio.Task | None = None
        self._closed = False

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        if not any(getattr(t, "name", "") == "operate" for t in tools):
            raise RuntimeError("Local Live needs a local operator: set operator = \"owl:http://127.0.0.1:8081/v1\"")

    def reconnects(self) -> int:
        return 0

    def idle_s(self) -> float:
        return 0.0

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        return True  # the operator reads the newest frame itself

    def _clear_spec(self) -> None:
        if self._partial_task is not None and not self._partial_task.done():
            self._partial_task.cancel()
        self._partial_task = None
        self._spec_gen = -1
        self._spec_clause = ""
        self._spec_mode = ""
        self._spec_call_id = ""
        self._spec_done = False
        self._spec_ok = False
        self._spec_summary = ""
        self._spec_extending = False
        self._spec_done_ev = None

    def discard_partial(self) -> None:
        """A hard stop invalidates this recording, including late STT results."""
        self._phase.pop(self._spec_call_id, None)
        self._clear_spec()
        self._clauses.reset()
        self._busy = False
        if self._early:
            self._early.cancel()
            self._early = None
        self.vad = Vad()

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        """Mic PCM16 at audio_rate: cut into utterances by energy, each one
        transcribed on this PC (local-ai/stt_server.py) and run as a request."""
        if self.stt is None or not pcm:
            return
        was = self.vad.active
        floor = self.vad.floor
        utterance = self.vad.feed(pcm, rate)
        if self.vad.active and self.vad.quiet_ms == 0.0:
            clock = getattr(getattr(self.host, "s", None), "clock", None)
            if clock is not None:
                self._last_voiced_t = clock.now()
        if self.vad.active and not was:
            self._clauses.reset()
            if self._final_task and not self._final_task.done():
                self._final_task.cancel()
            if self._spec_gen >= 0 or self._spec_extending:
                await self._cancel_speculative()
            self._finalizing_gen = -1
            self._clear_spec()
            if self._busy and self.host is not None:
                self.host.hold(True)  # speech started: no new action until we know what it means
            elif self.host is not None and hasattr(self.host, "local_speech_started"):
                self.host.local_speech_started()
        elif was and not self.vad.active and not utterance and self.host is not None:
            self.host.hold(False)  # too short to be speech
        if self.pause_stt:
            self._early_step(pcm, rate, floor, was, utterance)
        if utterance:
            gen = self._clauses.generation
            self._finalizing_gen = gen
            early, self._early = self._early, None
            if self._partial_task is not None and not self._partial_task.done():
                self._partial_task.cancel()
            self._partial_task = None
            speech_end_t = self._last_voiced_t
            self._final_task = asyncio.create_task(
                self._heard(utterance, rate, early, gen=gen, speech_end_t=speech_end_t)
            )

    def _early_step(self, pcm: bytes, rate: int, floor: float, was: bool, utterance) -> None:
        """Echo: start transcribing in the pause before the utterance ends;
        any sound after it (even a quiet last word) throws that run away.
        Echo (BRIEF-15): also dispatch complete stable clauses speculatively
        while the user is still speaking (reversible steps only)."""
        v = self.vad
        gen = self._clauses.generation
        if self._early is not None and Vad.rms(pcm) > max(450.0, floor * 2.0):
            if self.early_start and self._spec_gen != gen and not self._busy and not self.listening():
                # Keep the mid-sentence pause STT running as a partial so a
                # completed clause can trigger speculative early-start even
                # when speech resumes before STT returns, while clearing
                # self._early so _heard() never reuses the truncated text.
                if self._partial_task is not None and not self._partial_task.done():
                    self._partial_task.cancel()
                self._partial_task = self._early
            else:
                self._early.cancel()
            self._early = None
        if (v.active and self._early is None and v.quiet_ms >= Vad.EARLY_MS
                and v.voiced_ms >= Vad.MIN_MS and self.stt is not None):
            self._early = asyncio.get_running_loop().create_task(
                self._transcribe_early(bytes(v.speech), rate, gen, paused=True)
            )
        if (
            self.early_start
            and v.active
            and not self._busy
            and not self.listening()
            and self._spec_gen != gen
            and self._early is None
            and (self._partial_task is None or self._partial_task.done())
            and v.voiced_ms >= Vad.PARTIAL_START_MS
            and v.voiced_ms - v.last_partial_voiced_ms >= Vad.PARTIAL_STEP_MS
            and self.stt is not None
        ):
            v.last_partial_voiced_ms = v.voiced_ms
            self._partial_task = asyncio.get_running_loop().create_task(
                self._transcribe_early(bytes(v.speech), rate, gen, paused=False)
            )
        if was and not v.active and not utterance:
            if self._early is not None:
                self._early.cancel()
                self._early = None
            if self._partial_task is not None and not self._partial_task.done():
                self._partial_task.cancel()
                self._partial_task = None

    async def _transcribe_early(self, pcm: bytes, rate: int, gen: int, *, paused: bool) -> str | None:
        try:
            text = await self.stt(pcm, rate)
        except Exception:
            return None  # retry on the complete utterance
        if (
            paused
            and text
            and self.vad.active
            and self.vad.quiet_ms > 0.0
            and gen == self._clauses.generation
            and gen != self._finalizing_gen
            and os.environ.get("ECHO_ADAPTIVE_EOT", "1") != "0"
        ):
            m_inst = _instant.match(text)
            is_fast = (
                _instant.instant_plan_lines(text) is not None
                or (
                    m_inst is not None
                    and (
                        m_inst.kind != "open"
                        or str(m_inst.text or "").lower().startswith(("ms-settings:", "http://", "https://"))
                    )
                )
            )
            self.vad.end_ms = float(
                adaptive_end_ms(text, voiced_ms=self.vad.voiced_ms, is_instant_or_workflow=is_fast)
            )
            if _CLOSES.search(text):  # "... on the second screen" may still come, and closed is closed
                self.vad.end_ms = max(self.vad.end_ms, float(Vad.END_MS))
        if text and self.early_start and gen == self._clauses.generation and gen != self._finalizing_gen:
            await self._on_partial_text(text, paused=paused, gen=gen)
        return text

    async def _on_partial_text(self, text: str, *, paused: bool, gen: int) -> None:
        if (
            not self.early_start
            or self._closed
            or self._busy
            or self.listening()
            or gen != self._clauses.generation
            or gen == self._finalizing_gen
            or self._spec_gen == gen
        ):
            return
        from . import secrets
        from .agent import undo_steps

        # A partial must not change the process's stored credentials.
        cleaned = (text or "").strip()
        if secrets.contains_assignment(cleaned):
            return
        clause = self._clauses.feed(cleaned, paused=paused)
        if not clause or undo_steps(clause):  # an undo waits for the whole sentence
            return
        if await self._window_plan(clause) is not None:
            return  # so do window requests: they take no time, and the end may name the screen
        await self._start_speculative(clause, gen)

    async def _start_speculative(self, clause: str, gen: int) -> None:
        """Start planning or running a reversible instant clause while the user
        is still speaking; irreversible steps hold in LiveAgent until final."""
        prefix = self._instant_reversible_lines(clause)
        if prefix:
            # Only the instant prefix ran. The rest still needs a planner,
            # even if the paused transcript already contained several clauses.
            lines, clause = prefix
        self._spec_gen = gen
        self._spec_clause = clause
        self._spec_done = False
        self._spec_ok = False
        self._spec_summary = ""
        self._spec_extending = False
        self._spec_done_ev = asyncio.Event()
        self._goal, self._tries, self._busy = clause, 0, True
        if self.host is not None and hasattr(self.host, "begin_speculative"):
            self.host.begin_speculative(clause, gen, managed=True)
        await self._q.put(LiveEvent("activity", active=True))
        await self._q.put(LiveEvent("transcript_in", text=clause, final=False))
        if prefix:
            self._spec_mode = "instant"
            self._spec_call_id = await self._call("act", {"lines": lines})
            return
        self._spec_mode = "operate"
        self._spec_call_id = await self._call("operate", {"goal": clause})

    def _instant_reversible_lines(self, clause: str) -> tuple[list[str], str] | None:
        """Instant reversible prefix (open app/folder, scroll, safe nav key)."""
        if _SHOW_ME.search(clause):
            return None
        try:
            from .. import instant

            ring = getattr(getattr(self.host, "s", None), "ring", None)
            frame = ring.newest() if ring is not None else None
            if frame is None or "\n" in clause:
                return None
            st = getattr(self.host.s, "state", None) or {}
            app = st.get("front_program") or st.get("frontmost_app")
            hit = extract_instant_reversible(clause, app=app if isinstance(app, str) else None)
            if hit is None:
                return None
            intent, lead = hit
            if intent.kind not in ("press", "open", "scroll"):
                return None
            lines = list(instant.plan(intent, frame.width, frame.height, None))
            if intent.kind == "scroll" and len(lines) == 1:
                lines = InstantScroll(lines[0], self.host.s, frame)
            return (lines, lead) if lines else None
        except Exception:
            return None

    async def _heard(
        self,
        pcm: bytes,
        rate: int,
        early: asyncio.Task | None = None,
        *,
        gen: int | None = None,
        speech_end_t: float | None = None,
    ) -> None:
        try:
            text = None
            if early is not None:
                try:
                    text = await early
                except Exception:
                    text = None  # fall back to the whole utterance
            if text is None:
                text = await self.stt(pcm, rate)
            text = (text or "").strip()
        except Exception as exc:
            if gen != self._clauses.generation or self._closed:
                return
            await self._cancel_speculative()
            await self._q.put(LiveEvent("error", text=_speech_error("local speech", exc)))
            return
        if self._closed or (gen is not None and gen != self._clauses.generation):
            return
        if self.host is not None and hasattr(self.host, "note_speech_end"):
            self.host.note_speech_end(speech_end_t)
        from . import secrets

        captured = secrets.capture(text)  # before the transcript goes anywhere
        if gen is not None and gen == self._spec_gen and self._spec_clause:
            await self._reconcile_speculative(captured)
            return
        await self.understand(captured)

    async def _cancel_speculative(self, text: str = "", verdict: str = "cancelled") -> None:
        if self._spec_gen < 0 and not self._spec_extending:
            return
        self._phase.pop(self._spec_call_id, None)
        if self.host is not None and hasattr(self.host, "abandon_speculative"):
            await self.host.abandon_speculative(text, verdict)
        self._clear_spec()
        self._busy = False

    async def _reconcile_speculative(self, text: str) -> None:
        """Compare the final transcript against the speculative run: confirm
        (releasing held irreversible steps), extend, or abandon + roll back."""
        clause = self._spec_clause
        mode = self._spec_mode
        done_ev = self._spec_done_ev
        verdict = final_confirms_partial(clause, text)
        if verdict == "exact":
            self._spec_gen = -1
            self._goal = text
            await self._q.put(LiveEvent("transcript_in", text=text, final=True))
            await self._q.put(LiveEvent("activity", active=False))
            if self.host is not None and hasattr(self.host, "confirm_speculative"):
                self.host.confirm_speculative(text, "exact")
            if self._spec_done:
                ok, summary = self._spec_ok, self._spec_summary
                self._clear_spec()
                if mode == "instant" and ok:
                    await self._say("Done.")
                elif mode == "instant":
                    await self._say("I couldn't confirm the first action.", ok=False)
                elif mode == "operate" and ok:
                    self._summary = summary if summary and summary != "Done" else ""
                    await self._call("done", {"summary": self._summary or text})
                else:
                    await self._call("operate", {"goal": text})
            return

        if verdict == "extends":
            self._spec_gen = -1
            self._goal = text
            self._spec_extending = True
            await self._q.put(LiveEvent("transcript_in", text=text, final=True))
            await self._q.put(LiveEvent("activity", active=False))
            spec = self.host.confirm_speculative(text, "extends") if (self.host is not None and hasattr(self.host, "confirm_speculative")) else None
            if mode == "instant":
                if done_ev is not None and not self._spec_done:
                    try:
                        async with asyncio.timeout(3.0):
                            await done_ev.wait()
                    except TimeoutError:
                        await self._cancel_speculative()
                        await self._say("I couldn't confirm the first action.", ok=False)
                        return
                if not self._spec_ok:
                    self._clear_spec()
                    await self._say("I couldn't confirm the first action.", ok=False)
                    return
                ran = "; ".join(spec.ran_lines) if (spec and spec.ran_lines) else clause
                self._clear_spec()
                await self._call("operate", {"goal": f"{text}\n(Already done while listening: {ran}. Continue with the rest.)"})
                return
            if self._spec_done:
                ran = "; ".join(spec.ran_lines) if spec else ""
                self._clear_spec()
                hint = f"\n(Already done while listening: {ran}. Continue with the rest.)" if ran else ""
                await self._call("operate", {"goal": text + hint})
            else:
                self._spec_extending = False
                if self.host is not None and hasattr(self.host, "extend_goal"):
                    self.host.extend_goal(text)
                elif self.host is not None and hasattr(self.host, "steer"):
                    self.host.steer(f"Full request: {text}")
            return

        # Invalidate the queued tool before announcing a fresh request.
        await self._cancel_speculative(text, verdict)
        if verdict == "cancelled":
            await self._q.put(LiveEvent("user_said", text=text))
            await self._q.put(LiveEvent("activity", active=False))
            await self._say("Okay, cancelled.")
            return
        await self._new_request(text)

    def listening(self) -> bool:
        """Busy, or waiting for an answer: words go through voice.py."""
        confirm = self.host.open_confirm() if self.host is not None else None
        return self.interpreter is not None and self.host is not None and bool(self._busy or confirm or self._question)

    async def understand(self, text: str) -> None:
        """What the user said or typed: a new request when Echo is idle,
        otherwise what they meant (voice.py)."""
        from ..audio.utterance import is_stop
        from .agent import is_cancel_phrase, is_resume_phrase

        if self._question and self._question_t and time.monotonic() - self._question_t > QUESTION_S:
            self._question = ""  # nobody answered: later talk is not the answer
        if not re.search(r"\w", text):  # silence or a cough: never an answer, never a request
            if self.host is not None:
                self.host.hold(False)
            return
        if self.host is not None and hasattr(self.host, "active_paused_task") and self.host.active_paused_task() is not None:
            if is_resume_phrase(text):
                await self._q.put(LiveEvent("user_said", text=text))
                await self.host.resume_paused("voice")
                return
            if is_cancel_phrase(text) or is_stop(text):
                await self._q.put(LiveEvent("user_said", text=text))
                self.host.clear_paused(notify=True)
                await self._say("Okay, stopped.")
                return
            # A brand-new spoken request supersedes the paused task.
            if len(text.strip(" .!?,")) >= 3 and text.lower().strip(" .!") not in NOISE:
                self.host.clear_paused()
        confirm = self.host.open_confirm() if self.host is not None else None
        listening = bool(confirm or self._question)
        if not self._busy and getattr(getattr(self.host, "s", None), "lesson", None) is not None:
            await self._new_request(text)  # it watches the user: this is about that (lesson.py)
            return
        if not listening and not self._busy and is_stop(text):
            # "Stop" with nothing running (or said to somebody else): there is nothing to do.
            # 2026-12-21: "para, para, para..." reached the planner, which clicked a Stop button.
            if self.host is not None:
                self.host.hold(False)
            return
        if not listening and (len(text.strip(" .!?,")) < 3 or text.lower().strip(" .!") in NOISE):
            if self.host is not None:
                self.host.hold(False)
            return
        if self.interpreter is None or self.host is None or not (self._busy or listening):
            await self._new_request(text)
            return
        await self._q.put(LiveEvent("user_said", text=text))
        try:
            from . import voice

            recent = self.host.recent_steps()
            state = voice.state_text(self._goal, self._busy, self._question, confirm[1] if confirm else "", recent)
            move = await self.interpreter(text, state, bool(confirm), bool(self._question))
        except Exception as exc:
            await self._q.put(LiveEvent("error", text=f"voice: {type(exc).__name__}"))
            move = {"do": "new", "goal": text, "add": "", "say": ""}
        if move.get("do") == "continue" and not self._busy:
            # 2026-12-21: Echo asked "Want me to try opening it again?", the user said
            # "No, just look at the screen" and the model read it as "no" to a
            # confirmation that was not open: silently dropped. With nothing running,
            # real words are never thrown away: they answer the question or start a request.
            move = {"do": "answer" if self._question else "new", "goal": "" if self._question else text,
                    "add": "", "say": ""}
        if move.get("do") == "reply" and not self._busy and not confirm and _ABOUT_THE_SCREEN.search(text):
            # 2026-12-22: with an old question of Echo's still open, "What does this page say about
            # bulbs?" got "I can't see any bulbs". This step sees no screen; the planner does.
            move = {"do": "new", "goal": text, "add": "", "say": ""}
        await self._act_on(move, text)

    async def _new_request(self, text: str) -> None:
        # The user wins: a new request stops the one still running. Cancel it
        # here, before the hold lets go, so its held lines never run.
        self._question = ""
        if self._busy and self.host is not None:
            self.host.stop_task()
        await self._q.put(LiveEvent("activity", active=True))
        await self._q.put(LiveEvent("transcript_in", text=text, final=True))
        await self._q.put(LiveEvent("activity", active=False))
        if self.host is not None:
            self.host.hold(False)
        from .agent import undo_steps

        if self.host is not None and undo_steps(text):
            return  # the transcript above started it (LiveAgent.start_undo): not a second time from here
        await self._start(text)

    async def undone(self, sent: int, app: str, reason: str) -> None:
        """Say what an undo did. Ctrl+Z was pressed; what it takes back is up to the app."""
        name = app.removesuffix(".exe").removesuffix(".EXE")
        name = name[:1].upper() + name[1:]
        if sent:
            text = f"I pressed undo in {name}" + (f" {sent} times" if sent > 1 else "") + ("." if not reason else ", then had to stop.")
        elif reason.startswith("busy"):
            text = "I'm still working. Say stop first, then undo."
        elif reason == "stopped early":
            text = "The undo was cut short. Look at the app before you try again."
        elif reason:
            text = f"I didn't undo anything. {name or 'The app I changed'} isn't in front any more, or the safety check stopped it."
        else:
            text = "There is nothing I can undo. I can take back typing and edits inside an app, not files I moved or pages I opened."
        await self._say(text, ok=sent > 0)

    async def _act_on(self, move: dict, heard: str) -> None:
        """Echo: carry out what the user meant (voice.py)."""
        host, do = self.host, move.get("do", "continue")
        if do == "new":
            await self._new_request(move["goal"])
            return
        if do == "answer":
            self._question = ""
            goal = move["goal"] or f"{self._goal}\n(The user answered: {heard})"
            await self._new_request(goal)
            return
        if do == "stop":
            host.stop_task()
            host.hold(False)
            self._busy = False
            await self._say(move.get("say") or "Okay, stopped.", done=False)
            return
        if do in ("approve", "deny"):
            host.voice_confirm(do == "approve")
        if move.get("add") and do in ("add", "approve"):
            host.steer(move["add"])
        host.hold(False)
        if move.get("say") and do != "continue":
            await self._say(move["say"], done=False)

    async def send_text(self, text: str) -> None:
        # Echo's own notes and nudges ("[Echo] ...", "[Freefall note] ...")
        # are for a chatting model; the local loop finishes or fails by itself.
        if text.lstrip().startswith("["):
            return
        await self._start(text.split("\n[")[0].strip())

    async def _start(self, goal: str) -> None:
        if not goal:
            return
        from .. import projects

        if (said := projects.take(goal)) is not None:  # "start a project: ...": the bridge does it, in the background
            await self._say(said)
            return
        self_action = classify_self_control(goal)
        if self_action is not None:
            await self._handle_self_control(self_action)
            return
        from .. import curator, jobs, memory, modes, team, tidy, typing_intent

        modes.follow()  # it may have been changed in the menu or on the phone
        if (new_mode := modes.classify_mode_command(goal)) is not None:
            spec = modes.ModeStore().set_mode(new_mode)
            modes.follow()
            await self._say(f"Switched to {spec.label} mode.")
            return
        if tidy.classify_tidy_command(goal):
            await self._handle_self_control("clear_ui")
            await self._say("Tidied up.")
            return
        if (fact := memory.classify_remember_command(goal)) is not None:
            mstore = modes.ModeStore()
            mem = memory.MemoryStore(memory.default_folder(mstore.load().get("obsidian_vault", "")))
            note = mem.remember(fact, source="user")
            await self._say("Saved to quarantine for review." if note.quarantined else "Remembered.")
            return
        if team.classify_role(goal) == "curator":
            from .. import activity

            act_dir = os.environ.get("ECHO_ACTIVITY_DIR", "").strip()
            rows = activity.Activity(act_dir).rows(200) if act_dir else []
            drafts = curator.Curator().run_pass(rows)
            await self._say(f"Curator found {len(drafts)} draft{'s' if len(drafts) != 1 else ''}.")
            return

        host = getattr(self, "host", None)
        store = getattr(host, "workflows", None)
        said = None
        if getattr(host, "s", None) is not None:
            from . import lesson

            said = await lesson.take(host, goal, self._tell) or lesson.missing(store, goal)
        said = said or jobs.take(goal)  # Echo: "every weekday at 8, open my mail" is kept, not done now
        if said is not None:
            await self._say(said)
            return
        self._goal, self._tries, self._busy = goal, 0, True
        # A task the user showed Echo is done the way they showed it, whatever else its name could mean.
        taught = store is not None and store.taught(goal) is not None
        if not taught and (plan := await self._window_plan(goal)) is not None:
            if plan.lines:
                await self._call("act", {"lines": InstantPlan(plan.lines)})
            else:
                await self._say(plan.say, ok=False)
            return
        if getattr(self, "host", None) is not None:  # what "they aren't closed" is about (agent.py before_this)
            self.host.previous_request = getattr(self, "_answered", None)
        lines = None if taught else (self._instant_lines(goal) or self._instant_lines(typing_intent.unwrap_conversational(goal)) or await self._named_box_type(goal) or await self._named_clicks(goal))
        if lines:
            # Echo (BRIEF-13): "scroll down", "press escape", "open Spotify" run
            # at once through act (same gates), without the cloud planner.
            await self._call("act", {"lines": lines})
            return
        await self._call("operate", {"goal": goal})

    async def _tell(self, text: str) -> None:
        """Something Echo has to say by itself: not over a request that runs."""
        if not self._busy:
            await self._say(text)

    async def _window_plan(self, goal: str) -> winctl.Plan | None:
        """ "Close the Notepad windows on the second screen", "switch to Chrome", "open Bambu Studio" while
        it runs: Windows knows its windows by name, so this takes no look at the screen and no model."""
        s = getattr(getattr(self, "host", None), "s", None)
        if s is None or _SHOW_ME.search(goal) or not winctl.available(s):
            return None
        try:
            desk = winctl.desktop()
            wins, lefts = await asyncio.to_thread(lambda: (desk.windows(), desk.screens()))
            if (plan := winctl.match(goal, wins, lefts)) is not None:
                return plan
            from ..typing_intent import unwrap_conversational

            intent = _instant.match(goal) or _instant.match(unwrap_conversational(goal))
            if intent is not None and intent.kind == "open" and (app := winctl.opened_app(f'open "{intent.text}"')):
                if winctl.already_open(app, wins, goal) is not None:
                    return winctl.Plan((f'window.focus "{app}"',))
        except Exception:
            _log.exception("window request not understood")  # the planner takes it
        return None

    async def _named_box_type(self, goal: str) -> list[str] | None:
        """Deterministic 'type <X> into <box>' when that input box is visible on screen."""
        from .. import commands, instant, typing_intent

        intent = typing_intent.parse_box_type(goal)
        query = getattr(getattr(self.host, "resolver", None), "ax_query", None)
        if intent is None or query is None or _SHOW_ME.search(goal):
            return None
        try:
            async with asyncio.timeout(0.7):
                cands = await query() or []
        except Exception:
            return None
        hits = {}
        for c in cands:
            role = str(c.get("role") or "").lower()
            title = str(c.get("title") or c.get("label") or c.get("placeholder") or "")
            if c.get("enabled") is not False and role in typing_intent.EDITABLE_FOCUS_ROLES and (
                instant.same_name(title, intent.box) or intent.box.lower() in title.lower()
            ):
                hits[(c.get("x"), c.get("y"))] = title
        if len(hits) != 1:
            return None
        box_title = next(iter(hits.values()))
        target = box_title if '"' not in box_title else intent.box
        plan = [f'click @"{target}"', "type " + commands.quote(intent.text)]
        if intent.submit:
            plan.append("press enter")
        return InstantPlan(plan)

    async def _named_clicks(self, goal: str) -> list[str] | None:
        """ "click Export" with Export in front of the user: Windows lists it by name, so nobody has
        to think about it. Only an exact name that is there once; anything else is the planner's."""
        from .. import instant

        names = instant.click_names(goal)
        query = getattr(getattr(self.host, "resolver", None), "ax_query", None)
        if not names or query is None or _SHOW_ME.search(goal):
            return None
        try:
            async with asyncio.timeout(0.7):
                cands = await query() or []
        except Exception:
            return None
        hits = {}
        for c in cands:
            title = str(c.get("title") or c.get("label") or "")
            if c.get("enabled") is not False and c.get("role") not in ("text", "field", "window", "group") and instant.same_name(title, names[0]):
                hits[(c.get("x"), c.get("y"))] = title
        if len(hits) != 1:
            return None
        title = next(iter(hits.values()))
        return InstantPlan([f'click @"{n}"' for n in ([title] if '"' not in title else [names[0]]) + names[1:]])

    def _instant_lines(self, goal: str) -> list[str] | None:
        if _SHOW_ME.search(goal):
            return None  # "show me where X is": the planner points at it (note.show)
        try:
            from .. import instant

            ring = getattr(getattr(self.host, "s", None), "ring", None)
            frame = ring.newest() if ring is not None else None
            if frame is None or "\n" in goal:
                return None
            st = getattr(self.host.s, "state", None) or {}
            app = st.get("front_program") or st.get("frontmost_app")
            target_app = getattr(self.host.s, "target_app", None)
            allow_web = (not target_app) or instant.is_browser(target_app)
            intent = instant.match(
                goal,
                app=app if isinstance(app, str) else None,
                web_search=allow_web,
            )
            if intent is not None and intent.kind in ("press", "open", "scroll"):
                lines = list(instant.plan(intent, frame.width, frame.height, None))
                if intent.kind == "scroll" and len(lines) == 1:
                    return InstantScroll(lines[0], self.host.s, frame)
                return lines or None
            if not target_app:
                plan_lines = instant.instant_plan_lines(goal, web_search=allow_web)
                if plan_lines:
                    return InstantPlan(plan_lines)
            return None
        except Exception:
            return None

    def pending_call(self, call_id: str) -> bool:
        return call_id in self._phase

    async def _call(self, name: str, args: dict) -> str:
        cid = f"local_{next(self._ids)}"
        self._phase[cid] = name
        await self._q.put(LiveEvent("tool_call", call_id=cid, name=name, args=args))
        return cid

    async def _handle_self_control(self, action: str) -> None:
        """Handle requests about Echo itself without touching any user app or calling the planner."""
        self._busy = False
        s = getattr(self.host, "s", None)
        if action == "mute_voice":
            self._muted = True
            await self._q.put(LiveEvent("turn_complete"))
            return
        if action == "unmute_voice":
            self._muted = False
            await self._say("Voice is back on.")
            return
        if action in ("clear_ui", "hide_bar"):
            if s is not None:
                try:
                    await s.emit("ink.draw", shape="note_hide", params={"id": "all"})
                    await s.label("Listening")
                except Exception:
                    pass
            if getattr(self.host, "_screen_notes", None):
                self.host._screen_notes.clear()
            await self._q.put(LiveEvent("turn_complete"))
            return
        if action == "update_echo":
            # The Echo app (bridge) checks GitHub and installs; nothing on screen to do here.
            await self._q.put(LiveEvent("turn_complete"))
            return
        if action in ("show_bar", "stop_live"):
            if s is not None:
                try:
                    await s.label("Listening")
                except Exception:
                    pass
            await self._q.put(LiveEvent("turn_complete"))
            return

    async def _say(self, text: str, done: bool = True, ok: bool = True) -> None:
        """Speak; done=False for a remark while the task goes on, ok=False when the request did not work."""
        if done:
            self._busy = False
            if self._goal:
                self._answered = (self._goal, text, time.monotonic())
        # The whole text at once: making the voice takes seconds, and the next request must not get this text.
        await self._q.put(LiveEvent("transcript_out", text=text, final=True, ok=ok))
        # A typed request has no listener: no voice is made for it.
        if self.tts is not None and not getattr(self, "_muted", False) and getattr(self.host, "speak", True):
            try:
                for part in _spoken_parts(text):
                    pcm = await self.tts(part)
                    for i in range(0, len(pcm), 9600):  # 200 ms chunks at 24 kHz
                        await self._q.put(LiveEvent("audio_out", audio=pcm[i : i + 9600]))
            except Exception as exc:
                await self._q.put(LiveEvent("error", text=_speech_error("local voice", exc)))
        await self._q.put(LiveEvent("turn_complete"))

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        if call_id not in self._phase:
            return  # superseded or duplicate reply
        phase = self._phase.pop(call_id)
        summary = str(result.get("summary") or result.get("error") or "").strip()
        if call_id and call_id == self._spec_call_id:
            self._spec_done = True
            self._spec_ok = bool(result.get("ok"))
            self._spec_summary = summary
            if self._spec_done_ev is not None:
                self._spec_done_ev.set()
            spec = getattr(self.host, "speculative", None)
            if (
                self._spec_extending
                or result.get("abandoned")
                or (spec is not None and not spec.is_final)
                or self._spec_gen >= 0
            ):
                return
            self._spec_call_id = ""
        if result.get("abandoned"):
            return
        if phase == "act":
            error = str(result.get("error") or "")
            if result.get("say"):  # window lines say what happened, also when an app asks about saving first
                await self._say(str(result["say"]), ok=not result.get("replan"))
                return
            if result.get("replan") and self._busy:
                # Stopped part way (e.g. a popup after an open): the planner looks
                # at the screen and finishes it. Never "Done." for lines that did not run.
                await self._call("operate", {"goal": self._goal})
                return
            if result.get("ok"):
                await self._say("Done.")
            elif error == "stopped by the user" or "denied" in error or not self._busy:
                self._busy = False  # stopped or refused: never start new work after that
            else:  # the planner takes it from here (not what it seemed)
                await self._call("operate", {"goal": self._goal})
            return
        if phase == "operate":
            from .owl_plan import NEEDS_KEY, NOT_FOR_ME, UPDATE_MARK

            if NOT_FOR_ME in summary:
                # Overheard talk: nothing to say or do (the Echo app hides the mark and rests).
                self._busy = False
                await self._q.put(LiveEvent("transcript_out", text=NOT_FOR_ME))
                await self._q.put(LiveEvent("turn_complete"))
                return
            if NEEDS_KEY in summary:
                self._busy = False
                await self._q.put(LiveEvent("transcript_out", text=NEEDS_KEY))
                await self._q.put(LiveEvent("turn_complete"))
                return
            if UPDATE_MARK in summary:
                # The planner decided the user meant Echo itself: the Echo app updates
                # (it watches for the mark); nothing to say or check on screen.
                self._busy = False
                await self._q.put(LiveEvent("transcript_out", text=UPDATE_MARK))
                await self._q.put(LiveEvent("turn_complete"))
                return
            if result.get("ok") and result.get("answered"):
                await self._say(summary or "Done.")
                return
            if result.get("ok"):
                self._summary = summary if summary and summary != "Done" else ""
                await self._call("done", {"summary": self._summary or self._goal})
            elif summary.startswith("Needs you:"):
                self._question = summary.removeprefix("Needs you:").strip()
                self._question_t = time.monotonic()
                await self._say(self._question)
            elif result.get("error") == "stopped by the user":
                self._busy = False
                return
            elif result.get("final"):  # the planner declined, or its account or connection is the problem
                await self._say(summary, ok=False)
            elif self._tries < RETRIES and not summary.startswith("Impossible"):
                self._tries += 1
                await self._call("operate", {"goal": f"{self._goal}\n(Last try stopped: {summary[:160]}. Continue from the current screen.)"})
            else:
                await self._say(f"I couldn't finish that: {summary[:200].rstrip('.') or 'it did not work'}.", ok=False)
        elif phase == "done":
            if result.get("ok") and not result.get("unverified"):
                await self._say(_short_done_reply(getattr(self, "_summary", ""), self._goal))
            elif result.get("ok"):
                await self._say("I couldn't confirm whether it worked.", ok=False)
            elif self._tries < (POPUP_RETRIES if result.get("popup") else RETRIES):
                self._tries += 1
                prev = f" You previously reported: {self._summary[:160]}." if getattr(self, "_summary", "") else ""
                # What the check saw (a dialog still open, a missing file): the retry must know.
                why = f" {str(result['error'])[:240]}" if result.get("error") else ""
                await self._call(
                    "operate",
                    {
                        "goal": (
                            f"{self._goal}\n"
                            f"(The screen check did not confirm it is done yet.{prev}{why} "
                            "Check the current screen: if another window covers the target app/browser bring it "
                            "forward first, if a page is still loading wait, if the requested info is below the "
                            "fold scroll so it is visible, or finish what is missing before calling done.)"
                        )
                    },
                )
            else:
                await self._say("I tried, but the screen does not show it done.", ok=False)

    async def events(self) -> AsyncIterator[LiveEvent]:
        while not self._closed:
            ev = await self._q.get()
            if ev.kind == "closed":
                return
            yield ev

    async def close(self) -> None:
        self._closed = True
        if self._final_task and not self._final_task.done():
            self._final_task.cancel()
        if self._early is not None and not self._early.done():
            self._early.cancel()
        self._early = None
        if self._partial_task is not None and not self._partial_task.done():
            self._partial_task.cancel()
        self._partial_task = None
        await self._q.put(LiveEvent("closed"))


def create(model: str, config, **kw) -> LocalLiveBackend:
    interpreter = None
    try:
        from ..providers import get_provider
        from . import voice

        provider = get_provider(getattr(config, "provider", "") or "anthropic:claude-haiku-5-5", config)

        async def interpreter(heard, state, confirm_open, question_open):
            return await voice.interpret(provider, heard, state, confirm_open, question_open)
    except Exception:
        interpreter = None
    early_start = config is None or (
        getattr(config, "early_start", "auto") != "off" and getattr(config, "stt_early", "auto") != "off"
    )
    backend = LocalLiveBackend(model, stt=http_stt, tts=http_tts, interpreter=interpreter, early_start=early_start)
    backend.pause_stt = getattr(config, "stt_early", "auto") != "off"
    return backend
