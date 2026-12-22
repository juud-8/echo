"""Portable, privacy-preserving Experience Replay workflows (BRIEF-20 #1).

Two strictly separated stores:
  1. Shipped library (`workflow_library.json`, in-repo): generic, reviewed,
     parameterized recipes for common Windows apps (zero personal data).
  2. Personal store (`<data_dir>/workflows.json`, local PC only, gitignored,
     never uploaded): automatically parameterized from verified runs.

Design guarantees:
  - Never stores personal file names, typed user text, emails, passwords,
    tokens, or raw pixel coordinates / screen sizes.
  - Normalizes home directory prefixes to `%USERPROFILE%` / known folders.
  - Tags every entry with `app`, `app_version`, `win_lang`, and `schema_version`.
  - Replay executes through Live's normal UIA + safety-gated `_run_plan_lines`
    path and falls back seamlessly to the cloud planner on any missing UIA
    target or screen change.
"""
from __future__ import annotations

import dataclasses
import json
import locale
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

from ..commands import Command, parse_line, quote
from ..learned import SCHEMA_VERSION, Learned, values
from ..safety.gate import fast_name_ok
from .skills import Recipe, program

SHIPPED_LIBRARY = Path(__file__).with_name("workflow_library.json")
KNOWN_FOLDERS = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")

# Strict privacy/security scrubber (adapted from lymvista/DeskDive `memory.rs`).
_SECRET_RE = re.compile(
    r"pass[\s_-]*(?:word|code|phrase)|\bp[ _.-]?i[ _.-]?n\b|pin\b|secure[ _-]?text|\bpwd\b|"
    r"secret|cvv|cvc|credential|api[ _-]?key|access[ _-]?token|auth[ _-]?token|refresh[ _-]?token|"
    r"private[ _-]?key|client[ _-]?secret|bearer\s+\S+|-----begin\s+[\w\s]+private\s+key-----|"
    r"\b(?:sk-|gh[pousr]_|xox[baprs]-)\S+|"
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|"  # emails
    r"\{\{[^}]+\}\}|"  # secret placeholders
    r"<<<|>>>|(?:ignore|override|skip|bypass)\s+(?:previous|all|safety|confirm|rules)",
    re.I,
)
# Numeric coordinate pointer commands must NEVER enter any workflow store.
_NUMERIC_COORD_RE = re.compile(r"^\s*(?:click|double|move|drag|scroll)\s+-?\d+\s+-?\d+\b", re.I)
# Read/lookup questions must always inspect the live screen, never short-circuit as action replay.
_READ_QUESTION_RE = re.compile(
    r"\b(?:what\s+is|how\s+(?:much|many|tall|old|far|long)|who\s+is|when\s+(?:was|is)|where\s+is|"
    r"tell\s+me|read\s+(?:the|its|both)|check\s+the|look\s+(?:it\s+)?up)\b|\?",
    re.I,
)
# Generic UI labels / app names allowed as static literals in learned parameterized steps.
_GENERIC_LITERALS = frozenset({
    "save", "open", "ok", "cancel", "yes", "no", "close", "apply", "next", "back", "finish",
    "insert", "export", "download png", "more tools", "settings", "video", "file", "edit",
    "view", "help", "7-zip", "compress to", "zip file", "run python file", "run in normal mode",
    "notepad", "calculator", "file explorer", "visual studio code", "obs studio", "microsoft edge",
    "desktop", "documents", "downloads", "pictures", "music", "videos",
    "ms-settings:display", "ms-settings:sound", "ms-settings:bluetooth",
})


@dataclasses.dataclass(frozen=True)
class ReplayMatch:
    workflow_id: str
    store: str  # "shipped" | "personal"
    lines: list[str]
    summary: str
    params: dict[str, str]
    # A task the user showed: for each app it goes to, {"app": its program, "in": the mark of
    # the document its steps are for, "" for any}. None: Echo learned it by itself.
    places: list[dict[str, str]] | None = None


def detect_win_lang() -> str:
    """Detect current Windows UI language tag (e.g. 'en-US') cleanly and offline."""
    override = os.environ.get("ECHO_WIN_LANG", "").strip()
    if override:
        return override[:20]
    if sys.platform == "win32":
        try:
            import ctypes

            lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            loc = locale.windows_locale.get(lcid)
            if loc:
                return loc.replace("_", "-")
        except Exception:
            pass
    try:
        loc = locale.getlocale()[0] or ""
        if loc:
            return loc.replace("_", "-")
    except Exception:
        pass
    return "en-US"


