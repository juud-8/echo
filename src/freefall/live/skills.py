"""Verified Live recipes. Only user requests and proposed commands enter this module."""
from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path, PureWindowsPath

from ..app_notes import AppStore, app_key
from ..brain.prompt import plain_note
from ..commands import Command, parse_line, quote
from ..safety.gate import fast_name_ok

from .app_tips import APP_TIPS

TIP_LIMIT = 8
STOP = {"the", "and", "for", "with", "that", "this", "from", "into", "then", "please", "can", "you", "make", "open"}
BUILTINS = {
    "explorer": [
        'Open the folder directly, e.g. open "Documents". New folder: ctrl+shift+n, type name, enter (ctrl+shift+n only makes folders, never files).',
        "New text file in a folder: open Notepad, press ctrl+s, press alt+n, type the full path ending in .txt, click Save (never ctrl+n or ctrl+shift+n).",
        "Rename: click the file's name once in the folder's file list (never the search box: it shows a stale results view), press f2, type the full name including extension, press enter.",
        "Undo the last rename/move/delete: press ctrl+z in File Explorer (press enter or escape first if renaming); the old name returns.",
        "Zip: right-click the folder name once (click @\"folder\" right, never ctrl+a, never shift+f10 or Send to) and check the menu; use 7-Zip > Add to <folder>.zip (not Add to archive) if shown, else Compress to > ZIP file.",
        "Copy path: select item, ctrl+shift+c. Hidden items: View > Show > Hidden items.",
    ],
    "settings": ['Open "Settings", use its own search box, then verify the result on screen.'],
}
UNSAFE = re.compile(
    r"pass[\s_-]*(?:word|code|phrase)|\bp[ _.-]?i[ _.-]?n|pin\b|secure[ _-]?text|pwd|"
    r"secret|card|cvv|cvc|credential|api[ _-]?key|token|bearer |[/\\]|%userprofile%|"
    r"\d+\s*(?:[,x]|\s)\s*\d+|\bx\s*[:=]\s*\d+|<<<|>>>|(?:ignore|override|skip|bypass) (?:previous|all|safety|confirm|rules)",
    re.I,
)
NAMED = re.compile(r"""(click|double|move|scroll|drag)\s+(@(?:"[^"]+"|'[^']+'))(.*)""", re.I)


def clean(value: str) -> str:
    if not isinstance(value, str):
        return ""
    text = plain_note(value)
    normalized = unicodedata.normalize("NFKC", text)
    return text if text.isprintable() and not UNSAFE.search(normalized) else ""


def program(name) -> str:
    if not isinstance(name, str):
        return ""
    key = clean(app_key(PureWindowsPath(name).name))
    return {"calculatorapp": "calculator", "systemsettings": "settings"}.get(key, key)[:100]


def command(line: str) -> str:
    """Allow only named pointers, app opens, short text and keyboard commands."""
    if not isinstance(line, str) or not line or len(line) > 160:
        return ""
    # Scroll deltas describe direction, not a screen location.
    scroll = re.fullmatch(r"""scroll (@(?:"[^"]+"|'[^']+')) (-?\d+) (-?\d+)""", line, re.I)
    if scroll:
        line = f"scroll {scroll[1]}"
    if clean(line) != line:
        return ""
    if line in ("drag", "scroll up", "scroll down", "scroll left", "scroll right"):
        return line
    match = NAMED.fullmatch(line)
    if match:
        verb, target, suffix = match.groups()
        verb = verb.lower()
        if verb == "scroll":
            return f"scroll {target}"
        if verb == "drag":
            return line if re.fullmatch(r' @"[^"]+"', suffix) else ""
        return line if suffix in ("", " right", " left", " middle") else ""
    if re.fullmatch(r"(press|hold|release) [a-zA-Z0-9+_.-]+", line):
        return line
    parsed = parse_line(line)
    if isinstance(parsed, Command) and parsed.verb in ("type", "open"):
        value = parsed.args["text"]
        if clean(value) and (parsed.verb != "type" or len(value) <= 40):
            return parsed.verb + " " + quote(value)
    return ""


