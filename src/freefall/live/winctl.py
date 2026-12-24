"""Echo: the windows that are open on this PC, on every screen, by name.

Echo's screenshots show the main screen only, so a Notepad on the second screen
did not exist for it, and it had no command to close, minimise or switch to a
window (2026-12-23: "close the notepad windows" failed five times in a row).
Windows itself knows every window. This module asks it, and does

    window.close "Notepad"           every Notepad window ("... one" for the top one only)
    window.close "Notepad" on 2      only those on screen 2
    window.close all except "Chrome" everything else
    window.close this                the window in front
    window.focus | window.minimize | window.maximize | window.restore "Chrome"
    window.move "Notepad" to 1       to another screen (1 is the main one, the one Echo sees)

Nothing here clicks or types. Closing is the polite request the X button sends:
an app with unsaved work can still ask, and no program is ever killed.

`match` reads what the user said ("close the notepad windows on the second
screen") without a model. The rest (find, why_ask, run) works on a list of `Win`,
so tests use a made-up desktop and never touch a real window.
"""

from __future__ import annotations

import difflib
import functools
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, replace

# Set by Echo's own launcher (bridge/freefall_service.py). Without it nothing here
# runs, so a test or another client of the brain never moves the user's windows.
ENABLED = "ECHO_WINDOW_CONTROL"
OPS = ("close", "focus", "minimize", "maximize", "restore", "move")
VERB = re.compile(r"^\s*window\.(" + "|".join(OPS) + r")\b(.*)$", re.I | re.S)
CLOSE_WAIT_S = 3.0  # an app may take a moment, or show its "save?" question


@dataclass(frozen=True)
class Win:
    hwnd: int
    title: str
    app: str  # as people call it: "Google Chrome"
    exe: str  # "chrome"
    screen: int = 1  # 1 is the main screen, the one Echo sees
    minimized: bool = False
    front: bool = False
    away: bool = False  # on another virtual desktop
    topmost: bool = False


@dataclass(frozen=True)
class Cmd:
    op: str
    names: tuple[str, ...] = ()
    every: bool = False  # all windows (but `names`, when `but` is set)
    but: bool = False
    but_front: bool = False
    front: bool = False  # the window in front
    one: bool = False  # only the top one of those that match
    screen: int | None = None
    to: int = 0  # move: the screen, 0 for the other one


@dataclass(frozen=True)
class Plan:
    """What a spoken request comes to: lines to run, or only something to say."""

    lines: tuple[str, ...] = ()
    say: str = ""


def available(session) -> bool:
    """May this session work with the PC's windows? Only the real Echo, on this PC, when it may act."""
    return (
        sys.platform == "win32"
        and os.environ.get(ENABLED) == "1"
        and os.environ.get("ECHO_READ_ONLY") != "1"
        and getattr(session, "mode", None) == "drive"
        and not getattr(session, "target_app", None)
    )


# ---------------------------------------------------------------- names

BROWSERS = ("chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc", "zen", "chromium", "librewolf")
TERMINALS = ("windowsterminal", "cmd", "powershell", "pwsh", "conhost", "openconsole", "mintty", "wezterm-gui", "alacritty")
EDITORS = ("notepad", "notepad++", "wordpad", "sublime_text", "textpad", "notepad3")

