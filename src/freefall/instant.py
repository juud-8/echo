"""Instant commands: a small English grammar matched before any model call.

    open <app or folder>       -> open "<name>"
    scroll up|down [N]         -> scroll X Y 0 DY   (N notches of 3 lines, default 3)
    scroll down a [full] page | page down | scroll up 2 pages | half a page
                               -> scroll X Y 0 DY   (a page is 85% of the frame height)
    next tab | previous tab    -> press control+tab | press control+shift+tab
    zoom in | zoom out         -> press cmd+= | press cmd+-   (ctrl on Windows and Linux)
    find | open the find bar | go back | go forward | reload | new tab | undo
    (and Spanish: buscar en esta página, atrás, adelante, recargar, nueva pestaña, deshacer)
                               -> press cmd+f | cmd+[ | cmd+] | cmd+r | cmd+t | cmd+z
                                  (ctrl+f, alt+left, alt+right, ctrl+r, ctrl+t, ctrl+z off macOS)
                                  all but undo only in a known browser (is_browser)
    press <key chord>          -> press <chord>
    click | double click | right click   -> at the pointer
    type <text>                -> type "<text>"
    again | a little more      -> within 15 s of a scroll: the same scroll
                                  (a little more: half of it)
    another page | one more page -> the same scroll again within 15 s, else one page down

A match becomes ordinary command lines. The session runs them through the
safety gate and its mode (dry-run, background, drive) exactly like lines a
model wrote. Anything else, including a phrase that only looks like one of
these ("open the settings and turn on dark mode", "type a reply to Anna"),
returns None and goes to the model as before. No model, network or key is
needed for a match.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote as url_quote, quote_plus

from .act.keys import parse_combo
from .platforms import resolve_platform
from .commands import MAX_TYPE_CHARS, quote
from .commands import MAX_OPEN_CHARS as MAX_LINK_CHARS
from .open_links import instant_link, link_error

REPEAT_WINDOW_S = 15.0
NOTCH_PX = 120  # one scroll notch: 3 lines of 40 px in screenshot space
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
MAX_OPEN_CHARS = 60
PAGE_FRACTION = 0.85  # a page: this much of the frame height, so a little context stays
MAX_PAGES = 10

# Words that make a phrase a task for the model rather than an instant command.
_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]", re.I
)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)
_OPEN_NAME = re.compile(r"^[\w .'&+~/-]+$")
_POLITE = re.compile(r"^(?:please\s+|hey\s+freefall[,\s]+|freefall[,\s]+|can you\s+|could you\s+)+", re.I)
# For trailing words (also app, folder and key below), match only the last
# separator and strip the rest. On a miss, \s+ retries at every space in a run.
_PLEASE_SUFFIX = re.compile(r"\splease[.!]*$", re.I)
_SCROLL = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$",
    re.I,
)
_NUM = {"a": 1, "one": 1, "1": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_PAGE_SCROLL = re.compile(
    r"^(?:scroll|go|move)\s+(up|down)\s+(?:by\s+)?"
    r"(?:(half)\s+(?:a\s+|of\s+a\s+)?|(a|one|two|three|four|five|\d{1,2})\s+(?:full\s+|whole\s+|entire\s+)?)"
    r"(?:page|screen)s?$",
    re.I,
)
_PAGE_KEY = re.compile(r"^page\s+(up|down)$", re.I)
_ANOTHER_PAGE = re.compile(r"^(?:another|one\s+more|next)\s+(?:full\s+)?(?:page|screen)$|^another(?:\s+one)?$", re.I)
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$", re.I)
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.I)
_CLICK = re.compile(r"^(?:(double|right)[\s-]+)?click(?:\s+(?:here|there|it|that))?$", re.I)
# Common app shortcuts, English and Spanish, by exact phrasing only: anything
# longer ("find Jev on this page", "go back to the inbox") goes to the model.
# Each is one key chord, so nothing is typed and no text field is involved.
_SHORTCUT_PHRASES = {
    "find": (
        r"find|find\s+(?:on|in)\s+(?:this\s+|the\s+)?page|(?:open|show)\s+(?:the\s+)?find(?:\s+bar)?"
        r"|search\s+(?:on\s+)?(?:this|the)\s+page"
        r"|abr[ea]\s+(?:la\s+)?barra\s+de\s+b[uú]squeda|buscar\s+en\s+(?:la|esta)\s+p[aá]gina"
    ),
    "back": r"(?:go\s+)?back|go\s+back\s+a\s+page|(?:ir\s+)?atr[aá]s|vuelve\s+atr[aá]s|volver(?:\s+atr[aá]s)?|regresar",
    "forward": r"go\s+forward|(?:ir\s+)?adelante|avanzar",  # a bare "forward" could mean an email
    "reload": (
        r"(?:reload|refresh)(?:\s+(?:the|this)\s+page)?"
        r"|(?:recarga|recargar|actualiza|actualizar)(?:\s+(?:la|esta)\s+p[aá]gina)?"
    ),
    "new_tab": r"(?:open\s+)?(?:a\s+)?new\s+tab|(?:abr[ea]\s+)?(?:una\s+)?nueva\s+pesta[nñ]a",
    "reopen_tab": r"reopen\s+(?:the\s+)?(?:last\s+|closed\s+|last\s+closed\s+)?tab",
    "undo": r"undo(?:\s+(?:that|it|this))?|deshac(?:er|e)(?:\s+eso)?",
    "redo": r"redo(?:\s+(?:that|it|this))?|rehac(?:er|e)(?:\s+eso)?",
    "select_all": r"select\s+all(?:\s+text)?|selecciona(?:r)?\s+todo",
    "copy": r"copy(?:\s+(?:that|this|it|selection))?|copia(?:r)?(?:\s+eso)?",
    "reset_zoom": r"reset\s+zoom|actual\s+size|zoom\s+reset",
    "mute": r"(?:mute|unmute|toggle\s+mute)(?:\s+(?:the\s+)?(?:audio|sound|volume))?",
    "volume_up": r"(?:turn\s+)?volume\s+up|turn\s+up\s+(?:the\s+)?volume|louder|sub(?:e|ir)\s+(?:el\s+)?volumen",
    "volume_down": r"(?:turn\s+)?volume\s+down|turn\s+down\s+(?:the\s+)?volume|quieter|baj(?:a|ar)\s+(?:el\s+)?volumen",
    "show_desktop": r"show\s+(?:the\s+|my\s+)?desktop|minimize\s+all(?:\s+windows)?",
    "switch_window": r"(?:switch|next|previous)\s+window",
    "maximize_window": r"maximize(?:\s+(?:(?:this|the)\s+)?window)?",
    "minimize_window": r"minimize(?:\s+(?:(?:this|the)\s+)?window)?",
    "snap_left": r"snap(?:\s+(?:(?:this|the)\s+)?window)?\s+(?:to\s+(?:the\s+)?)?left",
    "snap_right": r"snap(?:\s+(?:(?:this|the)\s+)?window)?\s+(?:to\s+(?:the\s+)?)?right",
}
_SHORTCUT = re.compile("^(?:" + "|".join(f"(?P<{name}>{rx})" for name, rx in _SHORTCUT_PHRASES.items()) + ")$", re.I)
# These keys mean something else outside a browser: cmd+r is Run in Xcode and
# Reply in Mail, cmd+[ outdents in code editors, cmd+t opens the Fonts panel
# in Mail, cmd+f finds in the source, not on a page. They run locally only
# when the app input goes to is a known browser; anywhere else (or when the
# brain does not know the app) the phrase goes to the model. Undo is global.
BROWSER_ONLY = frozenset({"find", "back", "forward", "reload", "new_tab", "reopen_tab"})
WINDOWS_ONLY = frozenset({"show_desktop", "switch_window", "maximize_window", "minimize_window", "snap_left", "snap_right"})
# Browser app names as the clients report them (macOS localizedName, the
# Windows and Linux target's name), lowercased, without ".exe".
_BROWSER_NAMES = frozenset(
    {
        "chrome",
        "msedge",
        "edge",
        "arc",
        "orion",
        "zen",
        "zen browser",
        "duckduckgo",
        "librewolf",
        "tor browser",
        "mullvad browser",
        "waterfox",
        "floorp",
        "vivaldi",
        "sigmaos",
        "dia",
        "comet",
        "thorium",
        "yandex",
        "whale",
        "naver whale",
        "epiphany",
        "gnome web",
        "konqueror",
    }
)
# Families with channels and editions: "Google Chrome Canary", "Firefox
# Developer Edition", "Safari Technology Preview", "Microsoft Edge Beta".
_BROWSER_FAMILY = re.compile(
    r"^(?:google\s+chrome|chromium|microsoft\s+edge|mozilla\s+firefox|firefox|safari|brave(?:\s+browser)?|opera)"
    r"(?:\s.*)?$"
)


def is_browser(app: str | None) -> bool:
    """True when `app` (a reported or target app name) is a known web browser."""
    if not isinstance(app, str):
        return False
    name = re.sub(r"\.exe$", "", app.strip().lower()).strip()
    return name in _BROWSER_NAMES or bool(_BROWSER_FAMILY.match(name))


def _shortcut_keys(name: str, platform: str | None) -> tuple[str, ...]:
    mac = resolve_platform(platform) == "macos"
    mod = "cmd" if mac else "control"
    if name == "back":
        return ("cmd", "[") if mac else ("alt", "left")
    if name == "forward":
        return ("cmd", "]") if mac else ("alt", "right")
    if name == "reopen_tab":
        return (mod, "shift", "t")
    if name == "redo":
        return ("cmd", "shift", "z") if mac else ("control", "y")
    if name == "mute":
        return ("mute",)
    if name == "volume_up":
        return ("volumeup",)
    if name == "volume_down":
        return ("volumedown",)
    if name == "show_desktop":
        return ("win", "d")
    if name == "switch_window":
        return ("alt", "tab")
    if name == "maximize_window":
        return ("win", "up")
    if name == "minimize_window":
        return ("win", "down")
    if name == "snap_left":
        return ("win", "left")
    if name == "snap_right":
        return ("win", "right")
    key = {
        "find": "f",
        "reload": "r",
        "new_tab": "t",
        "undo": "z",
        "select_all": "a",
        "copy": "c",
        "reset_zoom": "0",
    }[name]
    return (mod, key)


_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more)"
    r"|((?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more))$",
    re.I,
)


class InstantError(ValueError):
    """A matched command that cannot run here; the message is for the user."""


@dataclass(frozen=True)
class Intent:
    kind: str  # open | scroll | press | click | type | repeat
    text: str = ""  # open: the name; type: the text
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    button: str = "left"
    count: int = 1
    scale: float = 1.0  # repeat: 1 = again, 0.5 = a little more
    pages: float = 0.0  # scroll: signed pages (down > 0); plan() turns it into pixels of the frame


# Echo (Windows): spoken Settings pages straight to their ms-settings: address
# (Windows shows the page in ~0.25 s; "display settings" was no app name, so it
# went to the cloud planner and took ~1.4 s). Reading a page changes nothing.
SETTINGS_PAGES = {
    "settings": "", "windows settings": "", "pc settings": "",
    "display": "display", "screen": "display", "monitor": "display", "resolution": "display",
    "screen resolution": "display", "brightness": "display", "night light": "nightlight",
    "display scale": "display", "screen scaling": "display", "scaling": "display",
    "sound": "sound", "audio": "sound", "volume": "sound", "speaker": "sound", "speakers": "sound",
    "sound output": "sound", "audio output": "sound",
    "microphone": "sound", "volume mixer": "apps-volume",
    "bluetooth": "bluetooth", "devices": "bluetooth", "bluetooth devices": "bluetooth",
    "printers": "printers", "printer": "printers", "mouse": "mousetouchpad", "touchpad": "devices-touchpad",
    "keyboard": "keyboard", "wifi": "network-wifi", "wi-fi": "network-wifi", "network": "network",
    "ethernet": "network-ethernet", "hotspot": "network-mobilehotspot", "mobile hotspot": "network-mobilehotspot",
    "internet": "network", "vpn": "network-vpn", "proxy": "network-proxy", "airplane mode": "network-airplanemode",
    "personalization": "personalization", "background": "personalization-background",
    "wallpaper": "personalization-background", "desktop background": "personalization-background",
    "colors": "colors", "color": "colors", "dark mode": "colors", "theme": "themes", "themes": "themes",
    "lock screen": "lockscreen", "taskbar": "taskbar", "start": "personalization-start",
    "start menu": "personalization-start", "fonts": "fonts",
    "apps": "appsfeatures", "installed apps": "appsfeatures", "apps and features": "appsfeatures",
    "default apps": "defaultapps", "default browser": "defaultapps", "startup": "startupapps", "startup apps": "startupapps",
    "accounts": "yourinfo", "account": "yourinfo", "your info": "yourinfo", "sign-in options": "signinoptions",
    "time": "dateandtime", "date and time": "dateandtime", "date & time": "dateandtime", "clock": "dateandtime",
    "time and language": "dateandtime", "language": "regionlanguage", "region": "regionformatting",
    "gaming": "gaming-gamebar", "game mode": "gaming-gamemode", "game bar": "gaming-gamebar",
    "accessibility": "easeofaccess", "ease of access": "easeofaccess", "narrator": "easeofaccess-narrator",
    "magnifier": "easeofaccess-magnifier", "text size": "easeofaccess-display",
    "privacy": "privacy", "security": "windowsdefender", "windows security": "windowsdefender",
    "camera": "privacy-webcam", "location": "privacy-location", "notifications": "notifications",
    "focus": "focus", "focus assist": "quiethours", "do not disturb": "notifications",
    "power": "powersleep", "sleep": "powersleep", "power and sleep": "powersleep", "battery": "batterysaver",
    "storage": "storagesense", "disk space": "storagesense", "multitasking": "multitasking",
    "clipboard": "clipboard", "about": "about", "system info": "about",
    "update": "windowsupdate", "updates": "windowsupdate", "windows update": "windowsupdate",
    "recovery": "recovery", "activation": "activation", "troubleshoot": "troubleshoot",
    "backup": "backup", "projecting": "project", "remote desktop": "remotedesktop",
}
_SETTINGS_NAME = re.compile(r"^(?:the\s+|my\s+)?(?P<page>.+?)(?:\s+(?:settings?|page|options|preferences))?$", re.I)


_SETTINGS_VERB = re.compile(
    r"(?:go\s+to|show(?:\s+me)?|take\s+me\s+to|pull\s+up|bring\s+up|get\s+me\s+to|open\s+up|jump\s+to)\s+(?P<name>.+)",
    re.I,
)

# Echo: safe read-only instant web navigation & searches (adapted from
# intent-first bypass routing in MiniSkydive / Opensky). Never matches
# requests that ask to answer/tell/play/click/buy/download/log in.
_KNOWN_SITES = {
    "youtube": "https://www.youtube.com",
    "wikipedia": "https://en.wikipedia.org",
    "google": "https://www.google.com",
    "google maps": "https://www.google.com/maps",
    "maps": "https://www.google.com/maps",
    "github": "https://github.com",
    "amazon": "https://www.amazon.com",
    "gmail": "https://mail.google.com",
    "google mail": "https://mail.google.com",
    "google drive": "https://drive.google.com",
    "drive": "https://drive.google.com",
    "google docs": "https://docs.google.com",
    "docs": "https://docs.google.com",
    "google sheets": "https://docs.google.com/spreadsheets",
    "sheets": "https://docs.google.com/spreadsheets",
    "google slides": "https://docs.google.com/presentation",
    "slides": "https://docs.google.com/presentation",
    "google calendar": "https://calendar.google.com",
    "calendar": "https://calendar.google.com",
    "reddit": "https://www.reddit.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "excalidraw": "https://excalidraw.com",
    "netflix": "https://www.netflix.com",
    "linkedin": "https://www.linkedin.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "notion": "https://www.notion.so",
    "figma": "https://www.figma.com",
    "linear": "https://linear.app",
    "twitch": "https://www.twitch.tv",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "outlook": "https://outlook.live.com",
    "vercel": "https://vercel.com",
    "huggingface": "https://huggingface.co",
    "hugging face": "https://huggingface.co",
}
_NON_SITE_SINGLE = frozenset({
    "settings", "desktop", "documents", "downloads", "pictures", "music", "videos",
    "home", "back", "forward", "top", "bottom", "start", "end", "sleep", "bed", "work",
})
_KNOWN_FOLDERS = {
    "desktop": "Desktop",
    "documents": "Documents",
    "downloads": "Downloads",
    "pictures": "Pictures",
    "music": "Music",
    "videos": "Videos",
}
_BROWSER_LEAD = r"(?:(?:in\s+(?:microsoft\s+)?(?:edge|chrome|firefox|brave|the\s+browser)[,\s]+)|(?:open\s+(?:microsoft\s+)?(?:edge|chrome|firefox|brave|the\s+browser)\s+and\s+))?"
_BROWSER_TAIL = r"(?:\s+in\s+(?:microsoft\s+)?(?:edge|chrome|firefox|brave|the\s+browser))?"
_NO_INSTANT_SEARCH = re.compile(
    r"\?|\b(?:tell\s+me|answer|explain|summarize|play|watch|click|open\s+the\s+first|download|"
    r"log\s*in|sign\s*in|password|buy|purchase|order|pay|checkout|email|send|message|post|comment|"
    r"highlight|point\s+to|read\s+me|how\s+(?:tall|much|many|old|far)|what\s+is|what's|who\s+is)\b",
    re.I,
)
_DONT_BUY = re.compile(r"[,\s]+(?:don'?t|do\s+not)\s+buy\s+anything$", re.I)
_WIKI_SEARCH = re.compile(
    rf"^{_BROWSER_LEAD}(?:(?:look\s+up|search(?:\s+for)?)\s+(?:the\s+)?(?P<q1>.+?)\s+on\s+wikipedia|"
    rf"search\s+wikipedia\s+for\s+(?:the\s+)?(?P<q2>.+?)){_BROWSER_TAIL}$",
    re.I,
)
_YOUTUBE_SEARCH = re.compile(
    rf"^{_BROWSER_LEAD}(?:search\s+youtube{_BROWSER_TAIL}\s+for\s+(?P<q1>.+?)|"
    rf"(?:look\s+up|search(?:\s+for)?)\s+(?P<q2>.+?)\s+on\s+youtube){_BROWSER_TAIL}$",
    re.I,
)
_WEATHER_SEARCH = re.compile(
    rf"^{_BROWSER_LEAD}(?:show(?:\s+me)?|open|check)\s+(?:the\s+)?weather\s+(?:in|for)\s+(?P<q>.+?){_BROWSER_TAIL}$",
    re.I,
)
_MAPS_DIR = re.compile(
    rf"^{_BROWSER_LEAD}(?:(?:open\s+)?google\s+maps{_BROWSER_TAIL}\s+and\s+)?(?:show(?:\s+me)?|get)\s+directions\s+from\s+(?P<a>.+?)\s+to\s+(?P<b>.+?)(?:\s+on\s+google\s+maps)?{_BROWSER_TAIL}$",
    re.I,
)
_AMAZON_SEARCH = re.compile(
    rf"^{_BROWSER_LEAD}search\s+amazon{_BROWSER_TAIL}\s+for\s+(?P<q>.+?)(?:[,\s]+(?:don'?t|do\s+not)\s+buy\s+anything)?{_BROWSER_TAIL}$",
    re.I,
)
_GOOGLE_SEARCH = re.compile(
    rf"^{_BROWSER_LEAD}(?:search\s+google{_BROWSER_TAIL}\s+for|google)\s+(?P<q>.+?){_BROWSER_TAIL}$",
    re.I,
)


def _instant_web_search(request: str) -> str | None:
    """Safe read-only search/directions URL when the request asks only to open results."""
    if len(request) > 200:
        return None
    clean = _DONT_BUY.sub("", request.rstrip(" .!").strip()).strip()
    if not clean or len(clean) > 140 or _NO_INSTANT_SEARCH.search(clean):
        return None
    if m := _WIKI_SEARCH.fullmatch(clean):
        q = (m["q1"] or m["q2"] or "").strip()
        if q and len(q) <= 80:
            return "https://en.wikipedia.org/w/index.php?search=" + quote_plus(q)
    if m := _YOUTUBE_SEARCH.fullmatch(clean):
        q = (m["q1"] or m["q2"] or "").strip()
        if q and len(q) <= 80:
            return "https://www.youtube.com/results?search_query=" + quote_plus(q)
    if m := _WEATHER_SEARCH.fullmatch(clean):
        q = m["q"].strip()
        if q and len(q) <= 60:
            return "https://www.google.com/search?q=weather+" + quote_plus(q)
    if m := _MAPS_DIR.fullmatch(clean):
        a, b = m["a"].strip(), m["b"].strip()
        if a and b and len(a) <= 50 and len(b) <= 50:
            return f"https://www.google.com/maps/dir/{url_quote(a, safe='')}/{url_quote(b, safe='')}"
    if m := _AMAZON_SEARCH.fullmatch(clean):
        q = m["q"].strip()
        if q and len(q) <= 80:
            return "https://www.amazon.com/s?k=" + quote_plus(q)
    if m := _GOOGLE_SEARCH.fullmatch(clean):
        q = m["q"].strip()
        if q and len(q) <= 80 and not re.search(r"\b(?:and\s+(?:then|click|open|tell|read|play))\b", q, re.I):
            return "https://www.google.com/search?q=" + quote_plus(q)
    return None


def settings_page(name: str) -> str | None:
    """`open "display settings"` -> "ms-settings:display"; None when `name` is no
    known Settings page. A bare page word ("sound") counts only with "settings"
    after it, so "open camera" still opens the Camera app."""
    low = " ".join(name.lower().split())
    said_settings = bool(re.search(r"\b(settings?|preferences)$", low)) or low.endswith(" options")
    m = _SETTINGS_NAME.match(low)
    page = m.group("page") if m else low
    # The Settings home opens as the app itself ("open settings" is already instant).
    if not said_settings or not SETTINGS_PAGES.get(page):
        return None
    return "ms-settings:" + SETTINGS_PAGES[page]


def _quoted(s: str) -> str | None:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'“":
        return s[1:-1]
    if len(s) >= 2 and s[0] == "“" and s[-1] == "”":
        return s[1:-1]
    return None


_MISHEARD = frozenset({"Bambu Studio"})  # speech recognition writes "bamboo studio"


def _desktop_app(name: str) -> str:
    """The program on this PC that these words name, or "" ("start the timer", "run the tests")."""
    from .live.winctl import known

    return known(name) if not re.search(r"\bfolders?\b", name, re.I) else ""


def match(
    text: str,
    *,
    last_scroll: tuple[float, int, int] | None = None,
    now: float | None = None,
    platform: str | None = None,
    app: str | None = None,
    web_search: bool = True,
) -> Intent | None:
    """The instant command `text` asks for, or None (send it to the model).

    `last_scroll` is (time, dx, dy) of the last scroll that ran in this
    session; "again" and "a little more" match only within 15 s of it.
    `platform` (session.create; None: the brain's own OS): zoom uses ctrl off macOS.
    `app` is the app input goes to (the target app, else the frontmost app
    the client reports; None: unknown). Find, back, forward, reload and new
    tab match only when it is a known browser (BROWSER_ONLY).
    """
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    # Do this before stripping sentence punctuation: a final dot or ! may
    # belong to the address. Keep multi-part requests on the planner path.
    request = _POLITE.sub("", text.strip())
    if please := _PLEASE_SUFFIX.search(request):
        request = request[: please.start()].rstrip().removesuffix(",")
    # Echo: "go to / show me / pull up the display settings": a Settings page, whatever the verb.
    if len(request) <= 120 and (m := _SETTINGS_VERB.fullmatch(request.rstrip(" .!"))):
        if (page := settings_page(m["name"])) is not None:
            return Intent("open", text=page)
        raw_name = m["name"].strip().lower()
        # Keep "show desktop" / "show the desktop" for the Win+D shortcut below.
        if not re.fullmatch(r"show\s+(?:the\s+)?desktop", request.rstrip(" .!"), re.I):
            target_low = re.sub(r"^(?:the|my)\s+", "", raw_name)
            target_low = re.sub(r"\s+folder$", "", target_low).strip()
            if target_low in _KNOWN_FOLDERS:
                return Intent("open", text=_KNOWN_FOLDERS[target_low])
    # Echo: read-only web searches & directions straight to their URL (no planner call).
    if web_search and (search_url := _instant_web_search(request)) is not None:
        return Intent("open", text=search_url)
    # Echo: "launch Spotify" is "open Spotify"; "go to youtube.com" or "go to github" opens the address.
    if m := re.fullmatch(r"(?:launch|(?:open|start|fire|boot)\s+up)\s+(.+)", request, re.I):
        request = "open " + m[1]
    elif (m := re.fullmatch(r"(?P<verb>start|run|open|go\s+to)\s+(?P<art>an?\s+|the\s+)?(?P<new>(?:new|another)\s+)?(?P<app>.+?)[.!]?", request, re.I)) and (
            named := _desktop_app(m["app"])) and not (m["verb"].lower().startswith("go") and m["app"].strip().lower() in (*_KNOWN_SITES, "settings")):
        window = re.search(r"\swindows?$", m["app"], re.I)
        if m["new"] and is_browser(named):
            return None  # `open` shows the browser that is there; a new window of it takes a key, so a look
        if m["new"] or window or m["verb"].lower() != "open" or (m["art"] or "").strip().lower() in ("a", "an") or named in _MISHEARD:
            request = "open " + named
    elif (m := re.fullmatch(r"(?:go|navigate)\s+to\s+(\S+\.[a-z]{2,}\S*?)[.!]?", request, re.I)) and instant_link(m[1]):
        return Intent("open", text=instant_link(m[1]))
    elif m := re.fullmatch(r"(?:go|navigate)\s+to\s+(?P<art>the\s+)?(?P<site>.+?)[.!]?", request, re.I):
        site_key = " ".join(m["site"].strip().lower().split())
        if site_key in _KNOWN_SITES:
            return Intent("open", text=_KNOWN_SITES[site_key])
        if (
            not m["art"]
            and re.fullmatch(r"[a-z0-9][a-z0-9-]{1,28}[a-z0-9]", site_key)
            and site_key not in _NON_SITE_SINGLE
            and site_key not in _KNOWN_FOLDERS
        ):
            return Intent("open", text=f"https://{site_key}.com")
    if match_open := re.fullmatch(r"open\s+(.+)", request, re.I):
        rest = match_open[1]
        quoted = _quoted(rest)
        if quoted is not None or not any(c.isspace() for c in rest):
            link = instant_link(quoted or rest)
            # A dictated sentence ends in a full stop: "Open Amazon.com."
            # Retry an unquoted bare name without one trailing period, and
            # keep the result only when it is an https link to a host with a
            # real TLD. Quoted addresses and anything with a path, query or
            # fragment keep the period, which may belong to the address.
            # App names win: "Notes." and "Safari.app." are no host, so they
            # stay app names below. The retry runs before accepting a
            # scheme-like reading ("example.org:8443." reads as a scheme).
            if (
                quoted is None
                and rest.endswith(".")
                and not any(c in rest for c in "/#?")
                and (link is None or not link.startswith("https://"))
            ):
                retry = instant_link(rest[:-1])
                if retry is not None and retry.startswith("https://"):
                    link = retry
            if link:
                return Intent("open", text=link)
    s = request.replace("’", "'").rstrip(" .!").strip()
    if not s:
        return None
    low = s.lower()
    # Split the verb on any whitespace run, not just a literal space: pasted
    # or dictated text may carry a tab or nonbreaking space after the verb
    # ("press\tcmd+t"), which must not send the command to the model (#422).
    verb_match = re.match(r"^(\S+)(?:\s+(.*))?$", s, re.S)
    if verb_match is None:
        return None
    verb = verb_match.group(1).lower()
    rest = (verb_match.group(2) or "").strip()

    # Quoted words are text to act on, never a shortcut ("search 'undo'").
    if len(low) <= 80 and not any(q in s for q in "\"'“”‘«»"):
        # Dictation and some keyboards send decomposed accents ("atra" plus a
        # combining acute), which the phrases below never match. Normalise
        # only this copy: the text that gets typed must stay as it was sent.
        m = _SHORTCUT.match(unicodedata.normalize("NFC", low).lstrip("¡¿").strip())
        if m and m.lastgroup:
            if m.lastgroup in BROWSER_ONLY and not is_browser(app):
                # Not here, and not as anything else either: "open the find
                # bar" must not become `open "find bar"`.
                return None
            if m.lastgroup in WINDOWS_ONLY and resolve_platform(platform) != "windows":
                return None
            return Intent("press", keys=_shortcut_keys(m.lastgroup, platform))

    if verb == "type" and rest:
        q = _quoted(rest)
        if q is not None:
            body = q
        else:
            # Unquoted: literal text only when it does not read like a task
            # ("type a reply to Anna" goes to the model; quote it to type it).
            body = rest
            if _ARTICLE.match(body) or _TASKY.search(body):
                return None
        if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
            return None
        return Intent("type", text=body)

    if verb == "open" and rest:
        name = re.sub(r"^(the|my)\s+", "", rest, flags=re.I).strip()
        name = re.sub(r"\s(app|application|program)$", "", name, flags=re.I).strip()
        name = re.sub(r"\sfolder$", "", name, flags=re.I).strip()
        if (
            not name
            or len(name) > MAX_OPEN_CHARS
            or len(name.split()) > 4
            or not _OPEN_NAME.match(name)
            or _ARTICLE.match(name)
            or _TASKY.search(name)
            or name.lower() in {"tab", "window", "it", "this", "that", "up", "a new tab", "new tab"}
        ):
            return None
        if (page := settings_page(name)) is not None:
            return Intent("open", text=page)
        return Intent("open", text=name)

    m = _SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        notches = DEFAULT_NOTCHES
        if m.group(2):
            notches = int(m.group(2))
            if not 1 <= notches <= MAX_NOTCHES:
                return None
        elif m.group(3):
            word = m.group(3)
            notches = 8 if "lot" in word else DEFAULT_NOTCHES if word == "more" else 1
        return Intent("scroll", dy=sign * notches * NOTCH_PX)

    m = _PAGE_SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        if m.group(2):
            return Intent("scroll", pages=sign * 0.5)
        n = _NUM.get(m.group(3)) or int(m.group(3))
        if not 1 <= n <= MAX_PAGES:
            return None
        return Intent("scroll", pages=float(sign * n))

    m = _PAGE_KEY.match(low)
    if m:
        return Intent("scroll", pages=1.0 if m.group(1) == "down" else -1.0)

    if _ANOTHER_PAGE.match(low):
        if last_scroll is not None and now is not None:
            t, dx, dy = last_scroll
            if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
                return Intent("repeat", dx=dx, dy=dy)
        if low.startswith("another") and "page" not in low and "screen" not in low:
            return None  # a bare "another" means nothing without a scroll just before
        return Intent("scroll", pages=1.0)

    m = _TAB.match(low)
    if m:
        keys = ("control", "tab") if m.group(1) == "next" else ("control", "shift", "tab")
        return Intent("press", keys=keys)

    m = _ZOOM.match(low)
    if m:
        shortcut = "cmd" if resolve_platform(platform) == "macos" else "control"  # ctrl on Windows and Linux
        return Intent("press", keys=(shortcut, "=") if m.group(1) == "in" else (shortcut, "-"))

    if verb == "press" and rest:
        chord = re.sub(r"^(the\s+)", "", rest, flags=re.I)
        chord = re.sub(r"\s(key|keys)$", "", chord, flags=re.I).strip()
        words = chord.replace("+", " ").split()
        if not words or len(words) > 5:
            return None
        keys = parse_combo("+".join(words))
        if keys is None:
            return None
        return Intent("press", keys=tuple(keys))

    m = _CLICK.match(low)
    if m:
        modifier = m.group(1)
        if modifier == "double":
            return Intent("click", count=2)
        if modifier == "right":
            return Intent("click", button="right")
        return Intent("click")

    m = _REPEAT.match(low)
    if m and last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=0.5 if m.group(2) else 1.0)
    return None


_PREOPEN_WIKI_TOPIC = re.compile(
    r"^(?:what\s+is\s+(?:the\s+)?(?:population|capital|height|area|gdp|age|size|currency|leader|president|mayor|ceo|founder|distance|length|depth|weight|speed)\s+of\s+(?:the\s+)?(?P<t1>[^?.!]{2,60})"
    r"|how\s+(?:tall|high|old|big|large|long|far|deep|heavy|many\s+people\s+(?:live\s+in|are\s+in))\s+(?:is|are)\s+(?:the\s+)?(?P<t2>[^?.!]{2,60})"
    r"|who\s+(?:is|was)\s+(?:the\s+)?(?P<t3>[^?.!]{2,60})"
    r"|when\s+(?:was|did)\s+(?:the\s+)?(?P<t4>[^?.!]{2,60})\s+(?:built|founded|born|created|invented|opened|established|started)"
    r")[?.!]?\s*(?:please\s+)?(?:look\s+it\s+up|search(?:\s+for\s+it)?|find\s+(?:it|out)|check)\s+on\s+wikipedia(?:\s+and\s+tell\s+me)?[.!]*$",
    re.I,
)
_PREOPEN_CURRENCY = re.compile(
    r"^(?:how\s+much\s+is|what\s+is|convert)\s+(?P<q>\d[\d.,]*\s+[a-z][a-z\s]{1,25}\s+(?:in|to)\s+[a-z][a-z\s]{1,25}?)"
    r"(?:\s+(?:right\s+now|today|currently))?[?.!]?(?:\s*(?:please\s+)?(?:and\s+)?tell\s+me)?[.!]*$",
    re.I,
)
_PREOPEN_WEATHER_TELL = re.compile(
    r"^(?:what(?:'s|\s+is)\s+the\s+weather\s+(?:like\s+)?(?:in|for)\s+(?P<q>[^?.!]{2,50}?)"
    r"(?:\s+(?:right\s+now|today))?)[?.!]?(?:\s*(?:please\s+)?(?:and\s+)?tell\s+me)?[.!]*$",
    re.I,
)


def preopen_url(request: str) -> str | None:
    """Read-only URL to speculatively open BEFORE step 1 for factual web-lookup
    questions ('What is the population of Madrid? Look it up on Wikipedia and tell me'),
    cutting an entire planner round trip + stale-window AX read."""
    if not isinstance(request, str) or "\n" in request or len(request) > 220:
        return None
    s = _POLITE.sub("", request.strip()).strip()
    if not s:
        return None
    if m := _PREOPEN_WIKI_TOPIC.fullmatch(s):
        topic = (m["t1"] or m["t2"] or m["t3"] or m["t4"] or "").strip(" ?!.")
        if topic and len(topic) <= 60:
            # Clean title-cased Wikipedia slug for simple proper nouns (e.g. "Madrid", "Eiffel Tower")
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 '-]{0,48}", topic) and len(topic.split()) <= 4:
                slug = "_".join(w[0].upper() + w[1:] if w else "" for w in topic.split())
                return "https://en.wikipedia.org/wiki/" + url_quote(slug, safe="_-()")
            return "https://en.wikipedia.org/w/index.php?search=" + quote_plus(topic)
    if m := _PREOPEN_CURRENCY.fullmatch(s):
        q = " ".join(m["q"].split())
        if q and len(q) <= 80:
            return "https://www.google.com/search?q=" + quote_plus(q)
    if m := _PREOPEN_WEATHER_TELL.fullmatch(s):
        q = " ".join(m["q"].split())
        if q and len(q) <= 60:
            return "https://www.google.com/search?q=weather+" + quote_plus(q)
    return None


def preopen_start(request: str, *, web_search: bool = True) -> tuple[str, bool] | None:
    """Safe read-only target to speculatively `open "..."` BEFORE planner step 1.

    Returns `(open_target, is_lookup)` where `is_lookup=True` means a single-shot
    read-only factual web question (eligible for `thinking="off"` on step 1) and
    `is_lookup=False` means an app/workspace/URL launch that still runs normal
    multi-step planning once the window settles.
    """
    if not isinstance(request, str) or "\n" in request or len(request) > 360:
        return None
    if web_search and (url := preopen_url(request)):
        return url, True
    s = _POLITE.sub("", request.strip()).strip()
    if not s:
        return None
    # Never pre-open for teach/guide/draw requests ("Show me where...").
    if re.match(r"^(?:show\s+me\s+where|how\s+do\s+i|where\s+is|highlight|point\s+to)\b", s, re.I):
        return None
    # "Open the folder Documents\...\proj in Visual Studio Code, ..."
    if m := _PREOPEN_VSCODE_FOLDER.match(s):
        folder = m["folder"].strip(" ,.;\"'")
        if folder and ".." not in folder and len(folder) <= 140:
            return f"{folder} in Visual Studio Code", False
    # "Open https://... in Microsoft Edge, ..." (only explicit https URLs, never localhost/login)
    if web_search and (m := _PREOPEN_EXPLICIT_URL.match(s)):
        url = m["url"].rstrip(".,;)")
        if (
            url.lower().startswith("https://")
            and "127.0.0.1" not in url
            and "localhost" not in url.lower()
            and not re.search(r"\b(?:log\s*in|sign\s*in|password)\b", s, re.I)
            and link_error(url) is None
        ):
            return url, False
    # "Open OBS Studio, ..."
    if m := _PREOPEN_KNOWN_APP.match(s):
        app = m["app"].strip()
        if app.lower() in ("obs studio", "obs"):
            return "OBS Studio", False
    # "Make a zip file of the <name> folder in my Documents"
    if m := _PREOPEN_ZIP_FOLDER.fullmatch(s):
        where = _KNOWN_FOLDERS.get(m["where"].lower())
        if where:
            return where, False
    return None


_PREOPEN_VSCODE_FOLDER = re.compile(
    r"^open\s+(?:the\s+)?folder\s+(?P<folder>(?:Documents|Desktop|Downloads|Pictures|Music|Videos)\\[^,.;?!\n]+?)\s+"
    r"in\s+(?:visual\s+studio\s+code|vs\s*code)\b",
    re.I,
)
_PREOPEN_EXPLICIT_URL = re.compile(
    r"^open\s+(?P<url>https://[^\s,]+)(?:\s+in\s+(?:microsoft\s+)?(?:edge|chrome|firefox|brave|the\s+browser))?[,.\s]",
    re.I,
)
_PREOPEN_KNOWN_APP = re.compile(
    r"^open\s+(?P<app>obs\s+studio|obs)\s*(?:,|and\b)",
    re.I,
)
_PREOPEN_ZIP_FOLDER = re.compile(
    r"^(?:make\s+a\s+zip(?:\s+file)?\s+of|zip|compress)\s+(?:the\s+)?[^,.;?!\n]{1,60}?\s+"
    r"in\s+(?:my\s+|the\s+)?(?P<where>desktop|documents|downloads|pictures|music|videos)(?:\s+folder)?[.!]*$",
    re.I,
)


_INSTANT_CALC_PCT = re.compile(
    r"^(?:(?:use|open)\s+(?:the\s+)?calculator(?:\s+app)?\s+to\s+(?:work\s+out|calculate|compute|find|solve)|"
    r"(?:calculate|compute|work\s+out))\s+(?P<a>\d+(?:\.\d+)?)\s*(?:%|percent)\s+of\s+(?P<b>\d+(?:\.\d+)?)"
    r"(?:\s+(?:in|with|using)\s+(?:the\s+)?calculator(?:\s+app)?)?[.!?]*$",
    re.I,
)
_INSTANT_CALC_EXPR = re.compile(
    r"^(?:use|open)\s+(?:the\s+)?calculator(?:\s+app)?\s+to\s+(?:work\s+out|calculate|compute|find|solve)\s+"
    r"(?P<expr>\d[\d.+\-*/%() ]{0,40}\d%?)[.!?]*$",
    re.I,
)
_INSTANT_NEW_FOLDER = re.compile(
    r"^(?:create|make)\s+(?:a\s+)?(?:new\s+)?folder\s+(?:on|in)\s+(?:my\s+|the\s+)?"
    r"(?P<where>desktop|documents|downloads|pictures|music|videos)(?:\s+folder)?\s+"
    r"(?:called|named)\s+[\"']?(?P<name>[\w .-]{1,50})[\"']?[.!]*$",
    re.I,
)
_INSTANT_NEW_FOLDER_REV = re.compile(
    r"^(?:on|in)\s+(?:my\s+|the\s+)?"
    r"(?P<where>desktop|documents|downloads|pictures|music|videos)(?:\s+folder)?[,\s]+"
    r"(?:create|make)\s+(?:a\s+)?(?:new\s+)?folder\s+(?:called|named)\s+[\"']?(?P<name>[\w .-]{1,50})[\"']?[.!]*$",
    re.I,
)
_INSTANT_YT_PLAY = re.compile(
    r"^(?:open\s+youtube\s+and\s+)?play\s+(?:a\s+|some\s+)?(?P<q>[^,.!?]{2,70}?)\s+on\s+youtube[.!]*$",
    re.I,
)
_INSTANT_RENAME = re.compile(
    r"^in\s+(?:my\s+|the\s+)?(?P<folder>(?:Documents|Desktop|Downloads|Pictures|Music|Videos)(?:\\[^,.;?!\n]+)?)[,\s]+"
    r"rename\s+(?:the\s+(?:file|folder)\s+)?[\"']?(?P<old>[^,\"'\\/:*?<>|\n]{1,80}?)[\"']?\s+to\s+"
    r"[\"']?(?P<new>[^,\"'\\/:*?<>|\n]{1,80}?)[\"']?[.!]*$",
    re.I,
)


_CLICK_LEAD = (r"(?:(?:left[\s-]+)?click|press|select|choose|pick|hit|tap|go\s+to|open|haz\s+clic|pulsa|selecciona|elige|dale|abre)"
               r"(?:\s+(?:on|en|a))?\s+(?:the\s+|el\s+|la\s+|al\s+)?")
_CLICK_NAMED = re.compile(r"^" + _CLICK_LEAD + r"(?P<way>.{2,90})$", re.I)
_CLICK_NEXT = re.compile(r"\s*(?:>|→|»|,?\s+(?:and\s+)?then|,?\s+y\s+luego|,)\s*(?:" + _CLICK_LEAD + r")?", re.I)
_CLICK_KIND = re.compile(r"\s+(?:button|option|menu|tab|link|item)$|^(?:bot[oó]n|opci[oó]n|men[uú]|pesta[nñ]a)\s+(?:de\s+)?", re.I)


def click_names(request: str) -> list[str] | None:
    """ "click Export", "click File, then Save As", "File > Export > PNG": the names to click, in
    order. The caller runs them only when the first one is really on screen under that name."""
    if not isinstance(request, str) or "\n" in request or len(request) > 110:
        return None
    s = _POLITE.sub("", request.strip()).strip(" .!")
    if please := _PLEASE_SUFFIX.search(s):
        s = s[: please.start()].rstrip(" ,")
    m = _CLICK_NAMED.match(s)
    if m is None and " > " not in s:
        return None
    names = [_CLICK_KIND.sub("", n.strip(" \"'“”")).strip(" \"'“”") for n in _CLICK_NEXT.split(m["way"] if m else s)]
    if not 1 <= len(names) <= 4 or any(not n or len(n) > 40 or len(n.split()) > 5 or '"' in n for n in names):
        return None
    return names


def same_name(a: str, b: str) -> bool:
    """ "save as" is "Save As...\tCtrl+Shift+S"; "export" is not "Export As"."""
    def bare(t):
        t = re.sub(r"\s+(?:(?:ctrl|alt|shift|win|may[uú]s)\s*\+\s*)+\S+$", "", t.strip(), flags=re.I)
        return " ".join(re.sub(r"[^\w+&%/ -]", " ", t.replace("&", "").lower()).split())
    return bool(bare(a)) and bare(a) == bare(b)


def instant_plan_lines(request: str, *, web_search: bool = True) -> list[str] | None:
    """Safe, reversible, deterministic multi-line plans that execute directly
    through _run_plan_lines (same safety gates) with zero planner LLM calls."""
    if not isinstance(request, str) or "\n" in request or len(request) > 180:
        return None
    s = _POLITE.sub("", request.strip()).strip()
    if please := _PLEASE_SUFFIX.search(s):
        s = s[: please.start()].rstrip().removesuffix(",")
    if not s:
        return None
    # "Open Notepad and Calculator": every one a program known by name, else the planner reads it.
    if (m := re.fullmatch(r"(?:open|launch|start|run)\s+(?:up\s+)?(.+?)[.!]?", s, re.I)) and len(
            names := [n for n in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+(?:open\s+|launch\s+|start\s+)?", m[1], flags=re.I) if n]) in (2, 3, 4):
        apps = [_desktop_app(n) for n in names]
        if all(apps):
            return ["open " + quote(a) for a in apps]
    if m := _INSTANT_CALC_PCT.fullmatch(s):
        expr = f"{m['b']}*{m['a']}%"
        return ['open "Calculator"', "type " + quote(expr), "press enter"]
    if m := _INSTANT_CALC_EXPR.fullmatch(s):
        expr = m["expr"].replace(" ", "")
        return ['open "Calculator"', "type " + quote(expr), "press enter"]
    for rx in (_INSTANT_NEW_FOLDER, _INSTANT_NEW_FOLDER_REV):
        if m := rx.fullmatch(s):
            where = _KNOWN_FOLDERS.get(m["where"].lower())
            name = m["name"].strip(" .")
            if where and name and ".." not in name and not re.search(r"\b(?:with|and|then|inside|containing)\b", name, re.I):
                # Echo's file tool makes it exactly (live/files.py); then it shows the folder.
                return ["file.mkdir " + quote(where + "\\" + name), "open " + quote(where)]
    if m := _INSTANT_RENAME.fullmatch(s):
        folder = m["folder"].strip(" .")
        old_name = m["old"].strip()
        new_name = m["new"].strip()
        if (
            folder
            and old_name
            and new_name
            and old_name.lower() != new_name.lower()
            and ".." not in folder
            and not re.search(r"\b(?:and\s+then|then|undo|ctrl\+z)\b", new_name, re.I)
            and not re.search(r"\b(?:and\s+then|then|undo|ctrl\+z)\b", old_name, re.I)
        ):
            return [
                "open " + quote(folder),
                'click @"' + old_name + '"',
                "press f2",
                "type " + quote(new_name),
                "press enter",
            ]
    if web_search and (m := _INSTANT_YT_PLAY.fullmatch(s)):
        q = m["q"].strip()
        if q and not re.search(r"\b(?:and\s+(?:then|click|open|close|tell))\b", q, re.I):
            return ["open " + quote("https://www.youtube.com/results?search_query=" + quote_plus(q))]
    # "open a new tab in my Edge window" / "open a new tab in Chrome":
    # focus the existing browser window (never spawn a second window) and press ctrl+t ONCE.
    if m := re.fullmatch(
        r"(?:open|create)\s+(?:a\s+)?new\s+tab\s+in\s+(?:my\s+|the\s+)?(?P<br>(?:microsoft\s+)?edge|(?:google\s+)?chrome|firefox|brave|opera|vivaldi|arc)(?:\s+window)?",
        s,
        re.I,
    ):
        br_low = m["br"].strip().lower()
        br_map = {
            "edge": "Edge", "microsoft edge": "Edge",
            "chrome": "Google Chrome", "google chrome": "Google Chrome",
            "firefox": "Firefox", "brave": "Brave", "opera": "Opera",
            "vivaldi": "Vivaldi", "arc": "Arc",
        }
        br_name = br_map.get(br_low, m["br"].strip())
        return ["open " + quote(br_name), "press ctrl+t"]
    return None


def _scaled(v: int, k: float) -> int:
    """`v` times `k`, at least one 40 px line, same direction."""
    if not v:
        return 0
    return int(math.copysign(max(40, round(abs(v) * k)), v))


def plan(intent: Intent, width: int, height: int, pointer: tuple[int, int] | None = None) -> list[str]:
    """Command lines for `intent` on a frame of `width` x `height` pixels.

    `pointer` is the user's pointer in that frame's pixels, or None when it
    is unknown or outside the frame. Scrolls land at the pointer when known
    (the pointer then does not jump), else at the frame centre. A click
    needs the pointer.
    """
    if width <= 0 or height <= 0:
        raise InstantError("no screen frame yet")
    if pointer is not None and not (0 <= pointer[0] < width and 0 <= pointer[1] < height):
        pointer = None
    x, y = pointer if pointer is not None else (width // 2, height // 2)
    k = intent.kind
    if k == "scroll":
        dy = intent.dy
        if intent.pages:
            dy = int(math.copysign(max(NOTCH_PX, round(abs(intent.pages) * height * PAGE_FRACTION)), intent.pages))
        return [f"scroll {x} {y} {intent.dx} {dy}"]
    if k == "repeat":
        return [f"scroll {x} {y} {_scaled(intent.dx, intent.scale)} {_scaled(intent.dy, intent.scale)}"]
    if k == "press":
        return ["press " + "+".join(intent.keys)]
    if k == "type":
        return ["type " + quote(intent.text)]
    if k == "open":
        if error := link_error(intent.text):
            raise InstantError(error)
        if len(intent.text) > MAX_LINK_CHARS:
            raise InstantError(f"open address exceeds {MAX_LINK_CHARS} characters")
        return ["open " + quote(intent.text)]
    if k == "click":
        if pointer is None:
            raise InstantError(
                "Point at what to click, then hold the talk keys and say “click”: "
                "the pointer is not over the screen Freefall sees."
            )
        if intent.count == 2:
            return [f"double {x} {y}"]
        return [f"click {x} {y}" + (" right" if intent.button == "right" else "")]
    raise InstantError(f"unknown instant command {k!r}")


def pointer_in_frame(gx: float, gy: float, frame, displays: dict) -> tuple[int, int] | None:
    """Global Quartz point -> pixels of `frame`, or None when outside it.

    A cropped frame (target-app capture) carries `region` [x, y, w, h] in
    global points; a whole-display frame maps through its display's origin
    and size from `session.create`.
    """
    if not (isinstance(gx, (int, float)) and isinstance(gy, (int, float)) and math.isfinite(gx) and math.isfinite(gy)):
        return None
    region = frame.meta.get("region")
    if isinstance(region, list) and len(region) == 4 and all(isinstance(v, (int, float)) for v in region):
        ox, oy, w_pt, h_pt = region
    else:
        d = displays.get(frame.meta.get("display"))
        if not d:
            return None
        try:
            ox, oy = float(d["origin"][0]), float(d["origin"][1])
            w_pt, h_pt = float(d["width_pt"]), float(d["height_pt"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    if not (w_pt > 0 and h_pt > 0):
        return None
    lx, ly = gx - ox, gy - oy
    if not (0 <= lx < w_pt and 0 <= ly < h_pt):
        return None
    return int(lx * frame.width / w_pt), int(ly * frame.height / h_pt)
