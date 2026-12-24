"""Echo: "Watch me make an invoice" ... "Done watching": the user does a task once, Echo
keeps it as named steps and does it again when asked, without a planner.

The driver says which control was clicked and which shortcut was pressed, and only that
something was typed (`user.did`): typed text becomes a gap the user fills in when they ask
for the task. Nothing is kept until they say they are done, and nothing at all when a step
could not be done again from its name, or has a password near it.

Replay is workflows.py's: the same named steps, the same gate, the same questions.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import re

from ..commands import Command, parse_line
from ..learned import app_name, how_to_say
from .skills import program
from .workflows import _READ_QUESTION_RE, contains_sensitive

LASTS_S = 600.0
MOST_STEPS = 16  # what a workflow may have
MOST_GAPS = 4
NOTE_ID = "lesson"

WATCH = re.compile(r"^(?:(?:hey|ok|okay)?\s*echo\s*,?\s*)?(?:please\s+)?(?:watch\s+me|m[ií]rame)\b\s*[:,]?\s*(?:while\s+i\s+|as\s+i\s+)?(?P<task>.*)$", re.I | re.S)
DONE = re.compile(r"^(?:ok(?:ay)?\s*,?\s*)?(?:i'?\s?a?m\s+)?(?:done|finished)(?:\s+(?:watching|showing(?:\s+you)?|teaching(?:\s+you)?|now))?\s*[.!]*$|^that'?s\s+it\s*[.!]*$|^(?:ya\s+est[aá]|listo)\s*[.!]*$", re.I)
CANCEL = re.compile(r"^(?:stop|cancel|quit)\s+(?:watching|the\s+lesson|teaching|showing)(?:\s+me)?\s*[.!]*$|^(?:forget|cancel|scrap)\s+(?:it|that|this)\s*[.!]*$|^don'?t\s+(?:save|keep)\s+(?:it|that|this)\s*[.!]*$", re.I)

_OPENS = {"taskbar", "startmenuexperiencehost", "searchhost", "searchapp"}  # ways to another app: `open` does it
_PANELS = {"shellexperiencehost", "shellhost", "textinputhost"}
_PEOPLE = {"outlook", "olk", "hxoutlook", "thunderbird", "whatsapp", "whatsapp.root", "slack", "teams", "ms-teams", "discord", "telegram", "signal", "messenger"}
_PAGES = {"text editor", "rich text editor", "editor", "document"}  # names of the page itself, not of a field
_ANYWHERE = {"ctrl+n", "ctrl+t", "ctrl+o", "ctrl+l", "alt+d"}  # they go to a new place, from any place
_SWITCH = {"win", "alt+tab", "alt+shift+tab", "win+tab", "win+d"}
_EDITS = {"backspace", "delete", "left", "right", "up", "down", "home", "end", "shift+left", "shift+right", "shift+home", "shift+end", "ctrl+a", "ctrl+left", "ctrl+right", "ctrl+backspace"}
_LABELS = {"button", "menuitem", "checkbox", "radio", "combobox", "slider", "field"}  # the app's own words
_PLAIN = re.compile(r"[^\W\d_]+(?:[ '&/,-]+[^\W\d_]+){0,4}")


@dataclasses.dataclass
class Lesson:
    task: str
    did: list[dict] = dataclasses.field(default_factory=list)
    timer: asyncio.Task | None = None

    def add(self, did: dict) -> None:
        if len(self.did) < 2000:
            self.did.append(did)


@dataclasses.dataclass
class Taught:
    app: str = ""
    steps: list[str] = dataclasses.field(default_factory=list)
    labels: list[str] = dataclasses.field(default_factory=list)
    places: list[dict[str, str]] = dataclasses.field(default_factory=list)  # ReplayMatch.places
    why: str = ""  # it cannot be kept, and this is why
    partial_steps: list[str] = dataclasses.field(default_factory=list)  # steps captured before a problem


def _plain(title: str, task: str, app: str) -> bool:
    """A name that will be there next time, and says nothing about anybody: "Reports", not "invoice-0412.pdf"."""
    if title.casefold() in task.casefold():
        return True
    return app not in _PEOPLE and len(title) <= 40 and _PLAIN.fullmatch(title) is not None


def learn(task: str, did: list[dict], front: str = "") -> Taught:
    """The steps in what the user did. `front`: the program in front at the end."""
    out = Taught()
    gaps: dict[str, str] = {}  # a name that is a gap -> its place in the steps
    field = None  # what is being typed in
    away = False  # the user is on the taskbar or in Start
    first = None  # the document in the window when the user came to it
    did = [{**d, "role": "document"} if str(d.get("title") or "").strip().casefold() in _PAGES else d for d in did]

    def gap(label: str) -> str:
        n, name = 2, label
        while name in out.labels:
            name, n = f"{label} {n}", n + 1
        out.labels.append(name)
        return f"{{p{len(out.labels)}}}"

    def go(app: str) -> None:
        out.steps.append(f'open "{app_name(app)}"')
        out.places.append({"app": app, "in": ""})

    def here_only(d: dict) -> None:
        """This step works on whatever is in the window: another document there would get it.
        Not when the user went to the document in the lesson itself."""
        if first and d.get("place") == first:
            out.places[-1]["in"] = first
        out.app = out.app or app

    app = ""
    for i, d in enumerate(did):
        kind, title = d.get("did"), str(d.get("title") or "").strip()
        here = str(d.get("program") or "")
        if d.get("secure"):
            return Taught(why="there was a password in it, and I never keep those")
        if kind == "keys" and d.get("keys") in _SWITCH:
            away, field = True, None
            continue
        if here in _OPENS:
            away, field = True, None
            continue
        if here in _PANELS:
            return Taught(why="you used a Windows panel, like quick settings, that I can't find again by name. The Settings app works")
        if here == "desktop":
            if kind == "click" and not d.get("double") and not d.get("right"):
                continue
            return Taught(why="you opened something from the desktop, and I can't find that again by name. Open the app from Start or the taskbar")
        if here and program(here) != app or away:
            if not here:
                return Taught(why="I couldn't tell which app you were in")
            app, away, field, first = program(here), False, None, None
            go(app)
        if not app:
            return Taught(why="I couldn't tell which app you were in")
        where = f"in {app_name(app)}"
        first = first or d.get("place")
        named = any(s.startswith(("click ", "double ")) for s in out.steps[-1:])
        if kind == "keys":
            keys = str(d.get("keys") or "?")
            if field is not None and (keys in _EDITS or keys == "enter" and field[0] == "document" and _types_on(did, i, field)):
                continue  # part of the text
            if keys == "?" or not isinstance(parse_line(f"press {keys}"), Command):
                return Taught(why=f"you pressed a shortcut {where} that I don't know")
            if out.steps[-1].startswith("open "):
                if keys not in _ANYWHERE:
                    here_only(d)
                else:
                    first = "-"  # what comes next is in a new place, whatever it is called
            out.steps.append(f"press {keys}")
            field = None
        elif kind == "typed":
            if field != (d.get("role"), title):
                field = (d.get("role"), title)
                label = title.casefold() if title and d.get("role") != "document" and len(title) <= 30 and _PLAIN.fullmatch(title) else "text"
                if d.get("role") == "document" or not named:
                    here_only(d)
                out.steps.append(f'type "{gap(label)}"')
        else:
            role = str(d.get("role") or "")
            if field == (role, title):
                continue  # a click inside the text being typed
            field = None
            if role == "window":
                continue  # an empty place in the window
            if role == "document" and out.steps[-1].startswith("open ") and _types_on(did, i, (role, title)):
                continue  # into the text, where the cursor is anyway
            if not title or len(title) > 120 or any(c in title for c in '"{}') or role in ("text", "image", "group", "document", "") and not _plain(title, task, app):
                return Taught(
                    why=f"something you clicked {where} has no name in Windows, so I can't find it again",
                    partial_steps=list(out.steps),
                )
            if contains_sensitive(title):
                return Taught(why=f"something you clicked {where} looked private, so I kept nothing")
            name = title
            if role not in _LABELS and not _plain(title, task, app):
                name = gaps.get(title) or gaps.setdefault(title, gap("file or folder" if app == "explorer" else f"{'tab' if role == 'tab' else 'item'} {where}"))
            step = f'@"{name}"' + (" right" if d.get("right") else "")
            if d.get("double") and out.steps[-1] == f'click @"{name}"':
                out.steps[-1] = f"double {step}"
            else:
                out.steps.append(f"click {step}")
    end = program(front) if front and front not in _OPENS | _PANELS | {"desktop"} else ""
    if away and end and end != app:
        go(end)
    if not out.steps:
        return Taught(why="I didn't see you do anything")
    if len(out.steps) > MOST_STEPS:
        return Taught(why=f"that was {len(out.steps)} steps, and I can repeat {MOST_STEPS}. Show me it in two parts")
    if len(out.labels) > MOST_GAPS:
        return Taught(why=f"it has {len(out.labels)} things that change each time, and I can take {MOST_GAPS}. Show me it in two parts")
    return out


def _types_on(did: list[dict], i: int, field: tuple) -> bool:
    """Is what comes after step `i` more typing in this field?"""
    for d in did[i + 1:]:
        if d.get("did") == "typed":
            return (d.get("role"), str(d.get("title") or "").strip()) == field
        if d.get("did") != "keys" or d.get("keys") not in _EDITS | {"enter"}:
            return False
    return False


async def drop(s) -> None:
    """Watch no longer. Nothing is kept."""
    lesson, s.lesson = getattr(s, "lesson", None), None
    if lesson is None:
        return
    if lesson.timer is not None and lesson.timer is not asyncio.current_task():
        lesson.timer.cancel()
    with contextlib.suppress(Exception):
        await s.emit("ink.draw", shape="note_hide", params={"id": NOTE_ID})
    with contextlib.suppress(Exception):
        await s.watch_user(None)


async def take(agent, goal: str, say) -> str | None:
    """The answer to "watch me ...", and to everything said while Echo watches. None: another request.
    `say(text)`: for what Echo has to tell later."""
    from ..audio.utterance import is_stop

    s = agent.s
    lesson, asked = getattr(s, "lesson", None), WATCH.match(goal.strip())
    if lesson is not None:
        if DONE.match(goal.strip()):
            return await _finish(agent, lesson)
        if CANCEL.match(goal.strip()) or is_stop(goal):
            await drop(s)
            return "Okay, I stopped watching. Nothing is saved."
        return f"I'm watching you {lesson.task}. Say “done watching” when you've finished, or “stop watching” to drop it."
    if asked is None:
        return "I wasn't watching. Say “watch me”, and what the task is called." if re.fullmatch(r"(?i)(?:i'?m\s+)?done\s+watching[.!]*", goal.strip()) else None
    task = " ".join(asked["task"].split()).strip(" .!,:;“”\"'")
    if not task:
        return "What is the task called? Say it like: watch me make an invoice."
    if getattr(agent, "workflows", None) is None or not {"user.watch", "draw"} <= set(getattr(s, "capabilities", ()) or ()) or s.user_watch is not None:
        return "I can't watch you here. This needs the whole screen shared and the newest Windows part of Echo."
    if len(task) > 80 or any(c in task for c in '{}"\n') or "," in task:
        return "Give it a short name without commas, like: watch me make an invoice."
    if contains_sensitive(task) or _READ_QUESTION_RE.search(task):
        return "I can't use that as a name. Give it a short one, like: watch me make an invoice."
    lesson = s.lesson = Lesson(task)
    await s.watch_user(lesson.add, task)
    frame = s.ring.newest()
    w, h = (frame.width, frame.height) if frame is not None else (1280, 720)
    with contextlib.suppress(Exception):
        await s.emit("ink.draw", shape="note", ttl_ms=int(LASTS_S * 1000), params={
            "id": NOTE_ID, "keep": True, "font_size": 16, "color": "echo", "x": int(w * 0.86), "y": int(h * 0.08),
            "text": f"Watching: {task}. Say or type “done watching” when you've finished."})

    async def over() -> None:
        await asyncio.sleep(LASTS_S)
        if s.lesson is lesson:
            await drop(s)
            await say("I stopped watching: that was ten minutes. Nothing is saved.")

    lesson.timer = asyncio.create_task(over())
    return "I'm watching. Do it once the way you always do, then say “done watching”. I never see what you type, only where."


async def _finish(agent, lesson: Lesson) -> str:
    s = agent.s
    await drop(s)
    front = str((getattr(s, "state", None) or {}).get("front_program") or "")
    got = learn(lesson.task, lesson.did, re.sub(r"(?i)\.exe$", "", front).lower())
    if got.why:
        return f"I couldn't keep that: {got.why}."
    wf = await asyncio.to_thread(agent.workflows.save_taught, lesson.task, got.app, got.steps, got.labels, got.places)
    if wf is None:
        return "I couldn't keep that: one of the steps can't be done again from its name."
    n = len(got.steps)
    said = f"Got it: {n} step{'s' if n > 1 else ''}. "
    if got.labels:
        return said + f"To have it done, say “{how_to_say(wf)}”, with your own words after the colon."
    return said + f"Say “{lesson.task}” and I'll do it."


def missing(store, goal: str) -> str | None:
    """The user asked for a task they showed, but left out what changes each time."""
    hit = store.taught(goal) if store is not None else None
    if hit is None or hit[1] is not None:
        return None
    return f"I need a bit more for that. Say it like: “{how_to_say(hit[0])}”."