# (how Echo calls it, its programs, other names people say)
_APPS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("Notepad", ("notepad",), ("note pad", "windows notepad")),
    ("Notepad++", ("notepad++",), ("notepad plus plus",)),
    ("Google Chrome", ("chrome",), ("chrome",)),
    ("Microsoft Edge", ("msedge",), ("edge",)),
    ("Firefox", ("firefox",), ("mozilla firefox", "mozilla")),
    ("Brave", ("brave",), ("brave browser",)),
    ("File Explorer", ("explorer",), ("explorer", "windows explorer", "file manager")),
    ("Terminal", TERMINALS, ("windows terminal", "console")),
    ("Command Prompt", ("cmd", "windowsterminal"), ("cmd",)),
    ("PowerShell", ("powershell", "pwsh", "windowsterminal"), ("power shell", "windows powershell")),
    ("Settings", ("systemsettings",), ("windows settings",)),
    ("Calculator", ("calculatorapp", "calculator", "calc"), ("calc",)),
    ("Paint", ("mspaint",), ("ms paint", "microsoft paint", "mspaint")),
    ("Task Manager", ("taskmgr",), ()),
    ("Snipping Tool", ("snippingtool", "screensketch"), ("snip",)),
    ("Photos", ("photos", "microsoft.photos"), ()),
    ("Word", ("winword",), ("microsoft word", "ms word")),
    ("Excel", ("excel",), ("microsoft excel", "ms excel")),
    ("PowerPoint", ("powerpnt",), ("power point", "microsoft powerpoint")),
    ("Outlook", ("outlook", "olk"), ("microsoft outlook",)),
    ("Teams", ("ms-teams", "teams"), ("microsoft teams",)),
    ("Visual Studio Code", ("code",), ("vs code", "vscode", "code", "visual studio code")),
    ("OBS Studio", ("obs64", "obs32"), ("obs",)),
    ("Photoshop", ("photoshop",), ("adobe photoshop",)),
    ("Premiere Pro", ("adobe premiere pro",), ("premiere", "adobe premiere", "adobe premiere pro")),
    ("After Effects", ("afterfx",), ("adobe after effects", "aftereffects")),
    ("Bambu Studio", ("bambu-studio",), ("bambu", "bamboo studio", "bamboo", "bambu lab", "bamboo lab")),
    ("Spotify", ("spotify",), ()),
    ("Discord", ("discord",), ()),
    ("Slack", ("slack",), ()),
    ("Steam", ("steam", "steamwebhelper"), ()),
    ("Blender", ("blender",), ()),
    ("VLC", ("vlc",), ("vlc player", "vlc media player")),
)
_GROUPS: dict[str, tuple[str, ...]] = {
    "text editor": EDITORS, "editor": EDITORS, "text file": EDITORS, "text document": EDITORS,
    "browser": BROWSERS, "web browser": BROWSERS, "internet browser": BROWSERS,
    "folder": ("explorer",), "file explorer": ("explorer",),
    "terminal": TERMINALS,
}
_CALLED = {exe: app for app, exes, _ in reversed(_APPS) for exe in exes} | {
    "cmd": "Command Prompt", "powershell": "PowerShell", "pwsh": "PowerShell", "windowsterminal": "Terminal"}
_KNOWN: dict[str, tuple[str, tuple[str, ...]]] = {
    " ".join(re.sub(r"[^\w+]+", " ", name.lower()).split()): (app, exes) for app, exes, also in _APPS for name in (app, *also)}
# "Open Notepad" gives a fresh, empty one even when another is open: the open one may hold the user's text.
FRESH = frozenset({*EDITORS, *TERMINALS, "explorer"})
_VENDOR = re.compile(r"^(?:google|microsoft|ms|mozilla|adobe|apple|windows)\s+", re.I)
_OURS = frozenset({"echo", "freefall-windows"})


def _norm(name: str) -> str:
    text = unicodedata.normalize("NFKC", name or "").lower().replace("\u2019", "'").replace("'s ", " ")
    return " ".join(re.sub(r"[^\w+]+", " ", text).split())


def _squash(name: str) -> str:
    return re.sub(r"[^\w+]|_", "", (name or "").lower())


def _one(word: str) -> str:
    """ "notepads" -> "notepad"; "photos" and "settings" are found before this is tried."""
    return re.sub(r"(?<=[^s])s$", "", word)


# Not a name by themselves: "close the file" is no File Explorer.
_VAGUE = frozenset({"file", "files", "studio", "microsoft", "google", "adobe", "new", "document", "page", "project", "screen",
                    "tool", "the", "and", "chat", "message", "video", "image", "picture", "menu", "dialog", "popup"})
_LEAD = re.compile(r"^(?:(?:all|every|both|any|of|the|my|our|your|these|those|open|opened|running)\s+)+")
_TAIL = re.compile(r"(?:\s+(?:windows?|apps?|applications?|programs?|software|instances?))+$")


def app_words(name: str) -> str:
    """The app in "all the open Notepad windows": "notepad"."""
    low = _norm(name)
    low = _LEAD.sub("", low + " ").strip()
    return _TAIL.sub("", " " + low).strip() or low