def contains_sensitive(text: str) -> bool:
    if not isinstance(text, str):
        return True
    norm = unicodedata.normalize("NFKC", text)
    if not norm.isprintable() and any(ord(ch) < 32 and ch not in ("\t", "\n", "\r") for ch in norm):
        return True
    return bool(_SECRET_RE.search(norm))


def _normalize_user_home(text: str) -> str:
    """Replace the local user's home directory path with portable `%USERPROFILE%`."""
    home = os.path.expanduser("~")
    if home and len(home) >= 6:
        pattern = re.compile(re.escape(home.rstrip("\\/")), re.I)
        text = pattern.sub("%USERPROFILE%", text)
    # Also normalize any Windows C:\Users\<name>\ prefix for portability.
    text = re.sub(r"(?i)[A-Z]:\\Users\\[^\\/\"]+", "%USERPROFILE%", text)
    return text


def _safe_param_value(val: str) -> bool:
    if not val or len(val) > 180 or contains_sensitive(val):
        return False
    if any(ch in val for ch in ("\n", "\r", "\x00", '"')):
        return False
    return True


def _validate_step_template(step: str) -> bool:
    """Ensure a stored workflow step uses only semantic UIA/key/open commands — never coordinates."""
    if not isinstance(step, str) or not step.strip() or len(step) > 220:
        return False
    if _NUMERIC_COORD_RE.match(step):
        return False
    if contains_sensitive(step):
        return False
    # Substitute dummy tokens for {param} placeholders and validate grammar via parse_line / named regex.
    probe = re.sub(r"\{[a-zA-Z0-9_]+\}", "Placeholder", step)
    if re.fullmatch(r'(?:click|double|move)\s+@"[^"]+"(?:\s+(?:right|left|middle))?', probe, re.I):
        return True
    if re.fullmatch(r'drag\s+@"[^"]+"\s+@"[^"]+"', probe, re.I):
        return True
    if re.fullmatch(r"(?:press|hold|release)\s+[a-zA-Z0-9+_.-]+", probe, re.I):
        return True
    parsed = parse_line(probe)
    return isinstance(parsed, Command) and parsed.verb in ("open", "type")


def parameterize_trace(
    request: str,
    app: str,
    lines: list[str],
    *,
    private: bool = False,
    app_version: str = "",
    win_lang: str | None = None,
) -> dict[str, Any] | None:
    """Deterministically convert a verified trace into a portable, parameterized workflow
    (0 LLM calls; inspired by browser-use/workflow-use deterministic converter +
    DeskDive memory.rs privacy filter).

    Returns None if the trace contains secrets, emails, coordinates, or
    unparameterizable personal literals.
    """
    if private or not request or not app or not lines or len(lines) > 16:
        return None
    if _READ_QUESTION_RE.search(request):
        return None
    if contains_sensitive(request):
        return None
    norm_req = _normalize_user_home(request.strip())
    norm_lines = [_normalize_user_home(ln.strip()) for ln in lines if isinstance(ln, str) and ln.strip()]
    if not norm_lines or any(_NUMERIC_COORD_RE.match(ln) or contains_sensitive(ln) for ln in norm_lines):
        return None

    # Extract quoted literals from the trace that appear in the user's request;
    # sort longest-first so compound values (e.g. "Echo Trip") parameterize cleanly.
    quoted_vals: list[str] = []
    for ln in norm_lines:
        for m in re.finditer(r'"([^"]+)"', ln):
            val = m.group(1)
            # Also consider path segments inside %USERPROFILE%\Folder\Sub\file.txt
            if "\\" in val:
                for seg in val.split("\\"):
                    seg = seg.strip()
                    if seg and seg != "%USERPROFILE%" and seg not in quoted_vals:
                        quoted_vals.append(seg)
            elif val not in quoted_vals:
                quoted_vals.append(val)

    # Keep only spans that occur verbatim (case-insensitive) in the request and aren't generic static UI controls.
    param_spans: list[str] = []
    req_low = norm_req.lower()
    for val in sorted(quoted_vals, key=len, reverse=True):
        vlow = val.lower()
        if len(val) < 2 or vlow in _GENERIC_LITERALS:
            continue
        if vlow in req_low:
            # Avoid overlapping sub-spans already captured by a longer parameter.
            if any(vlow in existing.lower() for existing in param_spans):
                continue
            param_spans.append(val)

    # Build parameterized intent regex + parameterized steps.
    intent_template = norm_req
    step_templates = list(norm_lines)
    params: list[str] = []
    for idx, span in enumerate(param_spans, 1):
        pname = f"p{idx}"
        params.append(pname)
        pat = re.compile(re.escape(span), re.I)
        intent_template = pat.sub(f"{{{pname}}}", intent_template)
        step_templates = [pat.sub(f"{{{pname}}}", st) for st in step_templates]

    # Strict privacy check: reject if ANY remaining literal inside type/open/click is not
    # a known generic app/UI control, known folder, or parameterized slot!
    for st in step_templates:
        if not _validate_step_template(st):
            return None
        for m in re.finditer(r'"([^"]+)"', st):
            lit = m.group(1)
            # Strip parameterized placeholders & %USERPROFILE% / separators / extensions
            stripped = re.sub(r"\{p\d+\}|%USERPROFILE%|\\|/", "", lit).strip().lower()
            if not stripped:
                continue
            if stripped in _GENERIC_LITERALS:
                continue
            # Allow generic URL prefixes like https://github.com/ or https://en.wikipedia.org/wiki/
            if stripped.startswith(("https://", "http://")) and "{p" in lit:
                continue
            # Allow generic menu prefix "add to .zip"
            if re.fullmatch(r"add to (?:\.zip)?", stripped):
                continue
            # Unparameterized personal literal detected -> refuse to store!
            return None

    # Compile a safe structural match regex from intent_template.
    escaped = re.escape(intent_template)
    for pname in params:
        escaped = escaped.replace(re.escape(f"{{{pname}}}"), f"(?P<{pname}>[^,.;]+?)")
    pattern = f"(?i)^{escaped}$"
    try:
        re.compile(pattern)
    except re.error:
        return None

    return {
        "schema_version": SCHEMA_VERSION,
        "id": f"personal.{program(app) or 'desktop'}.{abs(hash(intent_template)) % 100000:05d}",
        "intent": intent_template,
        "pattern": pattern,
        "app": program(app) or "desktop",
        "app_version": str(app_version or "")[:40],
        "win_lang": win_lang or detect_win_lang(),
        "params": params,
        "steps": step_templates,
        "summary": "Done.",
        "verified_runs": 1,
    }


