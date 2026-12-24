"""Typing certainty & box-focus verification for Echo.

Solves two failure modes around typing text into boxes:
1. False-positive typing: Echo hearing a spoken instruction meant for Echo or an
   app ("Can you switch into turbo mode, Echo?", "Open Paint") and typing those
   words into whatever chat/editor box happened to be focused on screen.
2. Missed-box typing: Echo trying to `type "..."` when focus is on a button,
   pane, or window frame instead of clicking the target text box first, or
   failing to parse direct "type <X> into <box>" requests cleanly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Programs Echo must never type into unless the user explicitly named that app
# and asked to type or click inside it.
PROTECTED_FRONT_APPS = frozenset({"claude", "echo", "antigravity"})

# Accessibility roles that are known NOT to accept typed text directly.
NON_TEXT_FOCUS_ROLES = frozenset({
    "button",
    "checkbox",
    "radio",
    "radiobutton",
    "menuitem",
    "menubar",
    "listitem",
    "tab",
    "tabitem",
    "toolbar",
    "statusbar",
    "scrollbar",
    "slider",
    "progressbar",
    "image",
    "titlebar",
    "tooltip",
})

EDITABLE_FOCUS_ROLES = frozenset({
    "field",
    "text",
    "edit",
    "document",
    "combobox",
    "searchbox",
    "textbox",
    "textarea",
})

# Strip polite spoken wrappers ("Hey Echo, can you please ... for me, Echo?")
_POLITE_PREFIX = re.compile(
    r"^(?:(?:hey|hi|ok|okay|yo)\s+echo[,.!\s]+|(?:echo)[,.!\s]+)?"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+|go\s+ahead\s+and\s+|i\s+(?:want|need)\s+you\s+to\s+)?"
    r"(?:put\s+yourself\s+(?:in|into)\s+|set\s+yourself\s+(?:to|in|into)\s+|get\s+(?:yourself\s+)?into\s+(?:the\s+)?setting\s+(?:for\s+)?)?",
    re.I,
)
_POLITE_SUFFIX = re.compile(
    r"(?:[,\s]+(?:for\s+me|right\s+now|please|echo|thanks|thank\s+you))+[.!?]*$",
    re.I,
)

# Words indicating the user genuinely wants characters entered/typed/searched/edited.
_WANTS_TYPING_RE = re.compile(
    r"\b(?:type|write|edit|enter|input|fill(?:\s+in|\s+out)?|put|paste|insert|search(?:\s+for)?|look\s+up|google|"
    r"find|rename|name\s+it|call\s+it|save(?:\s+as)?|calculate|compute|add\s+(?:a\s+)?(?:line|note|item|row|task|text)|"
    r"reply|message|email|send|draft|compose|log\s*in|sign\s*in|code|script|formula|replace|"
    r"work\s+out|escribe|escribir|edita|editar|pon|rellena|busca|renombra|calcula)\b"
    r"|\d+\s*(?:[+\-*/%]|(?:times|plus|minus|over|x|divided\s+by|multiplied\s+by)\b)\s*\d+",
    re.I,
)

# Meta-commands addressed to Echo that must never be typed verbatim as text.
_META_ECHO_RE = re.compile(
    r"\b(?:(?:turbo|balanced|careful|hands[- ]?off|advisor|read[- ]?only|private|offline|background|budget)\s+mode|"
    r"switch\s+(?:into|to)\s+\w+\s+mode|tidy\s+up|clean\s+up|run\s+curator|stop\s+listening|hide\s+yourself|show\s+yourself)\b",
    re.I,
)

# Explicit "type <text> in/into <box>" pattern.
_BOX_TYPE_RE = re.compile(
    r"^(?:(?:hey|ok|okay)\s+echo[,\s]+)?(?:please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:type|write|enter|put|input|fill\s+in)\s+"
    r"(?:\"(?P<dq>[^\"]+)\"|'(?P<sq>[^']+)'|(?P<bare>.+?))\s+"
    r"(?:in|into|inside|on)\s+(?:the\s+)?(?P<box>[A-Za-z0-9 _./-]{2,50}?)"
    r"(?:\s+(?:box|field|input|bar|area|cell))?"
    r"(?P<submit>\s+and\s+(?:press\s+enter|hit\s+enter|submit|search))?[.!?]*$",
    re.I,
)

# Planner shorthand: `type @"Search box" "hello world"`
_PLAN_TYPE_AT_RE = re.compile(
    r'^\s*type\s+@(?:"([^"]+)"|\'([^\']+)\')\s+"((?:[^"\\]|\\.)*)"\s*$',
    re.I,
)


@dataclass(frozen=True)
class BoxTypeIntent:
    text: str
    box: str
    submit: bool = False


def unwrap_conversational(text: str) -> str:
    """Strip polite conversational wrappers so spoken self-commands match reliably."""
    s = " ".join((text or "").strip().split())
    if not s:
        return ""
    s = _POLITE_PREFIX.sub("", s).strip()
    s = _POLITE_SUFFIX.sub("", s).strip()
    return s.strip(" .!?,")


def parse_box_type(goal: str) -> BoxTypeIntent | None:
    """Parse explicit 'type <X> into the <Y> box [and press enter]' requests."""
    s = " ".join((goal or "").strip().split())
    if not s or len(s) > 300:
        return None
    m = _BOX_TYPE_RE.match(s)
    if not m:
        return None
    body = (m.group("dq") or m.group("sq") or m.group("bare") or "").strip()
    box = (m.group("box") or "").strip()
    if not body or not box or _META_ECHO_RE.search(body):
        return None
    # Avoid swallowing generative or multi-step tasks like "write a python script in VS Code and run it"
    if re.search(r"\b(?:and|then)\b", box, re.I):
        return None
    if m.group("bare"):
        if re.match(r"^(?:an?|some|my)\s+\w+", body, re.I):
            return None
        if re.search(r"\b(?:and|then|script|program|essay|email|reply|message|code|story)\b", body, re.I):
            return None
    return BoxTypeIntent(text=body, box=box, submit=bool(m.group("submit")))


def expand_type_at_line(line: str) -> list[str] | None:
    """Expand `type @"Box" "text"` into `['click @"Box"', 'type "text"']`."""
    m = _PLAN_TYPE_AT_RE.match(line or "")
    if not m:
        return None
    target = (m.group(1) or m.group(2) or "").strip()
    body = m.group(3)
    if not target:
        return None
    return [f'click @"{target}"', f'type "{body}"']


def user_wants_typing(goal: str) -> bool:
    """True if the user's request plausibly asks for text or numbers to be typed."""
    s = (goal or "").strip()
    if not s:
        return False
    if '"' in s or "'" in s:
        return True
    return bool(_WANTS_TYPING_RE.search(s))


