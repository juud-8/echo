"""Portable, privacy-preserving per-app UIA Route Maps (BRIEF-20 #2).

Two strictly separated stores:
  1. Shipped library (`app_maps_library.json`, in-repo): generic, reviewed
     UIA navigation routes and structural control names for common Windows apps.
  2. Personal store (`<data_dir>/app_maps.json`, local PC only, gitignored,
     never uploaded): automatically learns generic structural UIA controls
     (buttons, tabs, menus) observed during verified sessions.

Design guarantees:
  - Strictly UIA names & structural roles only — NEVER pixel coordinates,
    screen sizes, document/file names, typed user text, emails, or secrets.
  - Tagged with `app`, `app_version`, `win_lang`, and `schema_version`.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from ..app_notes import AppStore
from ..safety.gate import fast_name_ok
from .skills import program
from .workflows import SCHEMA_VERSION, contains_sensitive, detect_win_lang

SHIPPED_APP_MAPS = Path(__file__).with_name("app_maps_library.json")

# Only structural chrome/navigation roles may be learned into the personal App Map
# (never document text, list items, filenames, or user input values).
_STRUCTURAL_ROLES = frozenset({
    "AXButton",
    "AXMenuItem",
    "AXMenuBarItem",
    "AXTab",
    "AXTabGroup",
    "AXCheckBox",
    "AXRadioButton",
    "AXPopUpButton",
})
# Reject labels that look like user content, file paths, extensions, URLs, or numbers.
_NON_GENERIC_LABEL_RE = re.compile(
    r"[/\\:@]|https?://|\.[a-z0-9]{2,4}\b|\d{3,}|%userprofile%",
    re.I,
)
_APP_ALIASES = {
    "obs": "obs64",
    "obs32": "obs64",
    "obs studio": "obs64",
    "visual studio code": "code",
    "file explorer": "explorer",
    "microsoft edge": "msedge",
    "edge": "msedge",
    "systemsettings": "settings",
    "paint": "mspaint",
    "task manager": "taskmgr",
}


def canonical_app(name: str | None) -> str:
    key = program(name or "")
    return _APP_ALIASES.get(key, key)


def _clean_structural_control(c: dict) -> tuple[str, str] | None:
    if not isinstance(c, dict):
        return None
    role = str(c.get("role") or "").strip()
    if role not in _STRUCTURAL_ROLES:
        return None
    label = ""
    for k in ("title", "label"):
        v = c.get(k)
        if isinstance(v, str) and v.strip():
            label = " ".join(v.strip().split())
            break
    if not label or len(label) < 2 or len(label) > 32:
        return None
    if _NON_GENERIC_LABEL_RE.search(label) or contains_sensitive(label) or not fast_name_ok(label):
        return None
    return role, label


class AppMapStore(AppStore):
    """Two-store per-app UIA route and structural control map."""

    def __init__(self, cfg=None, *, shipped_path: Path | None = None, win_lang: str | None = None):
        root = getattr(cfg, "data_dir", None)
        if not isinstance(root, (str, Path)) or not str(root).strip():
            root = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "Freefall"
        super().__init__(Path(root) / "app_maps.json")
        self.shipped_path = shipped_path or SHIPPED_APP_MAPS
        self.win_lang = win_lang or detect_win_lang()
        self._shipped: dict[str, dict[str, Any]] | None = None

    def _load_shipped(self) -> dict[str, dict[str, Any]]:
        if self._shipped is not None:
            return self._shipped
        try:
            data = json.loads(self.shipped_path.read_text(encoding="utf-8"))
            apps = data.get("apps") if isinstance(data, dict) else {}
            self._shipped = {k: v for k, v in (apps or {}).items() if isinstance(v, dict)}
        except Exception:
            self._shipped = {}
        return self._shipped

    def read_personal(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except Exception:
            return {}
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
            return {}
        apps = data.get("apps")
        return {k: v for k, v in apps.items() if isinstance(v, dict)} if isinstance(apps, dict) else {}

    def _write_personal(self, apps: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "store": "personal",
            "apps": apps,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def hints(self, app: str, request: str = "", *, win_lang: str | None = None, limit: int = 2) -> list[str]:
        """Return compact 'Known routes' hints for the planner (zero personal data)."""
        key = canonical_app(app)
        if not key:
            return []
        lang = (win_lang or self.win_lang).lower().split("-")[0]
        routes: list[str] = []
        for entry in (self.read_personal().get(key), self._load_shipped().get(key)):
            if not isinstance(entry, dict):
                continue
            elang = str(entry.get("win_lang") or "").lower().split("-")[0]
            if elang and lang and elang != lang:
                continue
            for r in entry.get("routes") or []:
                if isinstance(r, str) and r.strip() and not contains_sensitive(r) and r not in routes:
                    routes.append(r.strip())
        if not routes:
            return []
        words = set(re.findall(r"[a-z]{3,}", (request or "").lower()))
        routes.sort(key=lambda r: -len(words & set(re.findall(r"[a-z]{3,}", r.lower()))))
        return [f"Known route ({key}): {r}" for r in routes[:limit]]

    def observe_uia(
        self,
        app: str,
        cands: list[dict] | None,
        *,
        app_version: str = "",
        win_lang: str | None = None,
    ) -> int:
        """Record generic structural UIA controls (buttons/menus/tabs only) for `app`
        into the local personal App Map store. Returns count of newly added controls."""
        key = canonical_app(app)
        if not key or not cands:
            return 0
        observed: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for c in cands:
            clean = _clean_structural_control(c)
            if clean is not None and clean not in seen:
                seen.add(clean)
                observed.append({"role": clean[0], "name": clean[1]})
            if len(observed) >= 32:
                break
        if not observed:
            return 0
        try:
            with self._locked():
                apps = self.read_personal()
                cur = apps.get(key) or {
                    "app": key,
                    "app_version": str(app_version or "")[:40],
                    "win_lang": win_lang or self.win_lang,
                    "routes": [],
                    "controls": [],
                }
                existing = {
                    (str(x.get("role", "")), str(x.get("name", "")))
                    for x in (cur.get("controls") or [])
                    if isinstance(x, dict)
                }
                added = 0
                ctrl_list = list(cur.get("controls") or [])
                for item in observed:
                    pair = (item["role"], item["name"])
                    if pair not in existing and len(ctrl_list) < 48:
                        existing.add(pair)
                        ctrl_list.append(item)
                        added += 1
                if added == 0:
                    return 0
                cur["controls"] = ctrl_list
                if app_version:
                    cur["app_version"] = str(app_version)[:40]
                cur["win_lang"] = win_lang or self.win_lang
                apps[key] = cur
                self._write_personal(apps)
                return added
        except Exception:
            return 0
