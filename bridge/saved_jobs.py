"""Runs the saved jobs that are due (freefall/jobs.py keeps them).

A job that needs only files or connected tools runs at its time, in the
background, next to whatever is going on (quiet_jobs.py). Any other is an
ordinary request to the brain: it takes the mouse, so it waits while the PC is
in use, and it is a missed run, reported and not made up for, when it could
not start within a quarter of an hour. Everything that asks first still asks.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from freefall_service import BRAIN_SRC

if str(BRAIN_SRC) not in sys.path:
    sys.path.append(str(BRAIN_SRC))

import quiet_jobs  # noqa: E402
from connected_tools import FOLDER as TOOLS  # noqa: E402
from freefall import connected, jobs  # noqa: E402

FOLDER = Path.home() / ".freefall" / "jobs"
LATE = 15 * 60  # seconds a job may wait for its turn
AWAY = int(os.environ.get("ECHO_JOBS_AWAY", "60"))  # seconds without mouse or keyboard before Echo takes them
OFF = "the PC was off or asleep, or Echo wasn't running"
AT_ONCE = 3  # jobs in the background at the same time
OURS = ("job-", "project-")  # questions from the background: on the PC they are in the panel
log = logging.getLogger("bridge")


def idle_s() -> float:
    """Seconds since the last mouse or keyboard input, Echo's own included."""
    import ctypes
    from ctypes import wintypes

    class Last(ctypes.Structure):
        _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]

    last = Last(ctypes.sizeof(Last), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last)):
        return float("inf")
    return ((ctypes.windll.kernel32.GetTickCount() - last.tick) & 0xFFFFFFFF) / 1000


def in_use() -> str:
    """Why Echo should not take the mouse now, or ""."""
    import ctypes

    state = ctypes.c_int(0)
    ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    if state.value == 1:  # the lock screen or a screen saver
        return "the PC was locked"
    if idle_s() < AWAY:
        return "you were using the PC"
    if state.value in (2, 3, 4):  # a film, a game or a presentation
        return "something was on the full screen"
    return ""


class _Caller:
    """What start_task sees as the one who asks; keeps the answers for us."""

    local, by = True, "schedule"

    def __init__(self) -> None:
        self.heard: list[dict] = []

    async def send(self, msg: dict) -> None:
        self.heard.append(msg)