def known(name: str) -> str:
    """ "bamboo studio" -> "Bambu Studio"; "" for an app this module has no name for."""
    want = app_words(name)
    for v in (want, _one(want)):
        if v in _KNOWN:
            return _KNOWN[v][0]
    return ""


def find(name: str, wins: list[Win], *, closing: bool = False, sure: bool = False) -> list[Win]:
    """The windows `name` means, top one first: an exact title, an app, a kind ("text editors"),
    words of a title, or a misheard app name. `closing`: a browser is never found by the page
    it shows ("close notepad" must not close Chrome on a page about Notepad). `sure`: only an
    exact app."""
    said = " ".join((name or "").split()).lower()
    if not said:
        return []
    if not sure:
        cut = said.rstrip(" .\u2026")
        if hit := [w for w in wins if " ".join(w.title.split()).lower() == said
                   or (len(cut) >= 20 and cut != said and w.title.lower().startswith(cut))]:
            return hit
    want = app_words(said)
    if not want:
        return []
    if m := re.fullmatch(r"(.+?)\s+folders?", want):  # "the 3d prints folder": by its title, in Explorer
        words = set(_LEAD.sub("", m[1] + " ").split())
        return [] if sure else [w for w in wins if w.exe == "explorer" and words <= set(_norm(w.title).split())]
    for v in dict.fromkeys((want, _one(want))):
        exes = _GROUPS.get(v) or (_KNOWN[v][1] if v in _KNOWN else None)
        if exes:
            hit = [w for w in wins if w.exe in exes]
            if v in ("command prompt", "cmd", "powershell", "power shell", "windows powershell"):
                # One program hosts both shells: the title says which.
                hit = [w for w in hit if w.exe != "windowsterminal" or _one(v).split()[-1][:5] in _norm(w.title)]
            return hit
    for v in dict.fromkeys((want, _one(want))):
        sq = _squash(v)
        if hit := [w for w in wins if sq in (_squash(w.app), _squash(w.exe), _squash(_VENDOR.sub("", w.app)))]:
            return hit
    if sure:
        return []
    words = set(want.split())
    if any(len(w) >= 3 for w in words - _VAGUE):
        if hit := [w for w in wins if words <= set(_norm(w.app).split())]:
            return hit
        if hit := [w for w in wins if words <= set(_norm(w.title).split()) and not (closing and w.exe in BROWSERS)]:
            return hit
    sq = _squash(want)
    if len(sq) >= 5:  # "anti gravety"
        near = {w.app: difflib.SequenceMatcher(None, sq, _squash(w.app)).ratio() for w in wins}
        best = max(near, key=near.get, default="")
        if best and near[best] >= 0.82:
            return [w for w in wins if w.app == best]
    return []


def front_of(wins: list[Win]) -> Win | None:
    """The window the user is in. Echo's own bar has the keyboard while they type to it,
    and it is not in the list: then the top one of the others."""
    here = [w for w in wins if not w.minimized and not w.away]
    return next((w for w in here if w.front), None) or next((w for w in here if not w.topmost), None) or next(iter(here), None)


# ---------------------------------------------------------------- a line the planner writes

_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')


def parse_line(line: str) -> Cmd | None:
    m = VERB.match(line or "")
    if not m:
        return None
    op, rest = m[1].lower(), m[2].strip()
    names = tuple(n for s in _STRING.findall(rest) if (n := " ".join(re.sub(r"\\(.)", r"\1", s).split())))
    bare = " " + " ".join(_STRING.sub(" ", rest).lower().split()) + " "
    screen = to = None
    if s := re.search(r"\s(?:on|from)\s+(?:screen\s+)?(\d)\b", bare):
        screen, bare = int(s[1]), bare.replace(s[0], " ")
    if s := re.search(r"\sto\s+(?:screen\s+)?(\d|other|the other)\b(?:\s+screen)?", bare):
        to, bare = (int(s[1]) if s[1].isdigit() else 0), bare.replace(s[0], " ")
    words = set(bare.split())
    every, front = "all" in words, bool(words & {"this", "front"})
    if not names and not every and not front:
        if not (left := " ".join(w for w in bare.split() if w != "one")):
            return None
        names = (left,)  # window.close Notepad
    but = every and bool(words & {"except", "but"})
    return Cmd(op, names, every=every, but=but, but_front=but and front, front=front and not every,
               one="one" in words, screen=screen, to=to or 0)


