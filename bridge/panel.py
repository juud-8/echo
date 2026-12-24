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

from freefall import activity, curator, jobs, memory, modes, remote_gpu, spending, team, tidy  # noqa: E402

FOLDER = Path.home() / ".freefall" / "activity"
LIMITS = (0.25, 0.5, 1.0, 2.0, 5.0)
BY = {"phone": "from your phone", "voice": "spoken", "schedule": "saved job", "project": "project"}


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
        if r.get("models"):
            about.append(", then ".join(map(str, r["models"][:3])))
        if r.get("by") in BY:
            about.append(BY[r["by"]])
        rows.append({"text": r["text"], "sub": r.get("result", ""), "about": " · ".join(about),
                     "tone": {True: "ok", False: "bad"}.get(r.get("ok"), "")})
        if r.get("ok") and r.get("by") not in ("schedule", "project") and r["text"] != "Undo" and not jobs.parse(r["text"]):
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


TABS = {
    "activity": "Activity",
    "jobs": "Saved jobs",
    "projects": "Projects",
    "skills": "Skills",
    "tools": "Tools",
    "modes": "Modes",
    "memory": "Memory",
    "agents": "Agents",
}


def modes_tab(hub) -> dict:
    store = getattr(hub, "mode_store", None) or modes.ModeStore()
    trust = getattr(hub, "trust", None) or modes.SessionTrust()
    state = store.load()
    active = modes.resolve_mode(state["active"])
    chips = [
        {"label": m.label, "on": m.id == active.id, "send": {"type": "mode.set", "mode": m.id}}
        for m in modes.MODES.values()
    ]
    rows: list[dict] = [
        {
            "text": f"Auto-tidy after runs: {'On' if state.get('auto_tidy') else 'Off'}",
            "sub": "Closes only transient helper windows Echo itself opened, clears notes, and prunes empty logs.",
            "about": "",
            "tone": "ok" if state.get("auto_tidy") else "",
            "buttons": [
                {"label": "Turn off" if state.get("auto_tidy") else "Turn on",
                 "send": {"type": "tidy.toggle", "on": not state.get("auto_tidy")}},
                {"label": "Tidy up now", "send": {"type": "tidy.now"}},
            ],
        },
    ]
    gpu_url = state.get("remote_gpu_url", "")
    if gpu_url:
        ok, msg = remote_gpu.validate_endpoint(gpu_url)
        rows.append({
            "text": "Remote GPU endpoint",
            "sub": gpu_url if ok else msg,
            "about": "Use Tailscale or HTTPS for Modal / RunPod / Vast.ai",
            "tone": "ok" if ok else "bad",
        })
    else:
        rows.append({
            "text": "Remote GPU / open-weight VLMs",
            "sub": "Not set (optional). Run Echo Vision 1, UI-TARS, or an abliterated VLM on a GPU cloud over Tailscale.",
            "about": "Set remote_gpu_url in ~/.freefall/mode/mode.json",
            "tone": "",
        })
    for grant in trust.summary():
        rows.append({
            "text": f"Trusted this session ({grant['kind']})",
            "sub": grant["value"],
            "about": "Clears when Echo restarts",
            "tone": "ok",
        })
    buttons = [{"label": "Clear session trust", "send": {"type": "trust.clear"}}] if trust.summary() else []
    return {
        "head": f"Mode: {active.label}",
        "note": f"{active.summary} Untrusted web, email, and tool text can never bypass safety checks in any mode.",
        "chips": {"label": "Preset", "options": chips},
        "rows": rows,
        "empty": "",
        "buttons": buttons,
    }


def memory_tab(hub) -> dict:
    store = getattr(hub, "mode_store", None) or modes.ModeStore()
    state = store.load()
    mem = getattr(hub, "memory", None) or memory.MemoryStore(memory.default_folder(state.get("obsidian_vault", "")))
    cur = getattr(hub, "curator", None) or curator.Curator()
    rows: list[dict] = []
    for d in cur.list_drafts(status="pending"):
        rows.append({
            "text": d.title,
            "sub": d.summary,
            "about": f"Draft · {d.suggestion}",
            "tone": "wait",
            "buttons": [
                {"label": "Approve", "send": {"type": "curator.approve", "id": d.id}},
                {"label": "Dismiss", "send": {"type": "curator.dismiss", "id": d.id}},
            ],
        })
    for n in mem.quarantined(10):
        rows.append({
            "text": f"Quarantined: {n.title}",
            "sub": n.text[:160],
            "about": "From outside text — approve only if you trust it",
            "tone": "bad",
            "buttons": [
                {"label": "Approve", "send": {"type": "memory.approve", "id": n.id}},
                {"label": "Delete", "send": {"type": "memory.forget", "id": n.id}},
            ],
        })
    for n in mem.recent(20):
        rows.append({
            "text": n.title,
            "sub": n.text[:180],
            "about": f"{n.kind} · {n.source}",
            "tone": "ok",
            "buttons": [{"label": "Forget", "send": {"type": "memory.forget", "id": n.id}}],
        })
    vault_label = "Obsidian vault linked" if state.get("obsidian_vault") else f"Local Markdown ({mem.folder})"
    return {
        "head": "Memory & Curator",
        "note": f"{vault_label}. Say “remember that …” to save a note. Say “run curator” to turn repeated or failed runs into reviewable drafts.",
        "rows": rows,
        "empty": "No memories or drafts yet. Say “remember that …” or tap Run Curator.",
        "buttons": [{"label": "Run Curator", "send": {"type": "curator.run"}}],
    }