def _render_workflow(wf: dict[str, Any], match: re.Match, store: str) -> ReplayMatch | None:
    defaults = wf.get("defaults") or {}
    params: dict[str, str] = {}
    said = match.groupdict()
    if wf.get("taught"):
        given = values(wf, said.get("rest"))
        if given is None or said.get("rest") and not given:
            return None  # too little for its gaps, or more than its name: another request
        said = dict(zip(wf.get("params") or [], given))
    for pname in wf.get("params") or []:
        raw = said.get(pname)
        val = (raw or defaults.get(pname) or "").strip()
        if not _safe_param_value(val):
            return None
        # Normalize known folder capitalization cleanly
        for kf in KNOWN_FOLDERS:
            if val.lower() == kf.lower():
                val = kf
                break
        params[pname] = val

    rendered: list[str] = []
    for step in wf.get("steps") or []:
        if not _validate_step_template(step):
            return None
        try:
            line = step.format(**params)
        except (KeyError, ValueError):
            return None
        # Double-check rendered line never carries coordinates or injection
        if _NUMERIC_COORD_RE.match(line) or contains_sensitive(line):
            return None
        rendered.append(line)
    if not rendered:
        return None
    places = None
    if wf.get("taught"):
        places = [p for p in wf.get("places") or [] if isinstance(p, dict) and isinstance(p.get("app"), str)]
        if not rendered[0].startswith("open ") or len(places) != sum(line.startswith("open ") for line in rendered):
            return None  # not as save_taught wrote it
    summary_tpl = str(wf.get("summary") or "Done.")
    try:
        summary = summary_tpl.format(**params)
    except (KeyError, ValueError):
        summary = "Done."
    return ReplayMatch(
        workflow_id=str(wf.get("id") or "workflow"),
        store=store,
        lines=rendered,
        summary=summary,
        params=params,
        places=places,
    )