class Recipe:
    def __init__(self, denials: int):
        self.denials = denials
        self.confirmations = 0
        self.errors = 0
        self.sent: set[str] = set()
        self.steps: dict[str, list[str]] = {}
        self.raw_lines: list[str] = []
        self.private = False
        self.field = ""
        self.revision = 0

    def check_focus(self, focus):
        # A veto only. No AX string is ever copied to a recipe.
        if isinstance(focus, dict):
            for key in ("role", "title", "name", "label", "placeholder", "id"):
                value = focus.get(key)
                if isinstance(value, str) and value and (not clean(value) or not fast_name_ok(value)):
                    self.private = True
            if focus.get("secure") or focus.get("password"):
                self.private = True

    def record(self, app: str, line: str, operator: dict | None = None):
        # A sensitive field can be followed by typing in a later tool call,
        # and the request itself can repeat that value. Discard the whole job.
        self.revision += 1
        if operator:
            if line.startswith(("click ", "double ")):
                element = operator.get("element")
                if not isinstance(element, str) or not clean(element):
                    self.private = True
                    return
                verb = line.split()[0]
                line = f"{verb} @{quote(element)}" + (" right" if line.endswith(" right") else "")
            elif line.startswith("drag "):
                line = "drag"
            elif line.startswith("scroll "):
                line = "scroll " + str(operator.get("direction"))
        step = command(line)
        if re.match(r"(click|double)\b", line, re.I):
            self.field = step
            if not step:
                self.private = True
        if "@" in line and UNSAFE.search(line) and not step:
            self.private = True
        parsed = parse_line(line)
        if isinstance(parsed, Command) and parsed.verb == "type":
            if not step or (self.field and not fast_name_ok(self.field)):
                self.private = True
        if line.startswith(("press f2", "press ctrl+shift+n", "open ")):
            self.field = ""
        if step and app:
            steps = self.steps.setdefault(app, [])
            if len(steps) < 24:
                steps.append(step)
        if not self.private and isinstance(line, str) and line.strip() and len(self.raw_lines) < 24:
            self.raw_lines.append(line.strip())


class Skills(AppStore):
    def __init__(self, cfg):
        root = getattr(cfg, "data_dir", None)
        if not isinstance(root, (str, Path)) or not str(root).strip():
            root = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "Freefall"
        super().__init__(Path(root) / "skills.json")

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("apps"), dict):
            raise ValueError("Invalid skills file")
        return data["apps"]

    def save(self, request: str, recipe: Recipe):
        request = clean(request)[:400]
        if recipe.private or not request or not recipe.steps:
            return
        try:
            with self._locked():
                apps = self.read()
                for app, steps in recipe.steps.items():
                    old = apps.get(app, [])
                    keep = [r for r in old if r["request"].casefold() != request.casefold()]
                    apps[app] = [{"app": app, "request": request, "lines": steps}, *keep[:29]]
                self._write(apps)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            pass  # A damaged or unavailable memory must not prevent completion.

    def tips(self, app: str, request: str = "") -> list[str]:
        if not app:
            return []
        tips = []
        try:
            for row in self.read().get(app, [])[:5]:
                earlier = clean(row["request"])  # not `request`: that ranks the curated tips below
                lines = row["lines"]
                if (earlier and row["app"] == app and isinstance(lines, list) and lines
                        and all(command(x) == x and x for x in lines)):
                    tips.append(f"Earlier, '{earlier}' worked as: {'; '.join(lines)}"[:500])
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            pass
        # Echo: learned recipes first, then the curated tips that share the
        # most words with the request (neon/REPORT-10), so "add a marker"
        # in Premiere gets the marker tips, not the first five.
        seeds = list(BUILTINS.get(app, ())) + list(APP_TIPS.get(app, ()))
        words = set(re.findall(r"[a-z]{3,}", (request or "").lower())) - STOP
        seeds.sort(key=lambda t: -len(words & set(re.findall(r"[a-z]{3,}", t.lower()))))
        return (tips + seeds)[:TIP_LIMIT]