def agents_tab(hub) -> dict:
    coord = getattr(hub, "team", None) or team.TeamCoordinator()
    rows = [
        {"text": r["label"], "sub": r["summary"], "about": r["state"], "tone": r["tone"]}
        for r in coord.snapshot()
    ]
    return {
        "head": "Specialist Agents",
        "note": "Only one agent (Screen Operator) may control your mouse and keyboard at a time; workers and curator stay headless.",
        "rows": rows,
        "empty": "",
        "buttons": [],
    }


def message(hub, tab: str, local: bool = True) -> dict:
    tab = tab if tab in TABS else "activity"
    tabs = [{"id": k, "label": v} for k, v in TABS.items()]
    if tab == "jobs":
        shown = hub.jobs.tab()
    elif tab == "projects":
        shown = hub.projects.tab(local)
    elif tab == "skills":
        shown = hub.skills.tab(local)
    elif tab == "tools":
        shown = hub.tools.tab(local)
    elif tab == "modes":
        shown = modes_tab(hub)
    elif tab == "memory":
        shown = memory_tab(hub)
    elif tab == "agents":
        shown = agents_tab(hub)
    else:
        shown = activity_tab(hub.activity)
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
    elif kind == "mode.set":
        store = getattr(hub, "mode_store", None) or modes.ModeStore()
        mode = store.set_mode(str(msg.get("mode", "")))
        if mode.daily_limit_usd is not None:
            spending.set_limit(mode.daily_limit_usd, hub.activity.folder)
            await hub.panel_changed("activity")
        await c.send({"type": "note", "text": f"Switched to {mode.label} mode."})
        await hub.panel_changed("modes")
    elif kind == "tidy.toggle":
        store = getattr(hub, "mode_store", None) or modes.ModeStore()
        store.update(auto_tidy=bool(msg.get("on")))
        await hub.panel_changed("modes")
    elif kind == "tidy.now":
        import tidy as bridge_tidy

        res = await bridge_tidy.tidy_now(hub)
        await c.send({"type": "note", "text": (
            f"Tidied up: closed {res['closed_windows']} window(s), "
            f"cleared {res['cleared_notes']} note(s), pruned {res['pruned_logs']} empty log(s)."
        )})
        await hub.panel_changed("modes")
    elif kind == "trust.clear":
        trust = getattr(hub, "trust", None)
        if trust is not None:
            trust.clear()
        await hub.panel_changed("modes")
    elif kind == "curator.run":
        store = getattr(hub, "mode_store", None) or modes.ModeStore()
        cur = getattr(hub, "curator", None) or curator.Curator()
        skills_store = getattr(getattr(hub, "skills", None), "store", None)
        names = {str(w.get("name") or w.get("task") or "") for w in skills_store.read_personal()} if skills_store else set()
        drafts = cur.run_pass(hub.activity.rows(200), existing_skill_names=names)
        if coord := getattr(hub, "team", None):
            coord.last_curator_run = time.time()
        await c.send({"type": "note", "text": f"Curator finished: {len(drafts)} new draft(s) ready for review."})
        await hub.panel_changed("memory")
        await hub.panel_changed("agents")
    elif kind == "curator.approve":
        store = getattr(hub, "mode_store", None) or modes.ModeStore()
        cur = getattr(hub, "curator", None) or curator.Curator()
        mem = getattr(hub, "memory", None) or memory.MemoryStore(memory.default_folder(store.load().get("obsidian_vault", "")))
        cur.approve(str(msg.get("id", "")), mem)
        await hub.panel_changed("memory")
    elif kind == "curator.dismiss":
        cur = getattr(hub, "curator", None) or curator.Curator()
        cur.dismiss(str(msg.get("id", "")))
        await hub.panel_changed("memory")
    elif kind == "memory.approve":
        store = getattr(hub, "mode_store", None) or modes.ModeStore()
        mem = getattr(hub, "memory", None) or memory.MemoryStore(memory.default_folder(store.load().get("obsidian_vault", "")))
        mem.approve(str(msg.get("id", "")))
        await hub.panel_changed("memory")
    elif kind == "memory.forget":
        store = getattr(hub, "mode_store", None) or modes.ModeStore()
        mem = getattr(hub, "memory", None) or memory.MemoryStore(memory.default_folder(store.load().get("obsidian_vault", "")))
        mem.forget(str(msg.get("id", "")))
        await hub.panel_changed("memory")
    else:
        return await hub.jobs.handle(c, kind, msg) or await hub.projects.handle(c, kind, msg) or await hub.skills.handle(c, kind, msg) or await hub.tools.handle(c, kind, msg)
    return True