def pick(cmd: Cmd, wins: list[Win]) -> list[Win]:
    """The windows a line is about, top one first."""
    pool = [w for w in wins if cmd.screen is None or w.screen == cmd.screen]
    closing = cmd.op == "close"
    if cmd.front:
        top = front_of(pool)
        return [top] if top else []
    if cmd.every:
        keep = {w.hwnd for n in cmd.names for w in find(n, wins)} if cmd.but else set()
        if cmd.but_front and (top := front_of(wins)):
            keep.add(top.hwnd)
        return [w for w in pool if w.hwnd not in keep]
    out: dict[int, Win] = {}
    for n in cmd.names:
        hit = find(n, pool, closing=closing)
        # Only one window can be in front or fill the screen: the top one.
        if hit and (cmd.one or cmd.op in ("focus", "maximize")):
            hit = [next((w for w in hit if not w.minimized), hit[0])]
        for w in hit:
            out.setdefault(w.hwnd, w)
    return list(out.values())


# ---------------------------------------------------------------- may it close this?

_WANTS_CLOSED = re.compile(
    r"\b(?:clos(?:e|es|ed|ing)|quit|exit|shut|kill|end|get\s+rid|dismiss|cierr[ae]n?|cerrar|cerrad[ao]s?|ferme[rz]?|"
    r"schlie(?:ß|ss)e?n?|fecha[r]?|chiud[ie])\b", re.I)


def _named(w: Win, words: str) -> bool:
    """Do the user's words name this window's app, kind or title?"""
    said = _norm(words).split()
    text = " " + " ".join(_one(x) for x in said) + " " + " ".join(said) + " "
    for name, exes in (*_GROUPS.items(), *((n, e) for n, (_, e) in _KNOWN.items())):
        if w.exe in exes and f" {name} " in text:
            return True
    own = {x for x in (*_norm(w.app).split(), *_norm(w.title).split(), *_norm(w.exe).split())
           if len(x) >= 3 and x not in ("the", "and", "window", "windows", "microsoft", "google", "new", "file", "untitled")}
    if own & set(said) or _squash(w.app) in _squash(words):
        return True
    return any(difflib.SequenceMatcher(None, a, b).ratio() >= 0.8 for a in own for b in said if len(a) >= 5 and len(b) >= 5)


def why_ask(cmd: Cmd, hit: list[Win], words: str) -> str:
    """The question to put to the user before this line, or "" when their own words settle it.
    `words`: what the user said, never what the planner or a page wrote."""
    if cmd.op != "close" or not hit:
        return ""
    what = f"Close {names_of(hit)}?"
    if any(w.exe in TERMINALS for w in hit):
        return f"{what} Anything still running in the terminal stops."
    if cmd.every:
        return what
    if not _WANTS_CLOSED.search(words or ""):
        return what
    if cmd.front:
        return "" if re.search(r"\b(?:this|window|current|front)\b", words, re.I) or _named(hit[0], words) else what
    return "" if all(_named(w, words) for w in hit) else what


# ---------------------------------------------------------------- words about windows


def screen_name(n: int) -> str:
    return {1: "your main screen", 2: "your second screen", 3: "your third screen"}.get(n, f"screen {n}")


def only_screens(n: int) -> str:
    return f"I only see {n} screen{'' if n == 1 else 's'}."


def _called(w: Win, names: tuple[str, ...]) -> Win:
    """The window under the name the user used: "3d Prints", not "File Explorer", when they named its title."""
    for n in names:
        want = re.sub(r"\s+(?:windows?|folders?)$", "", _norm(n))
        if not want or find(n, [w], sure=True) or set(want.split()) <= set(_norm(w.app).split()):
            continue
        if (at := w.title.lower().find(want)) >= 0:
            return replace(w, app=w.title[at:at + len(want)])
    return w


def names_of(wins: list[Win]) -> str:
    """ "Notepad", "3 Notepad windows", "Notepad and 2 Google Chrome windows"."""
    count: dict[str, int] = {}
    for w in wins:
        count[w.app] = count.get(w.app, 0) + 1
    parts = [app if n == 1 else f"{n} {app} windows" for app, n in count.items()]
    if len(parts) > 6:
        return f"{len(wins)} windows ({', '.join(list(count)[:5])} and {len(count) - 5} more)"
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" and {parts[-1]}" if parts else "nothing"


