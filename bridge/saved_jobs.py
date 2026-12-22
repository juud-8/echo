"""Runs the saved jobs that are due (freefall/jobs.py keeps them).

A job waits while the PC is in use, and it is a missed run, reported and not
made up for, when it could not start within a quarter of an hour. It is an
ordinary request to the brain, so everything that asks first still asks.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

from freefall_service import BRAIN_SRC

if str(BRAIN_SRC) not in sys.path:
    sys.path.append(str(BRAIN_SRC))

from freefall import jobs  # noqa: E402

FOLDER = Path.home() / ".freefall" / "jobs"
LATE = 15 * 60  # seconds a job may wait for its turn
AWAY = int(os.environ.get("ECHO_JOBS_AWAY", "60"))  # seconds without mouse or keyboard before Echo takes them
OFF = "the PC was off or asleep, or Echo wasn't running"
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
    def __init__(self, hub, folder: Path = FOLDER, busy_with: Callable[[], str] = in_use, now: Callable[[], float] = time.time):
        self.hub, self.folder, self.busy_with, self.now = hub, folder, busy_with, now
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

    async def run(self, job: jobs.Job, due: float | None = None) -> None:
        """Start it like a typed request. `due`: the schedule started it, not a tap."""
        now = self.now()
        job.seen = max(job.seen, now) if due else job.seen
        job.last, job.ok, job.result, job.missed, job.why = now, None, "", 0.0, ""
        jobs.save(job, self.folder)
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
            if job.id == self.running:
                about, tone = "Running now", "wait"
            elif wait:
                about, tone = f"Due at {jobs.clock(wait[0])}, waiting: {_present(wait[1])}", "wait"
            elif job.missed:
                about, tone = f"Missed {jobs.day_name(job.missed, now)} at {jobs.clock(job.missed)}: {job.why}", "bad"
            elif job.last:
                about = f"Last run {jobs.day_name(job.last, now)} at {jobs.clock(job.last)}" + (f": {job.result}" if job.result else "")
                tone = {True: "ok", False: "bad"}.get(job.ok, "")
            if job.at:
                when += " · paused" if not job.on else f" · next {jobs.day_name(coming, now)}" if coming else ""

            def button(label: str, kind: str, _id: str = job.id, **more) -> dict:
                return {"label": label, **({"sure": more.pop("sure")} if "sure" in more else {}), "send": {"type": kind, "id": _id, **more}}

            buttons = [] if job.id == self.running else [button("Start now" if wait else "Run now", "job.run")]
            if wait:
                buttons.append(button("Skip", "job.skip"))
            elif job.at:
                buttons.append(button("Pause" if job.on else "Turn on", "job.on", on=not job.on))
            buttons.append(button("Remove", "job.remove", sure="Remove it?"))
            rows.append({"text": job.text, "sub": when, "about": about, "tone": tone, "buttons": buttons})
        return {"head": "Saved jobs", "rows": rows,
                "note": "Say or type it like: every weekday at 8, open my mail and calendar. "
                        "A job waits while you use the PC, and Echo tells you when it missed one.",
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
        elif kind in ("job.run", "job.skip", "job.on", "job.remove"):
            job = self.get(str(msg.get("id", "")))
            if job is None:
                await c.send({"type": "note", "text": "That job is gone."})
            elif kind == "job.run":
                if self.hub.busy or self.hub.live_working or self.running:
                    await c.send({"type": "note", "text": "I'm still working on something. Try again when I'm done."})
                    return True
                waited = self.waiting.pop(job.id, None)
                if waited:
                    await self.skip(job)
                await self.run(job)
            elif kind == "job.skip":
                await self.skip(job)
            elif kind == "job.on":
                job.on, job.seen, job.missed = bool(msg.get("on")), self.now(), 0.0
                jobs.save(job, self.folder)
            else:
                self.waiting.pop(job.id, None)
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
