"""Echo's panel (Activity, and the tabs that follow it) as plain data.

The bar and the phone page draw the same rows, chips and buttons. Each button
carries the message it sends back, so what a button does is decided here only.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from freefall_service import BRAIN_SRC

if str(BRAIN_SRC) not in sys.path:
    sys.path.append(str(BRAIN_SRC))  # the brain's own modules; these two need the standard library only

from freefall import activity, jobs, spending  # noqa: E402

FOLDER = Path.home() / ".freefall" / "activity"
LIMITS = (0.25, 0.5, 1.0, 2.0, 5.0)
BY = {"phone": "from your phone", "voice": "spoken", "schedule": "saved job"}


def money(usd: float) -> str:
    if 0 < usd < 0.001:
        return "under $0.001"
    return f"${usd:.2f}" if usd >= 0.1 or round(usd, 2) == round(usd, 3) else f"${usd:.3f}"


def when(t: float, now: float | None = None) -> str:
    now = time.time() if now is None else now
    at, today, clock = time.localtime(t), time.localtime(now), jobs.clock(t)
    if at[:3] == today[:3]:
        return clock
    if at[:3] == time.localtime(now - 86400)[:3]:
        return f"Yesterday {clock}"
    return f"{at.tm_mday} {time.strftime('%b', at)} {clock}"


def took(secs: float) -> str:
    return f"{secs:.0f} s" if secs < 90 else f"{secs / 60:.0f} min" if secs < 5400 else f"{secs / 3600:.1f} h"


def activity_tab(log: activity.Activity, now: float | None = None) -> dict:
    d = log.folder
    usd, _, unknown = spending.spent(d=d)
    try:
        top = spending.limit(d)
        broken = ""
    except spending.LimitReached as exc:
        top, broken = None, str(exc)
    rows = []
    for r in log.rows(60):
        cost = money(r.get("usd", 0)) if r.get("usd") else "cost unknown" if r.get("unpriced") else "no cost"
        about = [when(r["t"], now), took(float(r.get("secs", 0))), cost] if r.get("secs") else [when(r["t"], now)]
        if r.get("by") in BY:
            about.append(BY[r["by"]])
        rows.append({"text": r["text"], "sub": r.get("result", ""), "about": " · ".join(about),
                     "tone": {True: "ok", False: "bad"}.get(r.get("ok"), "")})
        if r.get("ok") and r.get("by") != "schedule" and r["text"] != "Undo" and not jobs.parse(r["text"]):
            rows[-1]["buttons"] = [{"label": "Save", "send": {"type": "job.save", "t": r["t"]}}]
    head = f"Today: about {money(usd)}" + (f" of {money(top)}" if top else "")
    if unknown:
        head += f", and {unknown} call{'s' if unknown > 1 else ''} with no known price"
    if top and usd >= top:
        head = f"Paused: today cost about {money(usd)} and your limit is {money(top)}"
    marks = sorted({*LIMITS, *([top] if top else [])})
    chips = [{"label": "Off", "on": not top and not broken, "send": {"type": "limit.set", "usd": 0}}]
    chips += [{"label": f"${m:g}" if m >= 1 else f"${m:.2f}", "on": m == top, "send": {"type": "limit.set", "usd": m}} for m in marks]
    return {"head": head, "alert": bool(broken or top and usd >= top),
            "note": broken or "Estimates from list prices. Kept on your PC only, without passwords.",
            "chips": {"label": "Daily limit", "options": chips}, "rows": rows,
            "empty": "Nothing yet. What you ask Echo shows up here.",
            "buttons": [{"label": "Clear the list", "sure": "Clear it all?", "send": {"type": "activity.clear"}}] if rows else []}


TABS = {"activity": "Activity", "jobs": "Saved jobs", "skills": "Skills", "tools": "Tools"}


def message(hub, tab: str, local: bool = True) -> dict:
    tab = tab if tab in TABS else "activity"
    tabs = [{"id": k, "label": v} for k, v in TABS.items()]
    shown = (hub.jobs.tab() if tab == "jobs" else hub.skills.tab(local) if tab == "skills"
             else hub.tools.tab(local) if tab == "tools" else activity_tab(hub.activity))
    return {"type": "panel", "tab": tab, "tabs": tabs, **shown}


async def handle(hub, c, kind: str, msg: dict) -> bool:
    """panel.get and what the panel's buttons send. False: not one of ours."""
    if kind == "panel.get":
        await c.send(message(hub, str(msg.get("tab", "")), c.local))
    elif kind == "activity.clear":
        hub.activity.clear()
        await hub.panel_changed("activity")
    elif kind == "limit.set":
        usd = msg.get("usd")
        if type(usd) not in (int, float) or not 0 <= usd <= 1000:
            await c.send({"type": "error", "message": "The daily limit must be between $0 and $1000"})
            return True
        spending.set_limit(float(usd), hub.activity.folder)
        await hub.panel_changed("activity")
    else:
        return await hub.jobs.handle(c, kind, msg) or await hub.skills.handle(c, kind, msg) or await hub.tools.handle(c, kind, msg)
    return True