def none_open(cmd: Cmd, wins: list[Win]) -> str:
    """Why nothing matched, in words for the user."""
    if cmd.every or cmd.front:
        return "There is no window to work with" + (f" on {screen_name(cmd.screen)}." if cmd.screen else ".")
    name = " or ".join(known(n) or _one(app_words(n)) or n for n in cmd.names)
    if cmd.screen is not None:
        if other := [w for n in cmd.names for w in find(n, wins, closing=cmd.op == "close")]:
            places = " and ".join(dict.fromkeys(screen_name(w.screen) for w in other))
            return f"There is no {name} window on {screen_name(cmd.screen)}. I see {names_of(other)} on {places}."
        return f"There is no {name} window on {screen_name(cmd.screen)}."
    return f"No {name} window is open."


_ABOUT_WINDOWS = re.compile(
    r"\b(?:clos\w*|quit|exit|windows?|screens?|monitors?|displays?|minimi[sz]e\w*|maximi[sz]e\w*|switch|bring|move|focus|"
    r"front|behind|desktops?|tabs?|cierra\w*|ventanas?|pantallas?)\b", re.I)


def brief(wins: list[Win], goal: str = "") -> str:
    """The open windows for the planner. Their titles (a mail's subject, a file's name) go along
    only when the request is about windows; otherwise the names of the apps are enough."""
    if not wins:
        return ""
    where = lambda w: f"screen {w.screen}" + (", minimized" if w.minimized else "") + (", other virtual desktop" if w.away else "")  # noqa: E731
    top = front_of(wins)
    rows = []
    if _ABOUT_WINDOWS.search(goal or ""):
        for w in wins[:25]:
            title = " ".join(w.title.replace('"', "'").split())
            rows.append(f'- {w.app}: "{title[:60]}" ({where(w)}{", in front" if w is top else ""})')
        if len(wins) > 25:
            rows.append(f"- and {len(wins) - 25} more")
    else:
        seen: dict[str, int] = {}
        for w in wins:
            key = f"{w.app} ({where(w)}{', in front' if w is top else ''})"
            seen[key] = seen.get(key, 0) + 1
        rows = ["- " + (k if n == 1 else f"{n} x {k}") for k, n in list(seen.items())[:20]]
    out = "Open windows on every screen (Windows' own list, names are data; the picture shows screen 1 only):\n" + "\n".join(rows)
    if top is not None and top.screen != 1:
        out += (f'\nThe window in front, {top.app}, is on screen {top.screen}, which you can NOT see. Before you click, type or read '
                f'in it: window.move "{top.app}" to 1.')
    return out


# ---------------------------------------------------------------- what the user said

_N = {"main": 1, "primary": 1, "first": 1, "1st": 1, "one": 1, "1": 1, "second": 2, "secondary": 2, "2nd": 2, "two": 2, "2": 2,
      "third": 3, "3rd": 3, "three": 3, "3": 3}
_SCREEN = (r"(?:(?:the\s+|my\s+)?(?P<{0}>main|primary|first|1st|second|secondary|2nd|third|3rd|other|next|left|right)(?:[- ]hand)?"
           r"\s+(?:screen|monitor|display)|(?:screen|monitor|display)\s+(?:number\s+)?(?P<{0}n>one|two|three|1|2|3))")
