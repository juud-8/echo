"""Saved jobs: a request kept to run again, on a schedule or with a tap.

"Every weekday at 8, open my mail and calendar." The brain keeps one that is
spoken, the bridge one that is typed, and the bridge runs them. Each job is a
file of its own, so the two never write the same one.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .activity import HIDDEN, clean  # noqa: F401

MOST = 50
NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
ALL, WORK, END = tuple(range(7)), tuple(range(5)), (5, 6)


@dataclass
class Job:
    text: str
    days: tuple[int, ...] = ()  # Monday is 0; none: it runs only when asked
    at: str = ""  # "08:00"
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    on: bool = True
    seen: float = field(default_factory=time.time)  # runs due up to here are dealt with
    last: float = 0.0
    ok: bool | None = None
    result: str = ""
    missed: float = 0.0  # the last run that did not happen, and why
    why: str = ""
    screen: str = ""  # the planner said this needs the screen, with these connected tools on (`mark`)


# --- the files ----------------------------------------------------------------
def folder() -> Path | None:
    """Nothing is kept unless Echo says where."""
    d = os.environ.get("ECHO_JOBS_DIR", "").strip()
    return Path(d) if d else None


def save(job: Job, d: Path) -> None:
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{job.id}.tmp"
    tmp.write_text(json.dumps(asdict(job), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / f"{job.id}.json")


def every(d: Path) -> list[Job]:
    """All of them, by time of day. A file that cannot be read is left alone and out."""
    out = []
    for p in d.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            job = Job(**{k: v for k, v in data.items() if k in Job.__dataclass_fields__})
            job.days = tuple(sorted({int(x) for x in job.days if 0 <= int(x) <= 6}))
            if job.id == p.stem and isinstance(job.text, str) and job.text.strip() and (not job.at or _clock(job.at)):
                out.append(job)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return sorted(out, key=lambda j: (j.at or "99", j.text.casefold()))


def remove(job_id: str, d: Path) -> bool:
    if not re.fullmatch(r"[0-9a-f]{4,32}", job_id):
        return False
    path = d / f"{job_id}.json"
    was = path.exists()
    path.unlink(missing_ok=True)
    return was


# --- without the screen -----------------------------------------------------------
# Words for an app, a page or something to look at: such a job always waits for the PC to be free.
_SCREEN = re.compile(
    r"\b(?:open|opens|launch|start|restart|click|press|type|scroll|play|pause|mute|unmute|volume|close|quit|minimi[sz]e|maximi[sz]e"
    r"|switch|turn|show|display|screen|screenshot of|browser|chrome|edge|firefox|websites?|web ?pages?|tabs?|windows?|install|update|log ?in|sign ?in"
    r"|look up|search the web|google|recycle bin)\b|https?:|\bwww\.", re.I)
_FILES = re.compile(r"\b(?:files?|folders?|desktop|documents|downloads|pictures|photos|screenshots|music|videos|copy|move|rename|sort|tidy|back ?up|blender)\b", re.I)


def quiet(text: str, tools: bool) -> bool:
    """Might this be done with files and connected tools alone? The planner has the last word
    (background.py): it says when a part needs the screen, before it does anything."""
    return not _SCREEN.search(text) and (tools or _FILES.search(text) is not None)


def mark(tools: list[str]) -> str:
    """Which connected tools are on, in short: with another one a job may do without the screen."""
    return hashlib.sha1("\n".join(sorted(tools)).encode()).hexdigest()[:10]


# --- when -----------------------------------------------------------------------
def _clock(at: str) -> tuple[int, int] | None:
    m = re.fullmatch(r"(\d\d):(\d\d)", at)
    return (int(m[1]), int(m[2])) if m and int(m[1]) < 24 and int(m[2]) < 60 else None


def due(job: Job, now: float) -> list[float]:
    """The runs planned after `seen`, up to now (at most the last two weeks)."""
    if not job.on or not job.days or not (hm := _clock(job.at)):
        return []
    start = max(job.seen, now - 14 * 86400)
    day, out = datetime.fromtimestamp(start).replace(hour=hm[0], minute=hm[1], second=0, microsecond=0), []
    while (t := day.timestamp()) <= now:
        if t > start and day.weekday() in job.days:
            out.append(t)
        day += timedelta(days=1)
    return out


def next_run(job: Job, now: float) -> float | None:
    if not job.on or not job.days or not (hm := _clock(job.at)):
        return None
    day = datetime.fromtimestamp(now).replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    for _ in range(9):
        if day.timestamp() > now and day.weekday() in job.days:
            return day.timestamp()
        day += timedelta(days=1)
    return None


def _twelve_hours() -> bool:
    """The clock the user chose in Windows."""
    if sys.platform != "win32":
        return False
    import ctypes

    buf = ctypes.create_unicode_buffer(8)
    ctypes.windll.kernel32.GetLocaleInfoEx(None, 0x23, buf, 8)  # LOCALE_ITIME
    return buf.value == "0"


TWELVE = _twelve_hours()


def clock(at: str | float) -> str:
    h, m = _clock(at) if isinstance(at, str) else time.localtime(at)[3:5]
    return f"{h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}" if TWELVE else f"{h:02d}:{m:02d}"


def day_name(t: float, now: float) -> str:
    gap = (datetime.fromtimestamp(t).date() - datetime.fromtimestamp(now).date()).days
    at = datetime.fromtimestamp(t)
    return {0: "today", 1: "tomorrow", -1: "yesterday"}.get(gap) or (NAMES[at.weekday()] if 0 < gap < 7 else f"{at.day} {at:%b}")


def upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def days_text(days: tuple[int, ...]) -> str:
    if days == ALL:
        return "every day"
    if days == WORK:
        return "every weekday"
    names = [NAMES[i] for i in days]
    return "every " + (" and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else names[0])


# --- what the user said ----------------------------------------------------------
_NUM = {w: i for i, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}
_MIN = {"fifteen": 15, "thirty": 30, "forty five": 45, "forty-five": 45}
_DAYS = {"day": ALL, "weekday": WORK, "week day": WORK, "workday": WORK, "work day": WORK, "working day": WORK,
         "weekend": END, "morning": ALL, "afternoon": ALL, "evening": ALL, "night": ALL}
for _i, _n in enumerate(NAMES):
    for _w in (_n.lower(), _n[:3].lower()):
        _DAYS[_w] = (_i,)
_DAYS |= {"tues": (1,), "thur": (3,), "thurs": (3,)}
_ONE = "(?:" + "|".join(sorted((re.escape(w) for w in _DAYS), key=len, reverse=True)) + r")s?"
_WHEN_DAYS = re.compile(
    rf"(?:on\s+)?(?:(?P<every>every|each)\s+(?:single\s+)?(?P<list>{_ONE}(?:\s*(?:,\s*and|,|and|&)\s*(?:every\s+|each\s+)?{_ONE})*)"
    rf"|(?P<daily>daily|everyday|weekdays|weekends|(?:{'|'.join(n.lower() + 's' for n in NAMES)})))\b"
    r"(?:\s+(?P<part>morning|afternoon|evening|night)s?\b)?", re.I)
_WHEN_TIME = re.compile(
    rf"(?:(?:at|@)\s*(?:(?P<word>noon|midday|midnight)|(?P<past>half past|quarter past|quarter to)\s+(?P<ph>\d{{1,2}}|{'|'.join(_NUM)})"
    rf"|(?P<h>\d{{1,2}})(?:[:.](?P<m>\d\d))?|(?P<hw>{'|'.join(_NUM)})(?:\s+(?P<mw>{'|'.join(_MIN)}))?)(?:\s*o'?\s?clock)?"
    r"|(?P<h2>\d{1,2})(?:[:.](?P<m2>\d\d))?(?=\s*[ap]\.?m\b))"
    r"(?:\s*(?P<ap>[ap])\.?\s?m\b\.?)?(?:\s+(?:in the\s+(?P<part>morning|afternoon|evening)|at\s+(?P<night>night)))?(?!\w|[:.]\d)", re.I)
_GAP = re.compile(r"[\s,:;.\-–—]*(?:(?:and|then|please|just|can you|could you|i want you to|i'd like you to)\s+)*", re.I)
_HELLO = re.compile(r"(?:(?:hey|hi|ok|okay)\s+)?(?:echo\b[\s,.!]*)?(?:(?:please|can you|could you|i want you to)[\s,]+)*", re.I)
# "Every Monday at 10 I have a standup": something the user tells, not something to do.
_TOLD = re.compile(r"(?:i|i'\w+|we|we'\w+|you|he|she|they|it|it's|there|there's|this|that|the|a|an|my|our|his|her|their|is|are|was|were|does|did"
                   r"|for|until|till|to|because|when|if|with|from|except|starting|unless)\b", re.I)
# With the time last ("open my mail every day at 8") the days could belong to what is asked
# ("add a meeting every Monday at 10"), so only these.
_DOES = re.compile(r"(?:open|start|launch|run|play|show|check|close|quit|empty|clean|back up|tell me|read me|mute|unmute)\b", re.I)


def _read_days(s: str, at: int) -> tuple[tuple[int, ...], str, int] | None:
    m = _WHEN_DAYS.match(s, at)
    if not m:
        return None
    words = re.findall(_ONE, m["list"] or m["daily"], re.I) if not (m["daily"] or "").lower() in ("daily", "everyday") else ["day"]
    days: set[int] = set()
    part = (m["part"] or "").lower()
    for w in words:
        w = " ".join(w.lower().split())
        w = w if w in _DAYS else w.removesuffix("s")
        days |= set(_DAYS[w])
        part = part or (w if w in ("morning", "afternoon", "evening", "night") else "")
    return tuple(sorted(days)), part, m.end()


def _read_time(s: str, at: int, part: str) -> tuple[str, int] | None:
    m = _WHEN_TIME.match(s, at)
    if not m:
        return None
    word = (m["word"] or "").lower()
    part = (m["part"] or m["night"] or part or "").lower()
    half = (m["ap"] or "").lower()
    if word:
        h, mi = (0, 0) if word == "midnight" else (12, 0)
    else:
        raw = m["h"] or m["h2"] or m["ph"] or m["hw"]
        h = int(raw) if raw.isdigit() else _NUM[raw.lower()]
        mi = int(m["m"] or m["m2"] or 0) if not m["mw"] else _MIN[m["mw"].lower()]
        past = (m["past"] or "").lower()
        if past:
            h, mi = (h - 1 or 12, 45) if past == "quarter to" else (h, 30 if past.startswith("half") else 15)
        if half and not 0 <= h <= 12:
            return None
        if half == "a" or (part == "morning" and not half):
            h = 0 if h == 12 else h
        elif half == "p" or part in ("afternoon", "evening") or (part == "night" and 5 <= h < 12):
            h = h + 12 if h < 12 else h
        elif part == "night":
            h = 0 if h == 12 else h
        elif 1 <= h <= 5 and not (raw or "").startswith("0"):
            h += 12  # "at 5" is the afternoon; the reply says so
    return (f"{h:02d}:{mi:02d}", m.end()) if h < 24 and mi < 60 else None


def _when(s: str, at: int) -> tuple[tuple[int, ...], str, int] | None:
    """Days and a time from `at` on, in either order. The time is "" when only the days are there."""
    days = _read_days(s, at)
    if days:
        t = _read_time(s, _skip(s, days[2]), days[1])
        return (days[0], t[0], t[1]) if t else (days[0], "", days[2])
    t = _read_time(s, at, "")
    if t and (days := _read_days(s, _skip(s, t[1]))):
        t = _read_time(s, at, days[1]) or t
        return days[0], t[0], days[2]
    return None


def _skip(s: str, at: int) -> int:
    return re.compile(r"[\s,]*").match(s, at).end()


def parse(text: str) -> tuple[str, tuple[int, ...], str] | None:
    """What to do, on which days, at what time ("" when that is missing). None: not a request to save."""
    s = " ".join((text or "").replace("’", "'").split())
    if not 8 < len(s) <= 600:
        return None
    start = _HELLO.match(s).end()
    got = _when(s, start)
    if got:
        what = s[_GAP.match(s, got[2]).end():]
        ok = len(what.split()) > 1 or len(what) > 4
        return (what, got[0], got[1]) if ok and not _TOLD.match(what) and (got[1] or _DOES.match(what)) else None
    if _DOES.match(s, start):
        for m in re.finditer(r"\s(?=(?:every|each|daily|everyday|weekdays|weekends|on\s|at\s|@))", s[start:], re.I):
            got = _when(s, start + m.end())
            if got and got[1] and not s[got[2]:].strip(" .!"):
                return s[start:start + m.start()].rstrip(" ,"), got[0], got[1]
    return None


def add(text: str, days: tuple[int, ...], at: str, d: Path) -> tuple[Job | None, str]:
    """The new job, or None and why not."""
    text = " ".join(text.split()).rstrip(" .")
    if clean(text, 10**6) != text:
        return None, "That has a password, a key or a card number in it, so I won't save it."
    have = every(d)
    if same := next((j for j in have if j.text.casefold() == text.casefold() and j.days == days and j.at == at), None):
        return None, f"That is already one of your saved jobs{'' if same.on else ', but it is paused'}."
    if len(have) >= MOST:
        return None, f"You have {MOST} saved jobs already. Remove one first."
    job = Job(upper(text), days, at)
    try:
        save(job, d)
    except OSError as exc:
        return None, f"I couldn't save that: {exc.strerror or exc}."
    return job, ""


def take(text: str, d: Path | None = None, now: float | None = None) -> str | None:
    """The answer to a request to save a job. None: it is an ordinary request."""
    d = d or folder()
    got = parse(text) if d else None
    if got is None:
        return None
    what, days, at = got
    if not at:
        return f"At what time? Say it like: {days_text(days)} at 8, {what[:1].lower() + what[1:]}"
    if re.match(r"\d|(?:" + "|".join(_NUM) + r")\b[\s,]", what, re.I) or parse(what):
        return "I keep one time for each job. Tell me each time as its own request."
    job, problem = add(what, days, at, d)
    if job is None:
        return problem
    now = time.time() if now is None else now
    first = next_run(job, now)
    return f"Saved. {upper(days_text(days))} at {clock(at)}: {job.text}. First time {day_name(first, now)}."