class WorkflowStore(Learned):
    """Two-store Experience Replay manager (shipped generic library + local personal store)."""

    def __init__(self, cfg=None, *, shipped_path: Path | None = None, win_lang: str | None = None):
        root = getattr(cfg, "data_dir", None)
        if not isinstance(root, (str, Path)) or not str(root).strip():
            root = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "Freefall"
        super().__init__(root)
        self.shipped_path = shipped_path or SHIPPED_LIBRARY
        self.win_lang = win_lang or detect_win_lang()
        self._shipped: list[dict[str, Any]] | None = None

    def _load_shipped(self) -> list[dict[str, Any]]:
        if self._shipped is not None:
            return self._shipped
        try:
            data = json.loads(self.shipped_path.read_text(encoding="utf-8"))
            wfs = data.get("workflows") if isinstance(data, dict) else []
            self._shipped = [w for w in (wfs or []) if isinstance(w, dict)]
        except Exception:
            self._shipped = []
        return self._shipped

    def match(self, request: str, *, app: str = "", win_lang: str | None = None) -> ReplayMatch | None:
        if not isinstance(request, str) or not request.strip() or "\n" in request:
            return None
        if _READ_QUESTION_RE.search(request) or contains_sensitive(request):
            return None
        lang = (win_lang or self.win_lang).lower()
        req = request.strip()

        # Check personal verified workflows first (same Windows language), then shipped library.
        for store_name, items in (("personal", self.read_personal()), ("shipped", self._load_shipped())):
            for wf in items:
                wf_lang = str(wf.get("win_lang") or "").lower()
                if wf_lang and lang and wf_lang.split("-")[0] != lang.split("-")[0]:
                    continue
                pat = wf.get("pattern")
                if not isinstance(pat, str) or not pat:
                    continue
                try:
                    m = re.fullmatch(pat, req)
                except re.error:
                    continue
                if m:
                    hit = _render_workflow(wf, m, store_name)
                    if hit is not None:
                        return hit
        return None

    def save_trace(
        self,
        request: str,
        recipe: Recipe,
        *,
        verified: bool = False,
        app: str = "",
        app_version: str = "",
        win_lang: str | None = None,
    ) -> bool:
        """Persist a parameterized workflow ONLY from a cleanly verified run
        (verified=True, zero denials, zero confirmations, zero step errors)."""
        if not verified or recipe is None or recipe.private:
            return False
        if (
            getattr(recipe, "denials", 0) > 0
            or getattr(recipe, "confirmations", 0) > 0
            or getattr(recipe, "errors", 0) > 0
        ):
            return False
        raw_lines = getattr(recipe, "raw_lines", None) or []
        if not raw_lines:
            # Flatten steps from recipe.steps if raw_lines wasn't populated.
            raw_lines = [ln for steps in recipe.steps.values() for ln in steps]
        main_app = app or (next(iter(recipe.steps.keys()), "") if recipe.steps else "")
        wf = parameterize_trace(
            request,
            main_app,
            raw_lines,
            private=recipe.private,
            app_version=app_version,
            win_lang=win_lang or self.win_lang,
        )
        if wf is None:
            return False
        try:
            with self._locked():
                existing = self.read_personal()
                if self.taught(request.strip()) is not None:
                    return False  # the user showed how: that stays as it is
                kept = []
                for old in existing:
                    if old.get("intent", "").casefold() == wf["intent"].casefold() and old.get("app") == wf["app"]:
                        wf["verified_runs"] = int(old.get("verified_runs", 1)) + 1
                    else:
                        kept.append(old)
                self._write_personal([wf, *kept])
            return True
        except Exception:
            return False

    def save_taught(self, task: str, app: str, steps: list[str], labels: list[str],
                    places: list[dict[str, str]] | None = None) -> dict[str, Any] | None:
        """Keep a task the user showed (live/lesson.py), in the place of an older one with this name."""
        places = places or [{"app": program(app), "in": ""} for s in steps if s.startswith("open ")]
        if not steps or len(steps) > 16 or contains_sensitive(task) or not all(_validate_step_template(s) for s in steps):
            return None
        name = re.sub(r"\\?\s+", r"\\s+", re.escape(task))
        wf = {
            "schema_version": SCHEMA_VERSION,
            "id": f"taught.{program(app) or 'desktop'}",
            "intent": task,
            "pattern": rf"(?i)^(?:please\s+)?{name}(?:\s*(?:,|:|\bfor\b|\bwith\b)\s*:?\s*(?P<rest>.+?))?\s*[.!]?$",
            "app": program(app) or "desktop",
            "app_version": "",
            "win_lang": self.win_lang,
            "params": [f"p{i}" for i in range(1, len(labels) + 1)],
            "labels": labels,
            "steps": steps,
            "places": places,
            "summary": "Done.",
            "verified_runs": 0,
            "taught": True,
        }
        with self._locked():
            old = self.read_personal()
            self._write_personal([wf, *(w for w in old if str(w.get("intent", "")).casefold() != task.casefold())])
        return wf