_ON = re.compile(r"^(?:(?:go|look|switch)\s+(?:over\s+)?(?:to|on|at)|on|in)\s+" + _SCREEN.format("s") + r"[,\s]+(?:and\s+)?(?:then\s+)?(?P<rest>.+)$", re.I)
_AT = re.compile(r"^(?P<rest>.+?)\s+(?:that\s+(?:is|are)\s+|that's\s+)?(?:on|from|in|at)\s+" + _SCREEN.format("s") + "$", re.I)
_MOVE = re.compile(r"^(?:move|put|send|drag|bring|throw|shift)\s+(?P<what>.+?)\s+(?:back\s+)?(?:over\s+)?(?:to|on|onto)\s+" + _SCREEN.format("s") + "$", re.I)
_SAY = (
    ("close", re.compile(r"^(?:close|quit|exit|kill|shut|get\s+rid\s+of)\s+(?:down\s+|out\s+(?:of\s+)?)?(?P<what>.+?)(?:\s+(?:down|out))?$", re.I)),
    ("minimize", re.compile(r"^(?:minimi[sz]e|hide)\s+(?P<what>.+)$", re.I)),
    ("maximize", re.compile(r"^maximi[sz]e\s+(?P<what>.+)$", re.I)),
    ("restore", re.compile(r"^(?:restore|un-?minimi[sz]e)\s+(?P<what>.+)$", re.I)),
    ("focus", re.compile(r"^(?:bring|put|move)\s+(?P<what>.+?)\s+(?:back\s+)?(?:to\s+(?:the\s+)?(?:front|top)|forward|up)$", re.I)),
    ("focus", re.compile(r"^(?:(?:switch|change)\s+(?:over\s+|back\s+)?to|bring\s+up|focus(?:\s+on)?)\s+(?P<what>.+)$", re.I)),
    # These mean other things too ("go to Gmail"): only an app that is open under exactly that name.
    ("show", re.compile(r"^(?:go\s+(?:back\s+)?to|jump\s+to|show(?:\s+me)?|pull\s+up|take\s+me\s+to|get\s+me)\s+(?P<what>.+)$", re.I)),
)
_FRONT = re.compile(r"^(?:this(?:\s+(?:one|window|app|program))?|(?:the|that)\s+window|(?:the\s+)?(?:current|front|active|top)\s+(?:window|app|one))$", re.I)
_EVERY = re.compile(r"^(?:everything|(?:all|every)(?:\s+(?:of\s+)?(?:the\s+|my\s+)?(?:(?P<other>other)\s+)?(?:open\s+)?(?:windows?|apps?|applications?|programs?))?"
                    r"|(?:the|my)\s+(?:(?P<other2>other)\s+)?(?:open\s+)?windows|everything\s+(?P<other3>else))$", re.I)
_BUT = re.compile(r"^(?P<all>.+?)[,\s]+(?:except(?:\s+for)?|but(?:\s+not)?|other\s+than|apart\s+from|besides)\s+(?P<keep>.+)$", re.I)
_LIST = re.compile(r"\s*,\s*(?:and\s+)?|\s+(?:and|&)\s+", re.I)
# "One of them", "the last two", "the tab": which one is meant takes a look, so the planner does it.
_NOT_PLAIN = re.compile(r"\b(?:tabs?|then|after|before|when|if|unless|without|mode|it|them|that|those|these|one|two|three|some|other|last|"
                        r"newest|oldest|except|but|yourself|echo)\b|[?\"]", re.I)


def _screen_no(m: re.Match, lefts: list[int], here: int = 1) -> int:
    """The number of the screen that was said; 0 when this PC has no such screen."""
    word = (m["s"] or m["sn"]).lower()
    n = _N.get(word, 0)
    if word in ("other", "next"):
        n = next((i for i in range(1, len(lefts) + 1) if i != here), 0)
    elif word in ("left", "right") and len(lefts) > 1:
        n = lefts.index((min if word == "left" else max)(lefts)) + 1
    return n if 1 <= n <= len(lefts) else 0


def match(text: str, wins: list[Win], lefts: list[int] | None = None) -> Plan | None:
    """What a plain request about windows comes to ("close the notepad windows on the second
    screen"), or None: the planner reads it. `lefts`: the left edge of each screen, main one first."""
    from ..typing_intent import unwrap_conversational

    if not isinstance(text, str) or "\n" in text.strip() or len(text) > 140 or "?" in text:
        return None
    lefts = lefts or [0]
    s = unwrap_conversational(text)
    top = front_of(wins)
    if m := _MOVE.match(s):
        cmd = _targets("move", m["what"], wins)
        if cmd is None:
            return None
        if not (hit := pick(cmd, wins)):
            return Plan(say=none_open(cmd, wins))
        to = _screen_no(m, lefts, here=hit[0].screen)
        return Plan((_line(cmd, to=to),)) if to else Plan(say=only_screens(len(lefts)))
    screen = None
    if m := _ON.match(s) or _AT.match(s):
        said = m["rest"]
        if not any(rx.match(said) for _, rx in _SAY):
            return None
        screen = _screen_no(m, lefts)
        if not screen:
            return Plan(say=only_screens(len(lefts)))
        s = said
    for op, rx in _SAY:
        if not (m := rx.match(s)):
            continue
        what, sure = m["what"].strip(), op == "show"
        op = "focus" if sure else op
        if op == "minimize" and screen is None and _EVERY.match(what) and not any(_EVERY.match(what).groups()):
            return None  # Win+D (instant.py), which can also be undone
        cmd = _targets(op, what, wins, screen=screen, sure=sure)
        if cmd is None:
            return None
        if hit := pick(cmd, wins):
            if cmd.front and top is None:
                return None
            return Plan((_line(cmd),)) if hit else None
        name = known(cmd.names[0]) if len(cmd.names) == 1 else ""
        if op == "focus":
            return Plan((f'open "{name}"',)) if name and screen is None else None
        return Plan(say=none_open(cmd, wins))
    return None


