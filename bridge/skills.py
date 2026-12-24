"""The panel's Skills tab: what Echo can do again without planning it, because it worked
before or because the user showed it once ("watch me ..."). Kept by the brain
(src/freefall/learned.py); here they are run, given a time, and forgotten.
"""

from __future__ import annotations

import json
import sys
import time

from freefall_service import BRAIN_SRC

if str(BRAIN_SRC) not in sys.path:
    sys.path.append(str(BRAIN_SRC))

from freefall import jobs, learned  # noqa: E402

# What "Schedule" offers. Any other time is said or typed.
TIMES = ((jobs.ALL, "08:00"), (jobs.WORK, "08:00"), (jobs.WORK, "17:00"), (jobs.ALL, "20:00"), ((0,), "09:00"))
ASKS_S = 120.0


class Skills:
    def __init__(self, hub, folder=None):
        self.hub = hub
        self.store = learned.Learned(folder)
        self.asking: dict[bool, tuple[str, float]] = {}  # on the PC (True) or a phone: which skill gets a time

    def built_in(self) -> int:
        try:
            data = json.loads((BRAIN_SRC / "freefall" / "live" / "workflow_library.json").read_text(encoding="utf-8"))
            return len(data["workflows"])
        except (OSError, ValueError, KeyError, TypeError):
            return 0

    def get(self, which: str) -> dict | None:
        return next((w for w in self.store.read_personal() if learned.key(w) == which), None)

    def tab(self, local: bool = True) -> dict:
        rows, have = [], self.store.read_personal()
        watching = str(getattr(self.hub, "watching", "") or "")
        if watching:
            rows.append({"text": f"Watching you: {watching}", "sub": "Do it once, the way you always do.", "about": "", "tone": "wait",
                         "buttons": [{"label": "Done", "send": {"type": "task.start", "text": "Done watching"}},
                                     {"label": "Cancel", "send": {"type": "task.start", "text": "Cancel watching"}}]})
        for wf in sorted(have, key=lambda w: not w.get("taught")):
            which, gaps, n = learned.key(wf), bool(wf.get("params")), len(wf.get("steps") or [])
            runs = wf.get("verified_runs")
            how = "you showed me" if wf.get("taught") else f"worked {runs} times" if isinstance(runs, int) and runs > 1 else "worked once"
            buttons = [] if gaps else [{"label": "Run", "send": {"type": "task.start", "text": learned.shown(wf)}},
                                       {"label": "Schedule", "send": {"type": "skill.when", "id": which}}]
            buttons.append({"label": "Forget", "sure": "Forget it?", "send": {"type": "skill.forget", "id": which}})
            rows.append({"text": jobs.upper(learned.shown(wf)), "sub": f"{learned.app_name(wf.get('app'))} · {n} step{'s' if n != 1 else ''} · {how}",
                         "about": (f"Say: {learned.how_to_say(wf)}" if wf.get("taught") else "Say it with your own words in the gaps") if gaps else "",
                         "tone": "ok", "buttons": buttons})
        out = {"head": "Skills", "rows": rows,
               "note": "Echo does these again without planning, so they are quick and cost next to nothing. To teach one, say or type "
                       "“watch me” and what it is called, do it once, then say “done watching”."
                       + (f" Echo also comes with {n} built in." if (n := self.built_in()) else ""),
               "empty": "None yet. Teach one, or let Echo keep the ones that work."}
        which, until = self.asking.get(local, ("", 0.0))
        wf = self.get(which) if time.monotonic() < until else None
        if wf is not None:
            out["head"] = f"When should I do “{learned.shown(wf)}”?"
            out["note"] = f"For another time, say it like: every Friday at {jobs.clock('15:00')}, {learned.shown(wf)}."
            send = {"type": "skill.schedule", "id": which}
            out["chips"] = {"label": "", "options": [
                *({"label": jobs.upper(f"{jobs.days_text(d)} at {jobs.clock(at)}"), "send": {**send, "at": i}} for i, (d, at) in enumerate(TIMES)),
                {"label": "Only when I tap it", "send": {**send, "at": -1}}, {"label": "Cancel", "send": {"type": "skill.when", "id": ""}}]}
        return out

    async def handle(self, c, kind: str, msg: dict) -> bool:
        """What the tab's buttons send. False: not one of ours."""
        if kind not in ("skill.when", "skill.schedule", "skill.forget", "skill.rename", "skill.edit_step", "skill.delete_step"):
            return False
        which = str(msg.get("id", ""))
        wf = self.get(which)
        self.asking.pop(c.local, None)
        if wf is None and which:
            await c.send({"type": "note", "text": "That skill is gone."})
        elif kind == "skill.rename" and wf is not None:
            ok = self.store.rename(which, str(msg.get("name", "")))
            await c.send({"type": "note", "text": "Renamed." if ok else "Could not rename that skill."})
        elif kind == "skill.edit_step" and wf is not None:
            idx = msg.get("index")
            ok = type(idx) is int and self.store.update_step(which, idx, str(msg.get("step", "")))
            await c.send({"type": "note", "text": "Step updated." if ok else "Could not update that step."})
        elif kind == "skill.delete_step" and wf is not None:
            idx = msg.get("index")
            ok = type(idx) is int and self.store.delete_step(which, idx)
            await c.send({"type": "note", "text": "Step removed." if ok else "A skill needs at least one step."})
        elif kind == "skill.when" and wf is not None and not wf.get("params"):
            self.asking[c.local] = (which, time.monotonic() + ASKS_S)
        elif kind == "skill.schedule" and wf is not None and not wf.get("params"):
            at = msg.get("at")
            days, clock = TIMES[at] if type(at) is int and 0 <= at < len(TIMES) else ((), "")
            job, problem = jobs.add(learned.shown(wf), days, clock, self.hub.jobs.folder)
            now = time.time()
            first = jobs.next_run(job, now) if job else None
            await c.send({"type": "note", "text": problem or (
                f"Saved. {jobs.upper(jobs.days_text(days))} at {jobs.clock(clock)}: {job.text}. First time {jobs.day_name(first, now)}."
                if first else f"Saved “{job.text}”. It is under Saved jobs.")})
            await self.hub.panel_changed("jobs")
        elif kind == "skill.forget" and wf is not None:
            self.store.forget(which)
        await self.hub.panel_changed("skills")
        return True
