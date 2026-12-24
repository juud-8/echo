"""Runs the projects (freefall/projects.py keeps them, freefall/project_work.py does them).

One at a time, in a program of its own next to whatever the user or Echo is
doing. A project that was running when Echo or the PC stopped goes on where it
was. A stage that needs the screen waits for a tap, with its whole text shown,
and is then an ordinary request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from freefall_service import BRAIN_SRC, FOLDERS

if str(BRAIN_SRC) not in sys.path:
    sys.path.append(str(BRAIN_SRC))

import quiet_jobs  # noqa: E402
from freefall import projects  # noqa: E402
from freefall.activity import clean  # noqa: E402

FOLDER = Path(FOLDERS["ECHO_PROJECTS_DIR"])
RESTARTS = 3  # times it goes on by itself after it was cut off
log = logging.getLogger("bridge")


class _Caller:
    """What start_task sees as the one who asks, for a stage on the screen."""

    local, by = True, "project"

    def __init__(self) -> None:
        self.heard: list[dict] = []

    async def send(self, msg: dict) -> None:
        self.heard.append(msg)


class Projects:
    def __init__(self, hub, folder: Path = FOLDER, worker: Callable[..., Awaitable[tuple[str, str]]] = quiet_jobs.project):
        self.hub, self.folder, self.worker = hub, folder, worker
        self.task: asyncio.Task | None = None
        self.running = ""  # the project the task is about
        self.doing = ""
        self.on_screen = ""  # the project whose stage is the request that runs now
        self.told_key = False
        self.told_to_stop = False

    def get(self, pid: str) -> projects.Project | None:
        return projects.load(pid, self.folder)

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("projects")
            await asyncio.sleep(2)

    async def tick(self) -> None:
        changed = False
        for path in sorted((self.folder / "inbox").glob("*.json")):
            changed |= await self._hear(path)
        if self.task is None and (p := self._next()) is not None:
            if self.hub.key_missing():
                if not self.told_key:
                    self.told_key = True
                    await self._note(f"“{projects.title(p)}” waits for an API key. Right-click the cloud and choose API keys.")
            else:
                self.told_key = False
                self._start(p)
                changed = True
        if changed:
            await self.hub.panel_changed("projects")

    def _next(self) -> projects.Project | None:
        """One that was cut off, else the one that waits longest."""
        have = projects.every(self.folder)[::-1]
        for p in have:
            if p.state != "working":
                continue
            p.restarts += 1
            if p.restarts <= RESTARTS:
                return p
            p.state, p.said, p.restarts = "stopped", f"It was cut off {p.restarts} times in a row, so I left it.", 0
            projects.save(p, self.folder)
        return next((p for p in have if p.state == "waiting" and p.id != self.on_screen), None)

    async def _hear(self, path: Path) -> bool:
        """One thing the user said about a project. False: it has to wait."""
        try:
            what = json.loads(path.read_text(encoding="utf-8"))
            do = what["do"]
            p = projects.Project(str(what["text"])) if do == "start" else self.get(str(what["id"]))
        except FileNotFoundError:
            return False
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("project message %s can't be read", path.name)
            path.unlink(missing_ok=True)
            return False
        if p is not None and do in ("change", "back") and p.id in (self.running, self.on_screen):
            return False  # when what runs now is over
        path.unlink(missing_ok=True)
        if p is None:
            return False
        if do == "start":
            projects.save(p, self.folder)
        elif do == "stop":
            await self.stop_one(p)
        elif do == "go":
            self.go(p)
        elif do == "change":
            # What was asked before and never got done is part of it.
            p.change = "\n".join(x for x in (p.change, str(what.get("text", ""))) if x)
            p.stages, p.state, p.restarts = [], "waiting", 0
            projects.save(p, self.folder)
        elif do == "back":
            await self._note(await asyncio.to_thread(projects.go_back, p, self.folder, int(what.get("n", 0))))
        return True

    def go(self, p: projects.Project) -> None:
        if p.id not in (self.running, self.on_screen) and p.state in ("stopped", "failed"):
            p.state, p.said, p.restarts = "waiting", "", 0
            p.budget = max(p.budget, p.usd + projects.BUDGET)  # going on is a yes to that
            projects.save(p, self.folder)

    # --- in the background --------------------------------------------------------
    def _start(self, p: projects.Project) -> None:
        p.state = "working"
        projects.save(p, self.folder)
        self.running, self.doing, self.told_to_stop = p.id, "", False
        log.info("project %s starts at stage %s of %s", p.id, p.at + 1, len(p.stages))
        self.task = asyncio.create_task(self._work(p), name=f"project-{p.id}")

    async def _work(self, p: projects.Project) -> None:
        began, run_id = time.time(), uuid.uuid4().hex[:10]
        what = p.change or p.text  # what this run is about, for the activity list

        async def doing(text: str) -> None:
            self.doing = text
            await self.hub.panel_changed("projects")

        async def ask(question: str, seconds: float) -> bool | None:
            name = projects.title(self.get(p.id) or p)
            return await self.hub.jobs.ask(f"project-{p.id}", question, seconds, f"your project “{name}”", "Projects", "projects")

        try:
            state, said = await self.worker(p.id, run_id, ask, doing)
        except asyncio.CancelledError:
            if not self.told_to_stop:
                raise  # Echo closes: it goes on after the next start
            state, said = "stopped", "You stopped it."
        except Exception:  # noqa: BLE001
            log.exception("project %s", p.id)
            state, said = "failed", "It could not run in the background."
        log.info("project %s: %s", p.id, state)
        self.task, self.running, self.doing = None, "", ""
        now = self.get(p.id)  # the program wrote it all the time
        if now is not None:
            now.state = state if state in projects.STATES else "failed"
            now.said, now.restarts = clean(said), 0
            projects.save(now, self.folder)
            name = projects.title(now)
            if state == "screen":
                await self._note(f"“{name}”: the next stage needs the screen: {projects._short(said, 200)} Tap Do it now under Projects when you're not using the PC.")
            else:
                self.hub.activity.add(what, "project", state == "done", said, job=run_id, began=began)
                await self._note(f"“{name}” is ready: {said} It is in Documents, Echo Projects." if state == "done"
                                 else f"“{name}” stopped: {said}" if state == "stopped" else f"“{name}” is stuck: {said}")
        await self.hub.panel_changed("activity")
        await self.hub.panel_changed("projects")

    def stop(self) -> bool:
        """Esc twice, or Stop with nothing else running. "Go on" takes it up again."""
        if self.task is not None:
            self.told_to_stop = True
            self.task.cancel()
        return self.task is not None

    async def stop_one(self, p: projects.Project) -> None:
        if p.id == self.running:
            self.stop()
        elif p.id == self.on_screen:
            self.hub.stop_task("Stop in Projects")
        elif p.state in ("waiting", "screen"):
            p.state, p.said = "stopped", "You stopped it."
            projects.save(p, self.folder)

    async def _note(self, text: str) -> None:
        await self.hub.broadcast({"type": "note", "text": text})

    # --- a stage on the screen ------------------------------------------------------
    async def show(self, p: projects.Project, c) -> None:
        if p.state != "screen" or p.at >= len(p.stages):
            await c.send({"type": "note", "text": "That stage is over."})
            return
        if self.hub.busy or self.hub.live_working or getattr(self.hub, "paused", False) or self.on_screen:
            await c.send({"type": "note", "text": "I'm still working on something. Try again when I'm done."})
            return
        self.on_screen, caller = p.id, _Caller()
        try:
            await self.hub.start_task(caller, {"id": f"project-{p.id}", "text": p.stages[p.at].do})
        except Exception:  # noqa: BLE001
            log.exception("project %s on the screen", p.id)
            caller.heard.append({"type": "error", "message": "it could not start"})
        problem = next((str(m.get("summary") or m.get("message") or m.get("text") or "it could not start") for m in caller.heard
                        if m.get("type") in ("error", "note") or m.get("type") == "task.done" and not m.get("ok") and m.get("summary")), None)
        if problem:
            self.on_screen = ""  # nothing ran: the stage still waits
            await c.send({"type": "note", "text": f"That stage didn't start: {problem}"})
        elif any(m.get("type") == "task.done" and m.get("ok") for m in caller.heard):
            self.finished(True, "")  # done at once, without the brain
        await self.hub.panel_changed("projects")

    def finished(self, ok: bool, result: str) -> None:
        """The request that runs is over (Hub.log_end)."""
        pid, self.on_screen = self.on_screen, ""
        p = self.get(pid) if pid else None
        if p is None or p.state != "screen" or p.at >= len(p.stages):
            return
        if ok:
            stage = p.stages[p.at]
            stage.done, stage.result = True, clean(result)
            p.state, p.said = "waiting", ""  # the next tick goes on
        else:
            p.said = clean(result)
        projects.save(p, self.folder)

    # --- the panel --------------------------------------------------------------
    def tab(self, local: bool = True) -> dict:
        rows = []
        for p in projects.every(self.folder):
            asks = self.hub.jobs.asks.get(f"project-{p.id}")

            def button(label: str, kind: str, _id: str = p.id, **more) -> dict:
                return {"label": label, **({"sure": more.pop("sure")} if "sure" in more else {}), "send": {"type": kind, "id": _id, **more}}

            n, total = p.at, len(p.stages)
            step = f"Stage {n + 1} of {total}: {projects._short(p.stages[n].do)}" if n < total else ""
            tone, buttons = "wait", []
            # `say`: what matters now, in full. The bar cuts "about" to one line.
            if asks:
                say = asks[3]
                buttons = [button("Allow", "project.answer", confirm_id=asks[0]["confirm_id"], approved=True),
                           button("Don't allow", "project.answer", confirm_id=asks[0]["confirm_id"], approved=False)]
            elif p.id == self.on_screen:
                say, buttons = f"On the screen now. {step}", [button("Stop", "project.stop")]
            elif p.id == self.running:
                say, buttons = self.doing or step or "Planning the work", [button("Stop", "project.stop")]
            elif p.state in ("waiting", "working"):
                say, buttons = "Waits for its turn", [button("Stop", "project.stop")]
            elif p.state == "screen":
                # All of it: this text is what Echo does on the screen after the tap.
                say = f"{f'Last try: {p.said} ' if p.said and p.said != clean(p.stages[n].do) else ''}Needs the screen: {p.stages[n].do}" if n < total else ""
                buttons = [button("Do it now", "project.screen")]
            else:
                tone = "ok" if p.state == "done" else "bad"
                say = " ".join(x for x in (p.said, f"I assumed: {'; '.join(p.assumptions)}." if p.assumptions else "") if x) if p.state == "done" else " ".join(x for x in (p.said, step) if x)
                if p.state != "done":
                    buttons = [button("Go on", "project.go")]
                if len(p.versions) > 1:
                    last = p.versions[-2]["n"]
                    buttons.append(button("Go back", "project.back", n=last, sure=f"Back to version {last}?"))
            if local and p.name and not asks:
                buttons.append(button("Open folder", "project.open"))
            if p.id not in (self.running, self.on_screen):
                buttons.append(button("Remove", "project.remove", sure="Remove it here? The files stay."))
            facts = [f"{total} stage{'s' if total != 1 else ''}"] if total else []
            facts += [f"about ${p.usd:.2f}"] if p.usd >= 0.005 else []
            facts += [f"version {p.versions[-1]['n']}"] if p.versions else []
            facts += [projects._short(p.text, 160)] if p.name else []
            row = {"text": p.name or projects._short(p.text, 200), "sub": say, "about": " · ".join(facts), "tone": tone, "buttons": buttons}
            rows.insert(0 if asks else len(rows), row)
        return {"head": "Projects", "rows": rows,
                "note": "For work with many steps. Say or type: start a project: a guide to home batteries, 1,500 words, with a price table as a CSV. "
                        "Echo plans it, does it in the background, checks it and keeps every version. The results are in Documents, Echo Projects.",
                "empty": "None yet."}

    async def handle(self, c, kind: str, msg: dict) -> bool:
        """What the panel's buttons send."""
        if not kind.startswith("project."):
            return False
        if kind == "project.answer":
            if not self.hub.jobs.answer(str(msg.get("confirm_id", "")), msg.get("approved") is True, "pc" if c.local else "phone"):
                await c.send({"type": "note", "text": "That question is closed."})
            return True
        p = self.get(str(msg.get("id", "")))
        busy = p is not None and p.id in (self.running, self.on_screen)
        if p is None:
            await c.send({"type": "note", "text": "That project is gone."})
        elif kind == "project.go":
            self.go(p)
        elif kind == "project.stop":
            await self.stop_one(p)
        elif kind == "project.screen":
            await self.show(p, c)
        elif kind == "project.back" and not busy and type(msg.get("n")) is int:
            await c.send({"type": "note", "text": await asyncio.to_thread(projects.go_back, p, self.folder, msg["n"])})
        elif kind == "project.open" and c.local:
            where = await asyncio.to_thread(projects.place, p)
            if where.is_dir():
                os.startfile(where)  # noqa: S606 - a folder, shown in Explorer
            else:
                await c.send({"type": "note", "text": "Its folder is not there any more."})
        elif kind == "project.remove" and not busy:
            shutil.rmtree(self.folder / p.id, ignore_errors=True)  # what Echo kept about it; `p.id` is checked by load()
        await self.hub.panel_changed("projects")
        return True