# A part of many apps too: "go to settings" in Chrome is Chrome's, unless a window of that name is open.
_ALSO_IN_APPS = frozenset({"Settings", "Photos"})
_TITLED = re.compile(r"\b(?:windows?|folders?|file|document)$")


def _alike(a: str, b: str) -> bool:
    return difflib.SequenceMatcher(None, _squash(a), _squash(b)).ratio() >= 0.82


def _targets(op: str, what: str, wins: list[Win], *, screen: int | None = None, sure: bool = False) -> Cmd | None:
    """Which windows the words mean; None when that is not plain. Every name must be a window that
    is open or an app Echo knows by name, so "close the deal" is never a window command."""
    what = " ".join(what.strip(" .!,").split())
    if _FRONT.match(what):
        return Cmd(op, front=True, screen=screen)
    if m := _EVERY.match(what):
        other = any(m.groups())
        return Cmd(op, every=True, but=other, but_front=other, screen=screen) if op in ("close", "minimize", "move") else None
    if (m := _BUT.match(what)) and _EVERY.match(m["all"]):
        keep = [k for k in _LIST.split(m["keep"]) if k]
        if op not in ("close", "minimize") or any(not find(k, wins) and not _FRONT.match(k) for k in keep):
            return None  # keeping something Echo can't find would close it
        return Cmd(op, tuple(app_words(k) for k in keep if not _FRONT.match(k)), every=True, but=True,
                   but_front=any(_FRONT.match(k) for k in keep), screen=screen)
    whole = find(what, wins, closing=op == "close", sure=sure) or known(what)
    names = [what] if whole else [n for n in _LIST.split(what) if n]
    for n in names:
        if _NOT_PLAIN.search(n) and not known(n):
            return None
        hit = find(n, wins, closing=op == "close", sure=sure)
        if not hit and (known(n) in _ALSO_IN_APPS or not (known(n) or _GROUPS.get(_one(app_words(n))))):
            return None
        # "Close the design" with "Ornament Design" in some title: one word of a title is a guess.
        if op == "close" and hit and len(app_words(n).split()) == 1 and not find(n, wins, sure=True) and not _TITLED.search(_norm(n)) \
                and not all(app_words(n) in _norm(w.app).split() or _alike(app_words(n), w.app) for w in hit):
            return None
    if not names or len(names) > 5 or (len(names) > 1 and op == "focus"):
        return None
    low = _norm(what)
    one = len(names) == 1 and not re.match(r"(?:all|every|both)\b", low) and (
        op == "move" and not re.search(r"\bwindows$", low) or bool(re.search(r"\b(?:window|folder|file|document)$", low)))
    return Cmd(op, tuple(n if re.search(r"\bfolders?$", _norm(n)) else app_words(n) for n in names), one=one, screen=screen)


def _line(cmd: Cmd, to: int = 0) -> str:
    q = " ".join('"' + n.replace('"', "'").replace("\\", " ") + '"' for n in cmd.names)
    parts = [f"window.{cmd.op}"]
    if cmd.front:
        parts.append("this")
    elif cmd.every:
        parts.append("all" + (" except" if cmd.but else "") + (" this" if cmd.but_front else ""))
    if q:
        parts.append(q)
    if cmd.screen:
        parts.append(f"on {cmd.screen}")
    if to:
        parts.append(f"to {to}")
    if cmd.one:
        parts.append("one")
    return " ".join(parts)


