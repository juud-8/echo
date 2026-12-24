"""Speculative early-start: start planning and running reversible steps while
the user is still talking, hold irreversible steps until the final transcript
confirms, and roll back cleanly if the final intent differs.

Design adapted from open-source real-time GUI agent patterns:
- Partial-ASR instant prep, early-safe verbs, duplicate suppression and
  deferred irreversible execution: MiG-NJU/MiniSkydive (`agent/runtime.py`).
- Sentence/clause boundary early dispatch: Steelman-Labs/open-skydive (`agent/task.py`).
- Generation-gated speculative execution and final commit verification:
  saadkamal/opensky (`app/realtime.js`).
- Fast-path routing and cancel on stop/revision:
  sgl-project/sglang-omni (`examples/sglive/gateway/router.py`).
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import instant
from .act.keys import parse_combo
from .audio.utterance import clean_transcript, is_stop
from .commands import Command, VERB_ALIASES, parse_line
from .decide.local import risky as local_risky

# ------------------------------------------------------------- clause stability

_POLITE_LEAD = re.compile(
    r"^(?:(?:please|hey\s+echo|echo|hey\s+freefall|freefall|okay\s+echo|ok\s+echo|"
    r"can\s+you|could\s+you|would\s+you|please\s+can\s+you|just)\s*,?\s*)+",
    re.I,
)
_PLEASE_TAIL = re.compile(r"(?:\s*,?\s*please)+[.!?]*$", re.I)

# Trailing words that mean the speaker is mid-phrase and has not named the target yet.
_DANGLING_END = frozenset(
    {
        # determiners / articles
        "a", "an", "the", "my", "your", "our", "his", "her", "its", "their",
        "this", "that", "these", "those", "some", "any", "each", "every",
        # prepositions / connectors
        "to", "in", "into", "on", "onto", "at", "for", "from", "with", "without",
        "by", "of", "about", "under", "over", "near", "inside", "outside", "through",
        "and", "then", "or", "but", "if", "so", "because", "while", "until",
        "after", "before", "as", "than", "like", "called", "named", "titled",
        # auxiliaries / copulas / interrogatives
        "is", "are", "was", "were", "be", "been", "being", "am",
        "have", "has", "had", "do", "does", "did",
        "can", "could", "would", "will", "should", "shall", "may", "might", "must",
        "what", "who", "where", "when", "which", "how", "why",
        # bare action verbs needing an object
        "open", "launch", "start", "switch", "focus", "bring", "go", "navigate",
        "visit", "click", "tap", "double", "right", "press", "hit", "type",
        "write", "enter", "search", "select", "show", "move", "hover", "drag",
        "scroll", "zoom", "create", "make", "rename", "zip", "unzip", "copy",
        "paste", "save", "close", "delete", "remove", "send", "buy", "pay",
        "play", "put", "set", "change", "turn", "use", "run", "try", "let",
        "please", "just", "also", "now", "here's",
        # Spanish: articles, prepositions, connectors and verbs that still need their object
        "el", "la", "los", "las", "un", "una", "unos", "unas", "mi", "mis", "tu", "tus", "su", "sus",
        "este", "esta", "ese", "esa", "de", "del", "al", "en", "con", "sin", "por", "para", "sobre",
        "hasta", "desde", "entre", "y", "o", "pero", "que", "porque", "cuando", "llamado",
        "llamada", "abre", "abrir", "busca", "buscar", "escribe", "pulsa", "presiona", "haz", "pon",
        "crea", "crear", "cierra", "borra", "guarda", "mueve", "copia", "cambia", "ve", "luego",
    }
)

# Role/object nouns that commonly complete a preceding modifier word in a UI phrase
# (e.g. "click the search" -> "click the search field" or "click the search button").
_UI_HEAD_NOUNS = frozenset(
    {
        "button", "field", "box", "bar", "menu", "tab", "link", "icon",
        "window", "folder", "file", "app", "application", "page", "settings",
        "setting", "options", "option", "panel", "dialog", "list", "item",
        "result", "results", "input", "dropdown", "checkbox", "toggle",
        "switch", "slider", "editor", "document", "sidebar", "toolbar",
        "header", "footer", "section", "area", "pane", "view", "explorer",
        "browser", "chrome", "edge", "code", "studio", "pro", "effects",
    }
)

# Verbs/starters that begin a real actionable clause (after stripping polite lead-ins).
_ACTION_STARTERS = frozenset(
    {
        "open", "launch", "start", "switch", "focus", "bring", "go", "navigate",
        "visit", "scroll", "page", "click", "tap", "double", "right", "select",
        "press", "hit", "type", "write", "enter", "search", "find", "look",
        "show", "zoom", "next", "previous", "prev", "back", "forward", "reload",
        "refresh", "new", "hover", "move", "minimize", "maximize", "check",
        "read", "what", "what's", "how", "tell", "create", "make", "rename",
        "zip", "unzip", "copy", "paste", "save", "close", "delete", "remove",
        "send", "buy", "purchase", "pay", "play", "pause", "stop", "turn",
        "change", "set", "put", "drag", "undo", "redo", "again", "another",
        # Spanish starters supported by Echo
        "abre", "abrir", "haz", "busca", "buscar", "ir", "ve", "vuelve",
        "volver", "regresar", "recarga", "recargar", "actualiza", "actualizar",
        "escribe", "pulsa", "presiona", "cierra", "borra", "envia", "envía",
        "crea", "crear", "pon", "guarda", "mueve", "copia", "cambia", "dime", "enseña", "muestra", "sube", "baja",
    }
)

_NOISE_FILLERS = frozenset(
    {
        "um", "uh", "hmm", "hm", "er", "ah", "oh", "well", "okay", "ok",
        "yes", "yeah", "yep", "no", "nope", "wait", "actually", "hey",
        "echo", "freefall", "thanks", "thank you", "bye",
    }
)

# Clause delimiters: punctuation or coordinating clause connectors ("and", "then").
_CLAUSE_PUNCT = re.compile(r"^(.+?)[,.;!?]+(?:\s+(.*))?$")
_CLAUSE_CONJ = re.compile(r"^(.+?)\s+(?:and\s+then|and|then|y\s+luego|luego)\s+(.+)$", re.I)

# Self-correction / cancellation / pivot markers that invalidate an earlier partial.
_CANCEL_RE = re.compile(
    r"^\s*(?:never\s*mind|cancel(?:\s+that)?|forget\s+it|scratch\s+that|"
    r"don'?t\s+do\s+(?:that|it)|stop(?:\s+that|\s+it)?|olv[ií]dalo|cancela|mejor\s+no)\s*[.!?]*\s*$",
    re.I,
)
_PIVOT_RE = re.compile(
    r"\b(?:never\s*mind|cancel\s+that|forget\s+it|scratch\s+that|"
    r"wait\s+no|no\s+wait|actually\s+no|actually|instead|rather\s+than|"
    r"don'?t\s+(?:do|open|click|send|type|press|delete|buy|save|close)|"
    r"mejor\s+no|en\s+vez\s+de|olv[ií]dalo)\b|"
    r"(?:,\s*|\.\s+)no\s*,?\s+(?:open|click|go|type|press|use|the|not|don'?t)\b",
    re.I,
)

# Words in a clause that indicate an irreversible/destructive/submitting intent.
_IRREVERSIBLE_WORDS = (
    r"enter|return|send|submit|delete|remove|trash|erase|wipe|destroy|purge|"
    r"buy|purchase|pay|payment|checkout|place\s+order|order|charge|donate|subscribe|unsubscribe|"
    r"transfer|wire|withdraw|book|reserve|"
    r"close|quit|exit|shut\s*down|shutdown|restart|reboot|log\s*out|sign\s*out|"
    r"discard|clear|reset|format|uninstall|install|"
    r"save|apply|confirm|approve|accept|reject|decline|ok|yes|"
    r"post|publish|reply|forward|share|tweet|comment|upload|"
    r"create|rename|cut|paste|undo|redo|merge|deploy|execute|authorize|"
    r"sign\s*in|log\s*in|login|password|passcode|pin|credit\s*card|cvv|"
    # Spanish equivalents
    r"enviar|env[ií]a|eliminar|borrar|borra|comprar|pagar|cerrar|salir|"
    r"guardar|confirmar|publicar|descartar|formatear|aceptar"
)
IRREVERSIBLE_TARGET_RE = re.compile(rf"\b(?:{_IRREVERSIBLE_WORDS})\b", re.I)

# Roles and target-description cues for safe reversible clicks.
FIELD_ROLES = frozenset({"AXTextField", "AXSearchField", "AXTextArea", "AXComboBox", "field", "combobox"})
MENU_ROLES = frozenset({"AXMenuBarItem", "AXMenuButton", "AXPopUpButton", "menu"})
NAV_ROLES = frozenset({"AXTab", "AXDisclosureTriangle", "tab"})

FIELD_TARGET_RE = re.compile(
    r"\b(?:search\s*(?:field|box|bar|input)?|text\s*(?:field|box|area)|"
    r"address\s*bar|url\s*bar|location\s*bar|input(?:\s*(?:field|box))?|"
    r"field|textbox|searchbox|combobox|editor|query\s*box|filter\s*(?:box|field)|find\s*(?:bar|box|field))\b",
    re.I,
)
MENU_TARGET_RE = re.compile(
    r"\b(?:menu|dropdown|drop-down|popover|see\s+more|more\s+options|more\s+actions|"
    r"file|edit|view|help|insert|format|tools|window|options|preferences)\b|\.\.\.",
    re.I,
)
NAV_TARGET_RE = re.compile(
    r"\b(?:tab|sidebar|settings|back|forward|home|navigation|nav|folder|"
    r"desktop|documents|downloads|pictures|music|videos|search|inbox|bookmarks|history|explorer)\b",
    re.I,
)

# Canonical key combos (parse_combo output: control/option/cmd/shift/...) that are
# purely navigational or open a dismissible UI chrome element.
SAFE_MENU_KEYS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"shift", "f10"}),
        frozenset({"apps"}),
        frozenset({"menu"}),
    }
)
SAFE_NAV_KEYS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"escape"}),
        frozenset({"tab"}),
        frozenset({"shift", "tab"}),
        frozenset({"pageup"}),
        frozenset({"pagedown"}),
        frozenset({"home"}),
        frozenset({"end"}),
        frozenset({"up"}),
        frozenset({"down"}),
        frozenset({"left"}),
        frozenset({"right"}),
        frozenset({"control", "f"}),
        frozenset({"cmd", "f"}),
        frozenset({"option", "left"}),
        frozenset({"cmd", "["}),
        frozenset({"option", "right"}),
        frozenset({"cmd", "]"}),
        frozenset({"control", "tab"}),
        frozenset({"control", "shift", "tab"}),
        frozenset({"control", "t"}),
        frozenset({"cmd", "t"}),
        frozenset({"control", "l"}),
        frozenset({"cmd", "l"}),
        frozenset({"control", "="}),
        frozenset({"cmd", "="}),
        frozenset({"control", "-"}),
        frozenset({"cmd", "-"}),
        frozenset({"control", "0"}),
        frozenset({"cmd", "0"}),
    }
)

_VERB_RE = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?([A-Za-z_]+)\b")
_AT_REF_RE = re.compile(r'@(?:"([^"]+)"|\'([^\']+)\')')


def _norm_words(text: str) -> list[str]:
    """Normalized word list for prefix / confirmation comparisons."""
    s = clean_transcript(text or "")
    s = _POLITE_LEAD.sub("", s).strip()
    s = _PLEASE_TAIL.sub("", s).strip()
    return re.findall(r"[a-z0-9\u00c0-\u024f]+(?:'[a-z]+)?", s.casefold())


# Verbs that take a key or UI button label whose word may also look like a verb
# (e.g. "press enter", "click save", "click open", "click search", "click delete").
_TARGET_TAKING_VERBS = frozenset({"press", "hit", "tap", "click", "double", "right", "select", "push"})
_NON_VERB_DANGLING = frozenset(
    {
        "a", "an", "the", "my", "your", "our", "his", "her", "its", "their",
        "this", "that", "these", "those", "some", "any", "each", "every",
        "to", "in", "into", "on", "onto", "at", "for", "from", "with", "without",
        "by", "of", "about", "under", "over", "near", "inside", "outside", "through",
        "and", "then", "or", "but", "if", "so", "because", "while", "until",
        "after", "before", "as", "than", "like", "called", "named", "titled",
        "is", "are", "was", "were", "be", "been", "being", "am",
        "have", "has", "had", "do", "does", "did",
        "can", "could", "would", "will", "should", "shall", "may", "might", "must",
        "what", "who", "where", "when", "which", "how", "why",
        "please", "just", "also", "now", "here's",
    }
)


# "Open up." is not a whole request: the app's name comes after a breath. Its full stop ended the
# turn after 360 ms and the name was lost (2026-12-23).
_TAKES_UP = frozenset({"open", "start", "bring", "pull", "fire", "boot", "close", "shut"})


def _ends_dangling(words: list[str]) -> bool:
    if not words:
        return True
    last = words[-1]
    if last in ("up", "down") and len(words) == 2 and words[0] in _TAKES_UP:
        return True
    if last not in _DANGLING_END:
        return False
    # "press enter", "click save", "click open", "click search" end in a key/button
    # label rather than a dangling transitive verb.
    if len(words) >= 2 and last not in _NON_VERB_DANGLING and words[-2] in _TARGET_TAKING_VERBS:
        return False
    return True


def is_complete_clause(text: str) -> bool:
    """True when `text` holds a self-contained, actionable clause (not a
    dangling fragment like 'open the' or 'click on', nor noise / stop)."""
    cleaned = clean_transcript(text or "")
    if not cleaned or is_stop(cleaned) or _PIVOT_RE.search(cleaned):
        return False
    low_plain = cleaned.casefold().strip(" .,!?;:")
    if not low_plain or low_plain in _NOISE_FILLERS:
        return False
    body = _POLITE_LEAD.sub("", cleaned).strip()
    body = _PLEASE_TAIL.sub("", body).strip(" .,!?;:")
    if not body:
        return False
    words = re.findall(r"[a-z0-9\u00c0-\u024f]+(?:'[a-z]+)?", body.casefold())
    if not words:
        return False
    if len(words) == 1:
        # Single-word clauses only count if they are complete harmless navigation commands.
        return words[0] in {"back", "reload", "refresh", "find", "forward", "again"}
    if _ends_dangling(words):
        return False
    if words[0] not in _ACTION_STARTERS:
        # Still allow exact instant matches (e.g. "page down", "another page").
        return instant.match(body) is not None
    return True


FAST_END_MS = 360
DEFAULT_END_MS = 600
HOLD_END_MS = 850


def adaptive_end_ms(
    text: str,
    *,
    voiced_ms: float = 0.0,
    is_instant_or_workflow: bool = False,
) -> int:
    """Adaptive voice end-of-turn silence threshold (ms), inspired by
    pipecat-ai/smart-turn, KoljaB/RealtimeSTT, and livekit/agents turn-detector
    using the early Parakeet transcript (zero extra models):

    - Complete utterance (terminal punctuation, exact instant/workflow command,
      or >=4 words / >=900 ms voiced with no dangling word): tighten to 360 ms
      (-240 ms saved vs 600 ms, while staying safely above 320 ms mid-clause
      breath pauses so multi-clause commands never false-cut).
    - Incomplete / mid-sentence pause (trailing conjunction/preposition/verb
      or comma): hold patiently up to 850 ms to avoid false early cuts.
    - Short 2-3 word unpunctuated clause (e.g. "Open Notepad"): keep 600 ms
      default so the speaker can smoothly add "and type ...".
    """
    raw = (text or "").strip()
    if not raw:
        return DEFAULT_END_MS
    if raw.endswith((",", ";", ":", "...", "-", "–")):
        return HOLD_END_MS
    cleaned = clean_transcript(raw)
    if not cleaned:
        return DEFAULT_END_MS
    if is_stop(cleaned) or _CANCEL_RE.match(cleaned):
        return FAST_END_MS
    words = _norm_words(cleaned)
    if not words:
        return DEFAULT_END_MS
    if _ends_dangling(words):
        return HOLD_END_MS
    has_terminal_punct = raw[-1] in ".?!"
    if _PIVOT_RE.search(cleaned):
        # Self-corrections like "Open File menu, actually no, open Calculator" are
        # skipped by speculative early-start (_PIVOT_RE), but once the speaker finishes
        # the replacement clause (not dangling) the turn itself IS complete!
        if (has_terminal_punct and len(words) >= 2) or (len(words) >= 4 and voiced_ms >= 900.0):
            return FAST_END_MS
        return DEFAULT_END_MS
    if not is_complete_clause(cleaned):
        return DEFAULT_END_MS
    if is_instant_or_workflow:
        return FAST_END_MS
    if has_terminal_punct and len(words) >= 2:
        return FAST_END_MS
    if len(words) >= 4 and voiced_ms >= 900.0:
        return FAST_END_MS
    return DEFAULT_END_MS


_UI_NOT_APP_RE = re.compile(
    r"\b(?:menu|dropdown|drop-down|popover|dialog|modal|popup|tab|panel|"
    r"sidebar|toolbar|bar|box|field|button|link|icon|list|item|options|preferences)\b",
    re.I,
)


def extract_instant_reversible(
    text: str,
    *,
    platform: str | None = None,
    app: str | None = None,
    last_scroll: tuple[float, int, int] | None = None,
    now: float | None = None,
) -> tuple[instant.Intent, str] | None:
    """If `text` (or its leading clause) is a reversible instant command
    (open app/folder, scroll, safe nav shortcut), return (intent, clause).

    Adapted from MiG-NJU/MiniSkydive (`agent/runtime.py` `match_instant_partial_prep`):
    only harmless instant commands qualify during partial speech.
    """
    cleaned = clean_transcript(text or "")
    if not cleaned or is_stop(cleaned) or _PIVOT_RE.search(cleaned):
        return None
    candidates = [cleaned]
    if m := _CLAUSE_PUNCT.match(cleaned):
        candidates.append(m.group(1).strip())
    if m := _CLAUSE_CONJ.match(cleaned):
        candidates.append(m.group(1).strip())
    seen: set[str] = set()
    for cand in candidates:
        key = cand.casefold()
        if not cand or key in seen:
            continue
        seen.add(key)
        intent = instant.match(cand, last_scroll=last_scroll, now=now, platform=platform, app=app)
        if intent is None:
            continue
        # "Open File menu" / "Open the options dropdown" is an in-app UI click, not an OS app launch.
        if intent.kind == "open" and _UI_NOT_APP_RE.search(intent.text or ""):
            continue
        if classify_intent(intent).reversible:
            return intent, cand
    return None


@dataclass
class ClauseTracker:
    """Tracks rolling and pause-triggered partial transcripts for one utterance
    and yields each complete, stable clause at most once.

    - Generation counter (`reset()`): saadkamal/opensky (`app/realtime.js`).
    - Duplicate suppression (`_dispatched`): MiG-NJU/MiniSkydive (`agent/runtime.py`).
    - Punctuation / clause boundary trigger: Steelman-Labs/open-skydive (`agent/task.py`).
    """

    generation: int = 0
    _last_tokens: list[str] = field(default_factory=list)
    _dispatched: list[tuple[str, ...]] = field(default_factory=list)
    saw_stop: bool = False

    def reset(self) -> int:
        self.generation += 1
        self._last_tokens = []
        self._dispatched = []
        self.saw_stop = False
        return self.generation

    def _already_dispatched(self, tokens: tuple[str, ...]) -> bool:
        for prev in self._dispatched:
            if prev == tokens:
                return True
            # Don't re-dispatch a shorter prefix of something we already acted on.
            if len(tokens) <= len(prev) and prev[: len(tokens)] == tokens:
                return True
        return False

    def feed(self, text: str, *, paused: bool = False) -> str | None:
        """Feed a partial transcript snapshot; return a newly stable complete
        clause to start acting on, or None if we should wait for more speech."""
        cleaned = clean_transcript(text or "")
        if not cleaned or _PIVOT_RE.search(cleaned):
            return None
        if is_stop(cleaned):
            self.saw_stop = True
            return None
        cur_tokens = _norm_words(cleaned)
        if not cur_tokens:
            return None

        candidate: str | None = None

        # 1. Speech pause boundary (e.g. >= 200-250 ms quiet after speech):
        #    if the whole utterance spoken so far is already complete, use it
        #    whole so the planner can plan every spoken clause and hold only
        #    irreversible steps until final confirms.
        if paused and is_complete_clause(cleaned):
            candidate = cleaned

        # 2. Explicit clause boundary (punctuation or "and"/"then" + continuation),
        #    e.g. mid-sentence streaming partial "Open Notepad and ty...".
        if candidate is None and (m := _CLAUSE_PUNCT.match(cleaned)):
            lead = m.group(1).strip()
            if is_complete_clause(lead):
                candidate = lead
        if candidate is None and (m := _CLAUSE_CONJ.match(cleaned)):
            lead = m.group(1).strip()
            if is_complete_clause(lead):
                candidate = lead

        # 3. Rolling stability (LocalAgreement-2): same complete prefix across 2 partials.
        if candidate is None and self._last_tokens:
            lcp_len = 0
            for a, b in zip(self._last_tokens, cur_tokens):
                if a != b:
                    break
                lcp_len += 1
            if lcp_len >= 2:
                # Avoid cutting right before a UI head noun ("click the search | button").
                next_word = cur_tokens[lcp_len] if lcp_len < len(cur_tokens) else ""
                if next_word not in _UI_HEAD_NOUNS:
                    # Keep literal case and punctuation. Never reconstruct
                    # dictated text or amounts from lossy comparison tokens.
                    body = _POLITE_LEAD.sub("", cleaned).strip()
                    words = list(re.finditer(r"[\w]+(?:'[\w]+)?", body))
                    if len(words) < lcp_len:
                        return None
                    prefix_text = body[:words[lcp_len - 1].end()]
                    if is_complete_clause(prefix_text):
                        candidate = prefix_text

        self._last_tokens = cur_tokens

        if candidate is None:
            return None
        cand_tokens = tuple(_norm_words(candidate))
        if not cand_tokens or self._already_dispatched(cand_tokens):
            return None
        self._dispatched.append(cand_tokens)
        return candidate


# ------------------------------------------------------------ reversibility gate


@dataclass(frozen=True)
class ActionSafety:
    """Whether an action may execute before the final transcript confirms."""

    reversible: bool
    reason: str
    opens_menu: bool = False
    navigated: bool = False


def _element_strings(el: dict[str, Any] | None) -> list[str]:
    if not isinstance(el, dict):
        return []
    out: list[str] = []
    for key in ("title", "label", "placeholder", "name", "id", "value", "dialog"):
        val = el.get(key)
        if isinstance(val, str) and val.strip():
            out.append(val.strip())
    return out


def _is_irreversible_text(text: str) -> bool:
    if not text:
        return False
    if IRREVERSIBLE_TARGET_RE.search(text):
        return True
    return bool(local_risky(text))


def _classify_target_click(
    target_text: str,
    elements: list[dict[str, Any]],
    *,
    button: str = "left",
) -> ActionSafety:
    """Classify a click / double-click / element press against reversibility rules."""
    all_texts: list[str] = []
    if target_text:
        all_texts.append(target_text)
    roles: set[str] = set()
    in_dialog = False
    for el in elements:
        if not isinstance(el, dict):
            continue
        all_texts.extend(_element_strings(el))
        for rk in ("role", "win_role"):
            if isinstance(el.get(rk), str) and el[rk]:
                roles.add(el[rk])
        if el.get("dialog"):
            in_dialog = True

    combined = " ".join(all_texts)
    if _is_irreversible_text(combined):
        return ActionSafety(False, f"irreversible target: {combined[:60]}")
    if in_dialog:
        return ActionSafety(False, "dialog button held until final")

    if button == "right":
        return ActionSafety(True, "opens context menu", opens_menu=True)

    # Runtime dispatch supplies actual targets. A description is only a
    # planning hint and must never override a button, link or uncertain hit.
    if elements:
        if any(not el.get("role") or el.get("enabled") is False for el in elements):
            return ActionSafety(False, "unknown or disabled control")
        if roles and roles <= FIELD_ROLES:
            return ActionSafety(True, "focuses input field")
        if roles and roles <= NAV_ROLES:
            return ActionSafety(True, "navigates tab", navigated=True)
        if roles and (roles <= MENU_ROLES or (
            roles <= {"AXMenuItem", "menuitem"}
            and all(re.fullmatch(r"(?:file|edit|view|tools|help|window)(?: menu)?",
                                 str(el.get("title", "")).strip(), re.I) for el in elements)
        )):
            return ActionSafety(True, "opens menu", opens_menu=True)
        return ActionSafety(False, "unverified control held until final")

    # Description cues (for @"target" lines before/without AX role).
    if target_text and FIELD_TARGET_RE.search(target_text):
        return ActionSafety(True, "clicks into field")
    if target_text and MENU_TARGET_RE.search(target_text):
        return ActionSafety(True, "opens menu", opens_menu=True)
    if target_text and NAV_TARGET_RE.search(target_text):
        return ActionSafety(True, "navigates UI", navigated=True)

    return ActionSafety(False, "unclassified click held until final")


def _open_safety(target: str) -> ActionSafety:
    # A URI, file or command line can cause effects outside the foreground app.
    if not re.fullmatch(r"[\w ]{1,80}", target) or _is_irreversible_text(target):
        return ActionSafety(False, "open target held until final")
    return ActionSafety(True, "open app or folder", navigated=True)


def classify_intent(intent: instant.Intent) -> ActionSafety:
    """Classify an `instant.Intent` for early reversible execution."""
    k = intent.kind
    if k in ("scroll", "repeat"):
        return ActionSafety(True, "scroll is reversible")
    if k == "open":
        target = (intent.text or "").strip()
        return _open_safety(target)
    if k == "press":
        combo = frozenset(parse_combo("+".join(intent.keys)) or ())
        if combo in SAFE_MENU_KEYS:
            return ActionSafety(True, "opens menu", opens_menu=True)
        if combo in SAFE_NAV_KEYS:
            return ActionSafety(True, "navigation shortcut", navigated=True)
        return ActionSafety(False, "key press held until final")
    if k == "type":
        return ActionSafety(False, "typing held until final")
    if k == "click":
        if intent.button == "right":
            return ActionSafety(True, "context menu click", opens_menu=True)
        return ActionSafety(False, "blind pointer click held until final")
    return ActionSafety(False, f"intent {k!r} held until final")


def classify_command(
    cmd: Command,
    *,
    targets: Iterable[dict[str, Any]] | None = None,
    element: dict[str, Any] | None = None,
    target_text: str = "",
) -> ActionSafety:
    """Classify a parsed `Command` (used by Brain and LiveAgent)."""
    v = cmd.verb
    a = cmd.args
    if v == "el_focus":
        el = a.get("element") or element or {}
        if el.get("role") not in FIELD_ROLES:
            return ActionSafety(False, "non-field focus held until final")
        return _classify_target_click("", [el])
    if v in ("scroll", "move", "wait", "inspect"):
        return ActionSafety(True, f"{v} is reversible")
    if v == "open":
        target = str(a.get("text") or "").strip()
        return _open_safety(target)
    if v in ("type", "el_type", "insert", "drag", "hold", "done", "say", "note", "task"):
        return ActionSafety(False, f"{v} held until final")
    if v == "press":
        raw_keys = a.get("keys") or []
        combo = frozenset(parse_combo("+".join(raw_keys)) or raw_keys)
        if combo in SAFE_MENU_KEYS:
            return ActionSafety(True, "opens menu", opens_menu=True)
        if combo in SAFE_NAV_KEYS:
            return ActionSafety(True, "navigation shortcut", navigated=True)
        return ActionSafety(False, f"key press {'+'.join(raw_keys)} held until final")
    if v in ("click", "el_press"):
        if a.get("count", 1) != 1 or a.get("button", "left") not in ("left", "right"):
            return ActionSafety(False, "nonstandard click held until final")
        els: list[dict[str, Any]] = []
        if isinstance(a.get("element"), dict):
            els.append(a["element"])
        if element is not None:
            els.append(element)
        if targets:
            els.extend(e for e in targets if isinstance(e, dict))
        btn = str(a.get("button") or "left").lower()
        if not els and btn != "right":
            return ActionSafety(False, "no verified click target")
        return _classify_target_click(target_text, els, button=btn)
    return ActionSafety(False, f"{v} held until final")


def classify_line(
    line: str,
    *,
    targets: Iterable[dict[str, Any]] | None = None,
    element: dict[str, Any] | None = None,
) -> ActionSafety:
    """Classify a Freefall command line (either with `@"target"` or resolved coords).

    Conservatively fails closed (`reversible=False`) on unknown or risky lines.
    """
    text = (line or "").strip()
    if not text:
        return ActionSafety(False, "empty line")
    m = _VERB_RE.match(text)
    if not m:
        return ActionSafety(False, "unparsed line")
    verb = VERB_ALIASES.get(m.group(1).lower(), m.group(1).lower())
    if verb in ("scroll", "move", "hover", "wait", "inspect", "release", "focus"):
        return ActionSafety(True, f"{verb} is reversible")
    if verb == "open":
        rest = text[m.end() :].strip().strip('"').strip("'")
        return _open_safety(rest)
    if verb in ("type", "insert", "drag", "hold", "done", "say", "ask", "fail", "note", "task"):
        return ActionSafety(False, f"{verb} held until final")
    if verb == "press":
        rest = text[m.end() :].strip()
        if rest.startswith("#"):
            els = [e for e in ([element, *(targets or ())] if targets or element else []) if isinstance(e, dict)]
            return _classify_target_click("", els)
        combo = frozenset(parse_combo(rest) or ())
        if combo in SAFE_MENU_KEYS:
            return ActionSafety(True, "opens menu", opens_menu=True)
        if combo in SAFE_NAV_KEYS:
            return ActionSafety(True, "navigation shortcut", navigated=True)
        return ActionSafety(False, f"press {rest} held until final")
    if verb in ("click", "right"):
        target_match = _AT_REF_RE.search(text)
        target_desc = (target_match.group(1) or target_match.group(2) or "") if target_match else ""
        btn = "right" if (verb == "right" or re.search(r"\bright\b\s*$", text, re.I)) else "left"
        els = [e for e in ([element, *(targets or ())] if targets or element else []) if isinstance(e, dict)]
        return _classify_target_click(target_desc, els, button=btn)
    parsed = parse_line(text)
    if isinstance(parsed, Command):
        return classify_command(parsed, targets=targets, element=element)
    return ActionSafety(False, f"{verb} held until final")


def split_reversible_prefix(
    lines: list[str],
    *,
    targets_by_line: list[dict[str, Any] | None] | None = None,
) -> tuple[list[str], list[str]]:
    """Split `lines` into (reversible_prefix, held_tail), preserving execution order.

    Once an irreversible line is encountered, every line after it is held behind
    it so sequential dependencies (e.g. `type` then `click Search`) are never
    reordered.
    """
    prefix: list[str] = []
    tail: list[str] = []
    holding = False
    for i, line in enumerate(lines):
        if holding:
            tail.append(line)
            continue
        el = targets_by_line[i] if targets_by_line and i < len(targets_by_line) else None
        if classify_line(line, element=el).reversible:
            prefix.append(line)
        else:
            holding = True
            tail.append(line)
    return prefix, tail


# ---------------------------------------------- final confirmation & rollback


def final_confirms_partial(partial: str, final: str) -> str:
    """Compare a speculative `partial` clause against the `final` transcript.

    Returns:
      - "exact"     final matches partial (no extra intent)
      - "extends"   final confirms partial and continues with more words
      - "cancelled" user cancelled / said stop / never mind
      - "diverged"  user corrected or changed intent
    """
    final_clean = clean_transcript(final or "")
    if not final_clean or is_stop(final_clean) or _CANCEL_RE.match(final_clean):
        return "cancelled"

    p_words = _norm_words(partial)
    f_words = _norm_words(final_clean)
    if not p_words or not f_words:
        return "diverged"
    # Word-only or space-stripped comparisons conflate different amounts,
    # recipients and dictated text. Only a clause boundary permits extension.
    def literal(value: str) -> str:
        value = _POLITE_LEAD.sub("", clean_transcript(value)).strip()
        return value.rstrip(" .!?")

    p, f = literal(partial), literal(final_clean)
    if not p or not f:
        return "diverged"
    # Sentence-initial capitalization often changes after a polite lead-in.
    if p[:1].casefold() == f[:1].casefold() and p[1:] == f[1:]:
        return "exact"
    if re.search(r"\b(?:stop|cancel|never mind|forget it|scratch that)\s*[.!?]*$", final_clean, re.I):
        return "cancelled"
    if _PIVOT_RE.search(final_clean) or re.search(r"\b(?:not|except|don't|do not|but|without|wait)\b", f, re.I):
        return "diverged"
    boundary = re.search(r"[,.;!?]?\s+(?:and|then|y|luego)\s+\S", f, re.I)
    if boundary:
        lead = f[:boundary.start()]
        if lead == p:
            return "extends"
        # Allow ASR splitting an app name only for a continuation, which
        # always replans. Never use fuzzy equality to release held input.
        if (re.fullmatch(r"open [\w ]+", p, re.I)
                and p.replace(" ", "").casefold() == lead.replace(" ", "").casefold()):
            return "extends"
    return "diverged"


def remaining_after_clause(clause: str, final: str) -> str:
    """When `final` extends `clause`, return the remaining tail after `clause`
    (stripping a leading conjunction/punctuation), or '' if nothing remains."""
    p_words = _norm_words(clause)
    f_clean = clean_transcript(final or "")
    f_words = _norm_words(f_clean)
    if not p_words or len(f_words) <= len(p_words):
        return ""
    if f_words[: len(p_words)] == p_words:
        tail = f_words[len(p_words) :]
        while tail and tail[0] in {"and", "then", "please", "y", "luego"}:
            tail = tail[1:]
        return " ".join(tail)
    return f_clean


@dataclass
class SpeculativeState:
    """Lifecycle of one speculative run started before end-of-speech.

    Tracks executed reversible steps, held irreversible steps, confirmation
    signaling, and menu rollback (`press escape`) on divergence/cancel.
    """

    clause: str
    generation: int = 0
    started_t: float = field(default_factory=time.monotonic)
    ran_lines: list[str] = field(default_factory=list)
    held_lines: list[str] = field(default_factory=list)
    opened_menus: int = 0
    menu_owner: tuple | None = None
    menu_window: object = None
    navigated: bool = False
    outcome: str | None = None  # None | "exact" | "extends" | "diverged" | "cancelled"
    final_text: str | None = None
    first_action_t: float | None = None
    _done: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def is_final(self) -> bool:
        return self.outcome is not None

    @property
    def confirmed(self) -> bool:
        return self.outcome in ("exact", "extends")

    @property
    def abandoned(self) -> bool:
        return self.outcome in ("diverged", "cancelled")

    def record_ran(self, line: str, safety: ActionSafety, *, at: float | None = None) -> None:
        self.ran_lines.append(line)
        if self.first_action_t is None:
            self.first_action_t = time.monotonic() if at is None else at
        if safety.opens_menu:
            self.opened_menus += 1
        elif line.casefold() == "press escape" or safety.navigated:
            self.opened_menus = 0
        if safety.navigated:
            self.navigated = True

    def record_held(self, line: str) -> None:
        self.held_lines.append(line)

    def confirm(self, final_text: str, kind: str = "exact") -> None:
        if self.outcome is not None:
            return
        self.final_text = final_text
        self.outcome = kind if kind in ("exact", "extends") else "cancelled"
        self._done.set()

    def abandon(self, final_text: str = "", kind: str = "diverged") -> None:
        if self.outcome is not None:
            return
        self.final_text = final_text
        self.outcome = kind if kind in ("diverged", "cancelled") else "diverged"
        self._done.set()

    async def wait_final(self, timeout: float = 15.0) -> bool:
        """Wait until the final transcript arrives. Returns True iff confirmed."""
        if self._done.is_set():
            return self.confirmed
        try:
            async with asyncio.timeout(timeout):
                await self._done.wait()
        except TimeoutError:
            self.abandon(kind="cancelled")
            return False
        return self.confirmed

    def rollback_lines(self) -> list[str]:
        """Harmless undo lines when a speculative run diverges or is cancelled:
        dismisses speculatively opened menus with Escape; never sends Ctrl+Z
        against user history, and no stray text was ever typed."""
        if self.opened_menus <= 0:
            return []
        return ["press escape"] * min(self.opened_menus, 2)