def is_echoing_meta_command(typed_text: str, goal: str) -> bool:
    """True when the planner tries to type an Echo self-command verbatim into a window."""
    t = " ".join((typed_text or "").strip().lower().split())
    g = " ".join((goal or "").strip().lower().split())
    if not t:
        return False
    # If the user literally quoted those exact words ("type 'turbo mode'"), allow it.
    if f'"{t}"' in g or f"'{t}'" in g or g.startswith(("type ", "write ", "enter ")):
        return False
    if _META_ECHO_RE.search(t):
        return True
    # Catch planner dumping almost the entire user goal into an input box when the user never asked to type/search.
    if len(t) >= 10 and not user_wants_typing(goal):
        t_words = set(re.findall(r"[a-z0-9]{3,}", t))
        g_words = set(re.findall(r"[a-z0-9]{3,}", g)) - {"hey", "echo", "can", "could", "you", "please"}
        if g_words and len(t_words & g_words) / max(1, len(g_words)) >= 0.65:
            return True
    return False


def check_type_allowed(
    typed_text: str,
    goal: str,
    *,
    box_targeted_in_task: bool,
    ax_focus: dict | None = None,
    front_program: str = "",
) -> str | None:
    """Return None when `type` is safe and intended, or a clear refusal reason for the planner."""
    prog = re.sub(r"(?i)\.exe$", "", (front_program or "").strip()).lower()
    g_low = (goal or "").lower()
    if prog in PROTECTED_FRONT_APPS and prog not in g_low:
        return (
            f'type refused: {prog} is in front and the user did not ask to type in {prog}. '
            'Open the target app first (open "App") or click the intended input box.'
        )
    if is_echoing_meta_command(typed_text, goal):
        return (
            "type refused: those words are the user's instruction to Echo, not text they asked to type into a box. "
            "Perform the requested action or setting instead of typing the command."
        )
    # Without the user's words there is nothing to judge: the lines above and the checks after this still hold.
    if goal.strip() and not box_targeted_in_task and not user_wants_typing(goal):
        return (
            "type refused: no input box was clicked or opened in this task and the user did not ask to type here. "
            'Click the target box first (click @"<field name>") if typing is genuinely needed.'
        )
    if isinstance(ax_focus, dict):
        role = str(ax_focus.get("role") or "").strip().lower()
        if role in NON_TEXT_FOCUS_ROLES:
            return (
                f'type refused: keyboard focus is currently on a {role}, not an editable text box. '
                'Click the text box first (click @"<box name>") before typing.'
            )
    return None