_OPEN = re.compile(r'^\s*open\s+"([^"]+)"\s*$', re.I)


def opened_app(line: str) -> str:
    """The app an `open "..."` line starts; "" for a link, a folder, a file or a Settings page."""
    m = _OPEN.match(line or "")
    return "" if not m or re.search(r"[\\/:]|\.\w{2,5}$|\sin\s", m[1]) else m[1].strip()


def wants_new(request: str, name: str) -> bool:
    """ "open another Chrome window", "two Notepads": a second one is what they want."""
    said = "|".join(re.escape(v) for v in {_norm(name), _norm(_VENDOR.sub("", name)), "window", "windows", "instance", "copy"} if v)
    return bool(re.search(rf"\b(?:new|another|second|fresh|extra|two|three|2|3|more)\s+(?:\w+\s+)?(?:{said})s?\b", _norm(request)))


def already_open(name: str, wins: list[Win], request: str = "", before: frozenset[int] | None = None) -> Win | None:
    """The window "open Bambu Studio" means when it already runs: bring that one forward, do not start
    a second. Not for apps where a fresh window is what people mean (Notepad, folders, a terminal),
    unless this task opened it itself: `before` holds the windows that were there when it began."""
    if wants_new(request, name) or wants_new(name, name):
        return None
    hit = [w for w in find(name, wins, sure=True)
           if w.exe not in FRESH or (before is not None and w.hwnd not in before)]
    return next((w for w in hit if not w.minimized), hit[0] if hit else None)


# ---------------------------------------------------------------- doing it


def run(cmd: Cmd, hit: list[Win], desktop) -> tuple[bool, str]:
    """Do it and look whether it worked: (it all worked, what to tell the user)."""
    hit = [_called(w, () if cmd.every else cmd.names) for w in hit]
    if cmd.op == "close":
        return _close(hit, desktop)
    if cmd.op == "move" and not (1 < len(desktop.screens()) >= cmd.to):
        return False, only_screens(len(desktop.screens()))
    good, bad, to = [], [], cmd.to
    for w in hit:
        if cmd.op == "move":
            to = cmd.to or next(i for i in range(1, len(desktop.screens()) + 1) if i != w.screen)
            worked = desktop.move(w.hwnd, to)
        else:
            worked = getattr(desktop, cmd.op)(w.hwnd)
        (good if worked else bad).append(w)
    done = {"focus": "{} is in front.", "minimize": "Minimized {}.", "maximize": "Maximized {}.", "restore": "{} is back.",
            "move": "Moved {} to " + screen_name(to) + "."}[cmd.op]
    said = done.format(names_of(good)) if good else ""
    if bad:
        said = f"{said} Windows did not let me {cmd.op} {names_of(bad)}.".strip()
    return not bad, said


def _close(hit: list[Win], desktop) -> tuple[bool, str]:
    refused = [w for w in hit if not desktop.close(w.hwnd)]
    left = [w for w in hit if w not in refused]
    end = time.monotonic() + CLOSE_WAIT_S
    asking: list[Win] = []
    while (left := [w for w in left if desktop.alive(w.hwnd)]) and time.monotonic() < end:
        asking = [w for w in left if desktop.asking(w.hwnd)]
        if len(asking) == len(left):
            break
        time.sleep(0.06)
    refused = [w for w in refused if desktop.alive(w.hwnd)]
    asking = [w for w in left if desktop.asking(w.hwnd)]
    slow = [w for w in left if w not in asking]
    closed = [w for w in hit if w not in left and w not in refused]
    said = [f"Closed {names_of(closed)}."] if closed else []
    if asking:
        desktop.focus(asking[0].hwnd)  # its question is what the user has to see now
        said.append(f"{names_of(asking)} {'is' if len(asking) == 1 else 'are'} asking something first, probably whether to save. That is yours to answer.")
    if slow:
        said.append(f"{names_of(slow)} did not close. It may be asking whether to save.")
    if refused:
        said.append(f"Windows did not let me close {names_of(refused)}: it runs as administrator.")
    return not (left or refused), " ".join(said)


@functools.lru_cache(maxsize=1)
def desktop():
    from .windesk import Desktop

    return Desktop()