class SavedJobs:
    def __init__(self, hub, folder: Path = FOLDER, busy_with: Callable[[], str] = in_use, now: Callable[[], float] = time.time,
                 worker: Callable[..., Awaitable[tuple[str, str]]] = quiet_jobs.work, tools: Path = TOOLS):
        self.hub, self.folder, self.busy_with, self.now = hub, folder, busy_with, now
        self.worker, self.tools = worker, tools
        self.quiet: dict[str, asyncio.Task] = {}  # job id: it runs in the background
        self.doing: dict[str, str] = {}
        self.asks: dict[str, tuple[dict, float, asyncio.Future, str]] = {}  # job id, or "project-<id>": the card, until when, the answer, the question
        self.slots = asyncio.Semaphore(AT_ONCE)
        self.waiting: dict[str, tuple[float, str]] = {}  # job id: when it was due, what it waits for
        self.running: str | None = None
        self.untold: list[tuple[jobs.Job, float, str]] = []  # missed runs nobody has heard of yet

    def get(self, job_id: str) -> jobs.Job | None:
        return next((j for j in jobs.every(self.folder) if j.id == job_id), None)

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("saved jobs")
            await asyncio.sleep(5)

    async def tick(self) -> None:
        now, changed = self.now(), False
        for job in jobs.every(self.folder):
            times = jobs.due(job, now)
            if not times:
                changed |= self.waiting.pop(job.id, None) is not None
                continue
            gone = [t for t in times if now - t > LATE]
            if gone:
                _, why = self.waiting.pop(job.id, (0.0, ""))
                self._miss(job, gone, why or OFF)
                changed = True
            if len(gone) == len(times):
                continue
            at = times[-1]
            if job.id in self.quiet:
                continue
            if self._quiet(job):  # it takes nothing from anybody: right now
                self.waiting.pop(job.id, None)
                self._start_quiet(job, at)
                changed = True
                continue
            why = self._not_now()
            if not why:
                self.waiting.pop(job.id, None)
                await self.run(job, at)
                changed = True
                break  # one at a time; the next one has its turn when this is over
            if self.waiting.get(job.id, (0.0, ""))[1] != why:
                first = job.id not in self.waiting
                self.waiting[job.id] = (at, why)
                changed = True
                if first:
                    await self._announce(job, at, why)
        if changed:
            await self.hub.panel_changed("jobs")
        await self.tell()

    # --- in the background --------------------------------------------------------
    def _mark(self) -> str:
        return jobs.mark(self._tools())

    def _tools(self) -> list[str]:
        return [f"{s.name}.{t['name']}" for s in connected.every(self.tools) if s.on for t in s.tools]

    def _quiet(self, job: jobs.Job) -> bool:
        """Can it do without the screen, as far as we know?"""
        known = getattr(self.hub, "skills", None)
        if known is not None and known.store.taught(job.text):
            return False  # the user showed Echo how: with the mouse, step by step
        if os.environ.get("ECHO_JOBS_QUIET", "1") == "0" or not jobs.quiet(job.text, True):
            return False
        tools = self._tools()
        return jobs.quiet(job.text, bool(tools)) and job.screen != jobs.mark(tools) and not self.hub.key_missing()

    def _start_quiet(self, job: jobs.Job, due: float | None = None) -> None:
        before = {k: getattr(job, k) for k in ("seen", "last", "ok", "result", "missed", "why")}
        self._began(job, due)
        log.info("saved job %s starts in the background", job.id)
        self.quiet[job.id] = asyncio.create_task(self._quietly(job.id, job.text, due, before), name=f"job-{job.id}")

    async def _quietly(self, job_id: str, text: str, due: float | None, before: dict) -> None:
        began, run_id, told = time.time(), uuid.uuid4().hex[:10], not due
        mark = self._mark()

        async def doing(what: str) -> None:
            nonlocal told
            self.doing[job_id] = what
            if not told:
                told = True
                await self.hub.broadcast({"type": "note", "text": f"Doing your {jobs.clock(due)} job in the background: “{_short(text)}”. Go on with what you're doing."})
            await self.hub.panel_changed("jobs")

        async def ask(question: str, seconds: float) -> bool:
            return await self.ask(job_id, question, seconds, f"your saved job “{_short(text)}”") is True

        try:
            async with self.slots:
                state, said = await self.worker(text, run_id, ask, doing)
        except asyncio.CancelledError:
            state, said = "failed", "Stopped."
        except Exception:  # noqa: BLE001
            log.exception("saved job %s", job_id)
            state, said = "failed", "It could not run in the background."
        self.quiet.pop(job_id, None)
        self.doing.pop(job_id, None)
        log.info("saved job %s in the background: %s", job_id, state)
        job = self.get(job_id)
        if state == "screen":
            if job is not None:
                for k, v in before.items():
                    setattr(job, k, v)
                job.screen = mark  # known from now on: no second look at it
                jobs.save(job, self.folder)
                if not due:  # they tapped Run now; one that is due has its turn in the next tick
                    if self.hub.busy or self.hub.live_working or self.running:
                        await self.hub.broadcast({"type": "note", "text": f"“{_short(text)}” needs the screen, and I'm still working on something. "
                                                  "Try again when I'm done."})
                    else:
                        await self.run(job)
        else:
            ok = state == "done"
            if job is not None:
                job.ok, job.result = ok, jobs.clean(said)
                jobs.save(job, self.folder)
            self.hub.activity.add(text, "schedule", ok, said, job=run_id, began=began)
            await self.hub.broadcast({"type": "note", "text": f"“{_short(text)}”: {said}" if ok else f"“{_short(text)}” didn't work: {said}"})
            await self.hub.panel_changed("activity")
        await self.hub.panel_changed("jobs")

    def stop_quiet(self) -> bool:
        """Esc twice, or Stop with nothing else running."""
        for task in self.quiet.values():
            task.cancel()
        return bool(self.quiet)

    # A question from the background: a card on the phone, two buttons in the Saved jobs or the Projects tab.
    async def ask(self, about: str, question: str, seconds: float, whose: str, where: str = "Saved jobs", tab: str = "jobs") -> bool | None:
        """`about`: a job's id, or "project-<id>". None when nobody answered."""
        key, answer = uuid.uuid4().hex[:12], asyncio.get_running_loop().create_future()
        msg = {"type": "confirm.request", "id": about if about.startswith("project-") else f"job-{about}", "confirm_id": key, "summary": f"{question} (For {whose}.)"}
        free = self.hub.open_question() is None
        self.asks[about] = (msg, time.monotonic() + seconds, answer, question)
        if free:
            await self.hub.broadcast_phones({**msg, "countdown_s": round(seconds)})
        await self.hub.broadcast_local({"type": "note", "text": f"{jobs.upper(whose)} needs your yes or no. Open {where} in my menu."})
        await self.hub.panel_changed(tab)
        yes, by = None, "stop"
        try:
            yes, by = await asyncio.wait_for(answer, seconds)
        except TimeoutError:
            by = "timeout"
        finally:
            del self.asks[about]
            await self.hub.broadcast_phones({"type": "confirm.resolved", "id": msg["id"], "confirm_id": key, "approved": yes is True, "by": by})
            await self.ask_again()
        await self.hub.panel_changed(tab)
        return yes

    def question(self) -> dict | None:
        """The first one still open, for a phone that connects."""
        for msg, until, *_ in self.asks.values():
            if (left := until - time.monotonic()) > 0:
                return {**msg, "countdown_s": round(left)}
        return None

    async def ask_again(self) -> None:
        """Another question was answered: now there is room for ours."""
        if (msg := self.hub.open_question()) is not None and str(msg.get("id", "")).startswith(OURS):
            await self.hub.broadcast_phones(msg)

    def answer(self, key: str, yes: bool, by: str) -> bool:
        for msg, _, fut, _ in self.asks.values():
            if msg["confirm_id"] == key and not fut.done():
                fut.set_result((yes, by))
                return True
        return False

    # --- on the screen ------------------------------------------------------------
    def _not_now(self) -> str:
        hub = self.hub
        if hub.busy or hub.live_working or getattr(hub, "paused", False) or self.running:
            return "Echo was busy with another request"
        if hub.ff is None or not hub.ff.ready.is_set():
            return "Echo was still starting"
        return self.busy_with()

    async def _announce(self, job: jobs.Job, at: float, why: str) -> None:
        then = {"you were using the PC": "I'll start when you leave the mouse and keyboard alone for a minute",
                "the PC was locked": "The PC is locked. I'll start if it is unlocked",
                "something was on the full screen": "I'll start when nothing is on the full screen"}.get(
                    why, "I'll start as soon as I'm free")
        until = "" if why == "you were using the PC" else f" before {jobs.clock(at + LATE)}"
        await self.hub.broadcast({"type": "note", "text": f"It's time for “{_short(job.text)}”. {then}{until}. "
                                  "Start it now or skip it in Saved jobs."})

    def _miss(self, job: jobs.Job, times: list[float], why: str) -> None:
        job.seen = max(job.seen, times[-1])
        job.missed, job.why = times[-1], why
        jobs.save(job, self.folder)
        self.untold.append((job, times[-1], why))
        more = f" ({len(times)} runs in all)" if len(times) > 1 else ""
        self.hub.activity.add(job.text, "schedule", False,
                              f"Missed {jobs.day_name(times[-1], self.now())} at {jobs.clock(times[-1])}{more}: {why}.")
        log.info("saved job %s missed: %s", job.id, why)

    async def tell(self) -> None:
        """Say which runs were missed, as soon as somebody is there to hear it."""
        if not self.untold or not self.hub.clients:
            return
        said, self.untold = self.untold, []
        job, at, why = said[-1]
        more = f" and {len(said) - 1} more" if len(said) > 1 else ""
        await self.hub.broadcast({"type": "note", "text": f"I missed “{_short(job.text)}” at {jobs.clock(at)}{more}: {why}. "
                                  "You can run it now in Saved jobs."})
        await self.hub.panel_changed("activity")

    def _began(self, job: jobs.Job, due: float | None) -> None:
        now = self.now()
        job.seen = max(job.seen, now) if due else job.seen
        job.last, job.ok, job.result, job.missed, job.why = now, None, "", 0.0, ""
        jobs.save(job, self.folder)

    async def run(self, job: jobs.Job, due: float | None = None) -> None:
        """Start it like a typed request. `due`: the schedule started it, not a tap."""
        self._began(job, due)
        self.running = job.id
        caller = _Caller()
        log.info("saved job %s starts", job.id)
        if due:
            await self.hub.broadcast({"type": "note", "text": f"Starting your {jobs.clock(due)} job: “{_short(job.text)}”. Move the mouse to stop me."})
        try:
            await self.hub.start_task(caller, {"id": "job-" + job.id, "text": job.text})
        except Exception:  # noqa: BLE001
            log.exception("saved job %s", job.id)
            caller.heard.append({"type": "error", "message": "it could not start"})
        # Not started (no key, still getting ready): the answer went to us, so pass it on.
        problem = next((str(m.get("summary") or m.get("message") or m.get("text") or "it could not start") for m in caller.heard
                        if m.get("type") in ("error", "note") or m.get("type") == "task.done" and not m.get("ok") and m.get("summary")), None)
        if problem:
            if self.running:
                self.finished(False, problem)
                self.hub.activity.add(job.text, "schedule", False, problem)
            await self.hub.broadcast({"type": "note", "text": f"“{_short(job.text)}” didn't start: {problem}"})
        await self.hub.panel_changed("jobs")

    def finished(self, ok: bool, result: str) -> None:
        """The request that runs is over (Hub.log_end)."""
        job_id, self.running = self.running, None
        job = self.get(job_id) if job_id else None
        if job is not None:
            job.ok, job.result = ok, jobs.clean(result)
            jobs.save(job, self.folder)

    async def skip(self, job: jobs.Job) -> None:
        self.waiting.pop(job.id, None)
        job.seen = max(job.seen, self.now())
        jobs.save(job, self.folder)

    # --- the panel --------------------------------------------------------------
    def tab(self) -> dict:
        now, rows = self.now(), []
        for job in jobs.every(self.folder):
            wait = self.waiting.get(job.id)
            when = jobs.upper(f"{jobs.days_text(job.days)} at {jobs.clock(job.at)}") if job.at else "When you tap Run now"
            coming = jobs.next_run(job, now)
            about, tone = "", ""
            asks = self.asks.get(job.id)
            if asks:
                when, about, tone = asks[3], when, "wait"  # the question in full: the bar cuts "about" to one line
            elif job.id in self.quiet:
                about, tone = f"In the background: {self.doing.get(job.id, 'Thinking…')}", "wait"
            elif job.id == self.running:
                about, tone = "Running now", "wait"
            elif wait:
                about, tone = f"Due at {jobs.clock(wait[0])}, waiting: {_present(wait[1])}", "wait"
            elif job.missed:
                about, tone = f"Missed {jobs.day_name(job.missed, now)} at {jobs.clock(job.missed)}: {job.why}", "bad"
            elif job.last:
                about = f"Last run {jobs.day_name(job.last, now)} at {jobs.clock(job.last)}" + (f": {job.result}" if job.result else "")
                tone = {True: "ok", False: "bad"}.get(job.ok, "")
            if job.at and not asks:
                when += " · paused" if not job.on else f" · next {jobs.day_name(coming, now)}" if coming else ""

            def button(label: str, kind: str, _id: str = job.id, **more) -> dict:
                return {"label": label, **({"sure": more.pop("sure")} if "sure" in more else {}), "send": {"type": kind, "id": _id, **more}}

            if asks:
                buttons = [button("Allow", "job.answer", confirm_id=asks[0]["confirm_id"], approved=True),
                           button("Don't allow", "job.answer", confirm_id=asks[0]["confirm_id"], approved=False)]
            elif job.id in self.quiet:
                buttons = [button("Stop", "job.stop")]
            else:
                buttons = [] if job.id == self.running else [button("Start now" if wait else "Run now", "job.run")]
            if job.id in self.quiet:
                pass
            elif wait:
                buttons.append(button("Skip", "job.skip"))
            elif job.at:
                buttons.append(button("Pause" if job.on else "Turn on", "job.on", on=not job.on))
            buttons.append(button("Remove", "job.remove", sure="Remove it?"))
            row = {"text": job.text, "sub": when, "about": about, "tone": tone, "buttons": buttons}
            rows.insert(0 if asks else len(rows), row)  # what waits for an answer is on top
        return {"head": "Saved jobs", "rows": rows,
                "note": "Say or type it like: every weekday at 8, open my mail and calendar. "
                        "One that only needs your files or connected tools runs in the background. "
                        "Any other waits while you use the PC, and Echo tells you when it missed one.",
                "empty": "None yet. You can also save something you already asked, from Activity."}

    async def handle(self, c, kind: str, msg: dict) -> bool:
        """What the panel's buttons send."""
        if kind == "job.save":
            row = next((r for r in self.hub.activity.rows(300) if r["t"] == msg.get("t")), None)
            if row is None:
                job, problem = None, "That is no longer in the list."
            elif jobs.HIDDEN in row["text"] or row["text"].endswith("…"):
                job, problem = None, "I didn't keep all of that request, so I can't save it. Ask it once more, with the days and the time."
            else:
                job, problem = jobs.add(row["text"], (), "", self.folder)
            await c.send({"type": "note", "text": problem or f"Saved “{_short(job.text)}”. It is under Saved jobs."})
        elif kind == "job.answer":
            if not self.answer(str(msg.get("confirm_id", "")), msg.get("approved") is True, "pc" if c.local else "phone"):
                await c.send({"type": "note", "text": "That question is closed."})
        elif kind in ("job.run", "job.skip", "job.on", "job.remove", "job.stop"):
            job = self.get(str(msg.get("id", "")))
            if job is None:
                await c.send({"type": "note", "text": "That job is gone."})
            elif kind == "job.stop":
                if task := self.quiet.get(job.id):
                    task.cancel()
            elif kind == "job.run":
                quiet = self._quiet(job)
                if job.id in self.quiet or not quiet and (self.hub.busy or self.hub.live_working or self.running):
                    await c.send({"type": "note", "text": "I'm still working on something. Try again when I'm done."})
                    return True
                waited = self.waiting.pop(job.id, None)
                if waited:
                    await self.skip(job)
                if quiet:
                    self._start_quiet(job)
                else:
                    await self.run(job)
            elif kind == "job.skip":
                await self.skip(job)
            elif kind == "job.on":
                job.on, job.seen, job.missed = bool(msg.get("on")), self.now(), 0.0
                jobs.save(job, self.folder)
            else:
                self.waiting.pop(job.id, None)
                if task := self.quiet.get(job.id):
                    task.cancel()
                jobs.remove(job.id, self.folder)
        else:
            return False
        await self.hub.panel_changed("jobs")
        return True


def _short(text: str) -> str:
    return text if len(text) <= 70 else text[:69].rstrip() + "…"


def _present(why: str) -> str:
    return {"you were using the PC": "you're using the PC", "the PC was locked": "the PC is locked",
            "something was on the full screen": "something is on the full screen",
            "Echo was busy with another request": "Echo is busy", "Echo was still starting": "Echo is still starting"}.get(why, why)
