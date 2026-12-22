"""Resolve a spoken target ("the search field", "the second result") to a point.

Order, cheapest first:
1. the accessibility tree from the client (zero model cost, a few ms);
2. a grounding model on the newest frame (configurable: Gemini computer use,
   any vision model through a provider spec, or a local MLX/LM Studio server
   through `openai-compatible:` / `lmstudio:`).

The live model never sends raw coordinates it is unsure of: it names the
target and this module finds it.
"""

from __future__ import annotations

import httpx

import asyncio
from collections import OrderedDict
from difflib import SequenceMatcher
import hashlib
import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..capture.ring import FrameRing
from ..commands import POINTER, Command, parse_line
from ..elements import ElementStore, ElementTable
from ..providers.base import Message
from ..types import Frame
from .pending import same_patch
from .screen_stream import ClickPrewarm

log = logging.getLogger("freefall.live.resolve")

TEXT_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}
BUTTON_ROLES = {
    "AXButton",
    "AXMenuButton",
    "AXPopUpButton",
    "AXLink",
    "AXCheckBox",
    "AXRadioButton",
    "AXTab",
    "AXMenuItem",
}
ROLE_WORDS: dict[str, set[str]] = {
    "field": TEXT_ROLES,
    "box": TEXT_ROLES,
    "input": TEXT_ROLES,
    "textbox": TEXT_ROLES,
    "searchbox": TEXT_ROLES,
    "bar": TEXT_ROLES,
    "campo": TEXT_ROLES,
    "cuadro": TEXT_ROLES,
    "button": BUTTON_ROLES,
    "boton": BUTTON_ROLES,
    "link": {"AXLink"},
    "enlace": {"AXLink"},
    "checkbox": {"AXCheckBox"},
    "tab": {"AXTab", "AXRadioButton"},
    "pestana": {"AXTab", "AXRadioButton"},
    "menu": {"AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXMenuBarItem"},
}
ORDINALS = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
    "fifth": 5,
    "5th": 5,
    "sixth": 6,
    "6th": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
    "last": -1,
}
STOP = {
    "the",
    "a",
    "an",
    "on",
    "in",
    "of",
    "to",
    "at",
    "for",
    "please",
    "that",
    "this",
    "it",
    "one",
    "item",
    "element",
    "named",
    "called",
    "labeled",
    "with",
    "list",
    "page",
    "screen",
    "window",
    "click",
    "open",
    "press",
    "tap",
    # Spanish / European prepositions & articles so "Opciones de formato" never
    # matches "Más opciones de envío" via shared preposition "de".
    "de",
    "del",
    "la",
    "el",
    "lo",
    "las",
    "un",
    "una",
    "uno",
    "en",
    "por",
    "para",
    "con",
    "sin",
    "al",
    "su",
    "mi",
    "tu",
    "e",
    "y",
    "o",
    "le",
    "du",
    "et",
    "der",
    "die",
    "da",
    "und",
    "mit",
    "von",
    "zu",
}
# Generic UI qualifier words (EN + ES) that must NEVER carry a partial match alone
# when the distinguishing words differ (e.g. "Opciones de formato" vs "Más opciones de envío",
# or "Formatting options" vs "More send options").
GENERIC_UI_WORDS = frozenset({
    "option",
    "opcione",
    "opcion",
    "more",
    "ma",
    "mas",
    "setting",
    "ajuste",
    "configuracion",
    "tool",
    "herramienta",
    "action",
    "accione",
    "accion",
    "show",
    "mostrar",
    "hide",
    "ocultar",
    "view",
    "vista",
    "other",
    "otro",
    "otra",
    "extra",
    "icon",
    "icono",
    "panel",
    "barra",
    "dialog",
    "dialogo",
    "control",
    "section",
    "seccion",
})
# Echo: the Windows client names element roles plainly (uia.rs role());
# the matcher speaks macOS AX roles, so Windows candidates are mapped first.
WINDOWS_ROLES = {
    "button": "AXButton",
    "field": "AXTextField",
    "combobox": "AXComboBox",
    "link": "AXLink",
    "tab": "AXTab",
    "menuitem": "AXMenuItem",
    "cell": "AXCell",
    "row": "AXRow",
    "checkbox": "AXCheckBox",
    "radio": "AXRadioButton",
    "slider": "AXSlider",
    "text": "AXStaticText",
    "image": "AXImage",
    "document": "AXTextArea",
    "group": "AXGroup",
    "window": "AXWindow",
}


def mac_roles(candidates: list[dict]) -> list[dict]:
    """Candidates with Windows role names given their AX equivalents."""
    # The Windows role is kept as win_role: "document" (a web page) must stay
    # distinct from text areas for the in-page tie-break in match_ax (BRIEF-13).
    return [
        {**c, "role": WINDOWS_ROLES[c["role"]], "win_role": c["role"]}
        if isinstance(c.get("role"), str) and c["role"] in WINDOWS_ROLES else c
        for c in candidates
    ]


INTERACTIVE = (
    TEXT_ROLES | BUTTON_ROLES | {"AXCell", "AXRow", "AXMenuBarItem", "AXDisclosureTriangle", "AXImage", "AXStaticText"}
)


def words(text: str) -> list[str]:
    # Fold Unicode diacritics (e.g. "Más opciones de envío" -> "mas opcione de envio")
    # so accented Spanish/European words are never split into fragments.
    folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", (text or "").lower())
        if unicodedata.category(ch) != "Mn"
    )
    out = []
    for w in re.findall(r"[a-z0-9]+", folded):
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


@dataclass
class Found:
    x: int
    y: int
    label: str
    via: str  # "ax" | "grounder:<name>"
    ms: float
    score: float = 1.0
    role: str = ""
    source: Frame | None = None
    job_id: int = 0
    foreground: tuple = ()
    element: dict | None = None

    @property
    def frame_seq(self):
        return self.source.seq if self.source else None

    @property
    def window(self):
        return self.source.meta.get("window") if self.source else None

    def as_dict(self) -> dict[str, Any]:
        return {"x": self.x, "y": self.y, "label": self.label, "via": self.via, "ms": round(self.ms, 1)}


# What the Windows client lists as the value of a switch, checkbox, tab or radio button.
STATES = frozenset({"on", "off", "partly on", "selected", "not selected"})


def candidate_text(c: dict) -> str:
    # A state is no name: "Office" matched every switch that was "off", "Notes" every tab "not selected".
    keys = ("title", "label", "placeholder", "id", *(() if c.get("value") in STATES else ("value",)))
    return " ".join(str(c.get(k) or "") for k in keys)


def describe(c: dict) -> str:
    name = next((c[k] for k in ("title", "label", "placeholder", "id") if c.get(k)), "")
    return f"{c.get('role', '')} '{name}'".strip()


def _token_credit(w: str, cw: set[str]) -> float:
    if w in cw or any(x.startswith(w) or w.startswith(x) for x in cw if len(x) > 2):
        return 1.0
    if len(w) >= 4:
        for x in cw:
            if len(x) >= 4 and abs(len(x) - len(w)) <= 2 and SequenceMatcher(None, w, x).ratio() >= 0.86:
                return 0.85
    return 0.0


def score_candidate(target_words: list[str], roles: set[str] | None, c: dict) -> float:
    cw = set(words(candidate_text(c)))
    if not target_words:
        s = 0.6 if roles else 0.0
    else:
        significant = [w for w in target_words if w not in GENERIC_UI_WORDS]
        if significant:
            sig_hit = sum(_token_credit(w, cw) for w in significant)
            # Never match solely on a shared generic word ("opciones", "options", "more")
            # when none of the distinguishing words match ("formato" vs "envio").
            if sig_hit <= 0.0:
                return 0.0
            # Require all distinguishing words on 2-word significant targets (e.g. "7-Zip"
            # must not match "Echo Zip Test"), or >=75% on 3+ significant words.
            min_sig_ratio = 0.75 if len(significant) >= 3 else 0.85
            if (sig_hit / len(significant)) < min_sig_ratio:
                return 0.0
        elif len(target_words) >= 2:
            # All words are generic qualifiers (e.g. "More tools" vs "More options"):
            # require every word to match so "More tools" never matches "More options".
            gen_hit = sum(_token_credit(w, cw) for w in target_words)
            if gen_hit < len(target_words) - 0.15:
                return 0.0
        hit = sum(_token_credit(w, cw) for w in target_words)
        s = hit / len(target_words)
    role = c.get("role", "")
    if roles:
        s = s + 0.3 if role in roles else s * 0.5
    if role == "AXStaticText":
        s *= 0.8
    elif role not in INTERACTIVE:
        s *= 0.6
    if c.get("w", 1) <= 0 or c.get("h", 1) <= 0:
        s = 0.0
    return min(s, 1.0)


def match_ax(target: str, candidates: list[dict], threshold: float = 0.5) -> tuple[dict, float] | None:
    """Best AX candidate for a description, with ordinals ("second result")."""
    toks = words(target)
    ordinal = next((ORDINALS[t] for t in toks if t in ORDINALS), None)
    roles: set[str] | None = None
    for t in toks:
        if t in ROLE_WORDS:
            roles = (roles or set()) | ROLE_WORDS[t]
    content = [t for t in toks if t not in STOP and t not in ORDINALS and t not in ROLE_WORDS]
    named = candidates
    if toks and not content and roles is None:
        # "One" in Calculator, "Open", "Last": words that say nothing in a longer
        # description can be a whole name, and count only as that.
        content, ordinal, whole = toks, None, " ".join(toks)
        named = [c for c in candidates if any(" ".join(words(str(c.get(k) or ""))) == whole for k in ("title", "label", "placeholder"))]
    scored = [(score_candidate(content, roles, c), c) for c in named]
    scored = [(s, c) for s, c in scored if s > 0]
    if not scored:
        return None
    best = max(s for s, _ in scored)
    if best < threshold:
        return None
    if ordinal is None:
        # Equal matches: what sits in an open menu, popover, sheet or dialog
        # wins (it is on top; the one behind may be covered), then (Echo) one
        # inside a web page over the browser's own button of the same name
        # (Edge's toolbar "Sign in" opened a Windows PIN prompt instead of the
        # page's Sign in, 2026-12-17), then the higher.
        docs = [d for d in candidates
                if (d.get("role") in ("document", "AXWebArea") or d.get("win_role") == "document") and d.get("w", 0) > 0]

        def in_page(c: dict) -> bool:
            if c in docs:
                return False
            x, y = c.get("x", 0) + c.get("w", 0) / 2, c.get("y", 0) + c.get("h", 0) / 2
            return any(d["x"] <= x <= d["x"] + d["w"] and d["y"] <= y <= d["y"] + d.get("h", 0) for d in docs)

        full_want = " ".join(t for t in toks if t not in ORDINALS and t not in ROLE_WORDS)
        stripped_want = " ".join(content)

        def exact(c: dict) -> int:
            # "Send to" (full_want) strictly beats "Send" (stripped_want), and
            # "Password" beats "Manage your passwords".
            best_eq = 0
            for k in ("title", "label", "placeholder"):
                norm = " ".join(words(str(c.get(k) or "")))
                if not norm:
                    continue
                if full_want and norm == full_want:
                    return 2
                if stripped_want and norm == stripped_want:
                    best_eq = 1
            return best_eq

        significant = [w for w in content if w not in GENERIC_UI_WORDS]

        def all_significant(c: dict) -> bool:
            if not significant:
                return True
            cw = set(words(candidate_text(c)))
            return all(_token_credit(w, cw) >= 0.85 for w in significant)

        def rank(sc):
            s, c = sc
            in_overlay = bool(c.get("layer")) or bool(c.get("dialog")) or c.get("role") == "AXMenuItem"
            eq = exact(c)
            return eq == 2, all_significant(c), s, in_overlay, eq, in_page(c)

        winner = max(scored, key=lambda sc: (*rank(sc), -sc[1].get("y", 0)))
        s, c = winner
        # saadkamal/opensky app/controls/map.js: don't guess between duplicate
        # Windows targets. Preserve menu/page priority and explicit ordinals.
        # Collapse spatially-overlapping nodes of the SAME control (e.g. a Win32/Qt
        # Save/Cancel button and its overlapping inner text/pane within 35 px) so
        # standard buttons resolve via UIA in ~15 ms instead of falling back to vision.
        if c.get("win_role"):
            priority = rank(winner)
            ties = [other for other in scored if other is not winner and rank(other) == priority]
            if ties:
                wx = c.get("x", 0) + c.get("w", 0) / 2
                wy = c.get("y", 0) + c.get("h", 0) / 2
                def _same_spot(oc: dict) -> bool:
                    ox = oc.get("x", 0) + oc.get("w", 0) / 2
                    oy = oc.get("y", 0) + oc.get("h", 0) / 2
                    return abs(wx - ox) <= 35 and abs(wy - oy) <= 35
                if not all(_same_spot(oc) for _, oc in ties):
                    return None
                # Prefer an interactive button/menuitem among overlapping nodes of the same control.
                cluster = [winner, *ties]
                winner = max(
                    cluster,
                    key=lambda sc: (sc[1].get("role", "") in BUTTON_ROLES, sc[1].get("role", "") != "AXStaticText"),
                )
                s, c = winner
        return c, s
    # Ordinals: among good matches, keep the most common role (rows of
    # results rather than the heading that also says "results"), then count
    # in reading order.
    group = [(s, c) for s, c in scored if s >= best - 0.15]
    counts: dict[str, int] = {}
    for _, c in group:
        counts[c.get("role", "")] = counts.get(c.get("role", ""), 0) + 1
    role = max(counts, key=lambda r: (counts[r], r in INTERACTIVE and r != "AXStaticText"))
    group = sorted(
        (c for _, c in group if c.get("role", "") == role), key=lambda c: (round(c.get("y", 0) / 8), c.get("x", 0))
    )
    if not group:
        return None
    i = len(group) - 1 if ordinal == -1 else ordinal - 1
    if i >= len(group):
        return None
    return group[i], best


# A local click server that failed (refused, timed out, crashed) is skipped for
# this long, then tried again: llama-server starts on demand and may still be
# loading on the first click, so one failure must not cost the whole session.
LOCAL_RETRY_S = 30.0


class _LocalCooldown:
    _down_until = 0.0

    @property
    def _down(self) -> bool:
        return time.monotonic() < self._down_until

    @_down.setter
    def _down(self, value: bool) -> None:
        self._down_until = time.monotonic() + LOCAL_RETRY_S if value else 0.0


class HoloGrounder(_LocalCooldown):
    """Locate a target with Holo4's normalized click tool."""

    def __init__(self, spec: str, *, transport=None, zoom=True, confidence=0.85, fallback=None):
        self.zoom = zoom
        self.capture_crop = None
        self.confidence = confidence
        self.name = spec
        self.calls = 0
        self.transport = transport
        self.fallback = fallback
        self._down = False

    async def locate(self, target: str, frame: Frame) -> tuple[int, int] | None:
        pt = None if self._down else await self._locate_local(target, frame)
        if pt is None and self.fallback is not None:
            return await self.fallback.locate(target, frame)
        return pt

    async def _locate_local(self, target: str, frame: Frame) -> tuple[int, int] | None:
        from . import holo

        prompt = f"Click the {target}."
        scores = [] if self.zoom else None
        try:
            async with holo.client(self.name, self.transport) as client:
                self.calls += 1
                _, args = await holo.request(client, [holo.screen(frame, prompt)], [holo.CLICK], scores=scores)
                first = holo.point(frame, args["x"], args["y"])
                small = holo.SMALL_TARGET.search(target) or holo.SMALL_TARGET.search(args["element"])
                if not self.zoom or not (small or (scores and scores[0] < self.confidence)):
                    return first
                detail = None
                if self.capture_crop:
                    from .owl import _crop_rect

                    detail = await self.capture_crop(frame, _crop_rect(*first, frame.width, frame.height, "default"))
                if detail:
                    from io import BytesIO

                    buf = BytesIO()
                    detail.image.save(buf, "JPEG", quality=95, subsampling=0)
                    crop = Frame(buf.getvalue(), *detail.image.size, frame.t)
                    left = top = 0
                elif frame.width <= 1280 and frame.height <= 720:
                    return first
                else:
                    crop, left, top = holo.native_crop(frame, *first)
                self.calls += 1
                _, refined = await holo.request(client, [holo.screen(crop, prompt)], [holo.CLICK])
                x, y = holo.point(crop, refined["x"], refined["y"])
                if detail:
                    from .crop import pixel

                    return pixel(frame, detail.project(refined["x"] / 1000, refined["y"] / 1000))
                return left + x, top + y
        except Exception:
            self._down = True
            return None


class OwlGrounder(_LocalCooldown):
    """Locate a target with GUI-Owl-1.5 on a local llama.cpp server ("owl:http://host:port/v1")."""

    def __init__(self, spec: str, *, transport=None, zoom=True, fallback=None):
        self.name = spec
        self.capture_crop = None
        self.warmer = ClickPrewarm("owl", spec.removeprefix("owl:"), transport, zoom)
        self.calls = 0
        self.zoom = zoom
        self.transport = transport
        self.fallback = fallback
        self._down = False

    async def locate(self, target: str, frame: Frame) -> tuple[int, int] | None:
        from . import owl

        pt = None
        if not self._down:
            self.warmer.stop()
            self.calls += 1
            try:
                async with httpx.AsyncClient(
                    base_url=self.name.removeprefix("owl:"),
                    timeout=httpx.Timeout(8.0, connect=0.5),
                    transport=self.transport,
                    trust_env=False,
                ) as client:
                    pt = await owl.locate(
                        client, frame, target, zoom=self.zoom, capture_crop=self.capture_crop, observe=self.warmer.observe
                    )
            except Exception:
                self._down = True
                pt = None
        if pt is None and self.fallback is not None:
            return await self.fallback.locate(target, frame)
        return pt


MINICPM_DEFAULT_CONFIDENCE = 0.145


def _early_patch_stable(source, latest, x: int, y: int, *, max_delta: int = 24, max_drift: float = 0.008) -> bool:
    """Drift-tolerant local patch check for speculative early-grounder reuse
    (adapted from web-casa/divemakeup `PatchMatches`: <=0.8% pixels drifting by
    >24 channel units). Keeps `pending.same_patch` strict for dispatch safety."""
    if same_patch(source, latest, x, y):
        return True
    if source is None or latest is None or source.seq > latest.seq:
        return False
    if (source.width, source.height) != (latest.width, latest.height):
        return False
    if any(
        source.meta.get(k) != latest.meta.get(k)
        for k in ("display", "region", "scale", "window", "hold_generation")
    ):
        return False
    try:
        from io import BytesIO
        from PIL import Image

        x0 = max(0, x - 16)
        y0 = max(0, y - 16)
        x1 = min(source.width, x + 17)
        y1 = min(source.height, y + 17)
        if x1 <= x0 or y1 <= y0:
            return False
        box = (x0, y0, x1, y1)
        with Image.open(BytesIO(source.jpeg)) as a, Image.open(BytesIO(latest.jpeg)) as b:
            ba = a.crop(box).convert("RGB").tobytes()
            bb = b.crop(box).convert("RGB").tobytes()
        n_px = len(ba) // 3
        if n_px <= 0 or len(ba) != len(bb):
            return False
        drifted = 0
        for i in range(0, len(ba), 3):
            if (
                abs(ba[i] - bb[i]) > max_delta
                or abs(ba[i + 1] - bb[i + 1]) > max_delta
                or abs(ba[i + 2] - bb[i + 2]) > max_delta
            ):
                drifted += 1
        return (drifted / n_px) <= max_drift
    except Exception:
        return False


class SwoopGrounder(_LocalCooldown):
    """Echo: our own trained click models on a local llama.cpp server:
    "swoop:http://host:port" (Swooplet-Omni-2B) or "minicpm:http://host:port/v1"
    (MiniCPM-o with the click LoRA on for these requests only)."""

    def __init__(self, spec: str, *, transport=None, zoom=True, confidence: float | None = None, fallback=None):
        self.kind, _, self.url = spec.partition(":")
        if confidence is None:
            if self.kind == "minicpm":
                import os

                self.confidence = float(os.environ.get("ECHO_MINICPM_CONFIDENCE", str(MINICPM_DEFAULT_CONFIDENCE)))
            else:
                self.confidence = 0.85
        else:
            self.confidence = confidence
        self.name = spec
        self.capture_crop = None
        self.warmer = ClickPrewarm(self.kind, self.url, transport, zoom) if self.kind == "minicpm" else None
        self.calls = 0
        self.zoom = zoom
        self.transport = transport
        self.fallback = fallback
        self._down = False
        self.down = False  # the last lookup got no answer from the server (not "it is not there")

    async def locate(self, target: str, frame: Frame) -> tuple[int, int] | None:
        from . import swoop

        pt = None
        self.down = False
        if not self._down:
            if self.warmer:
                # Reuse the exact KV-cached frame (or briefly await a >65%-done matching
                # prewarm) so llama-server hits 100% prompt cache (~17 ms vs 1,100 ms cold).
                warm = await self.warmer.await_matching_warm_frame(frame)
                if warm is not None:
                    frame = warm
                self.warmer.stop()
            self.calls += 1
            try:
                async with httpx.AsyncClient(
                    base_url=self.url, timeout=httpx.Timeout(8.0, connect=0.5),
                    transport=self.transport, trust_env=False,
                ) as client:
                    if self.kind == "minicpm":
                        pt = await swoop.minicpm_locate(
                            client, frame, target, zoom=self.zoom, confidence=self.confidence,
                            capture_crop=self.capture_crop, observe=self.warmer.observe,
                        )
                    else:
                        pt = await swoop.swoop_locate(client, frame, target, zoom=self.zoom, capture_crop=self.capture_crop)
            except httpx.HTTPError as exc:
                self._down = True
                log.warning("click finder: no answer for %r: %s", target[:60], type(exc).__name__)
            except Exception:
                self._down = True
                log.exception("click finder failed on %r", target[:60])
        if pt is None and self.fallback is not None:
            return await self.fallback.locate(target, frame)
        self.down = pt is None and self._down
        return pt


class ProviderGrounder:
    """Ask a vision model for one `click X Y` line on the newest frame.

    Works with `gemini-computer-use:<model>` (native computer-use actions on
    a 0-999 grid, mapped back to frame pixels by the adapter), any provider
    that takes images, and local servers (MLX via `mlx_vlm.server` or LM
    Studio) through `openai-compatible:` / `lmstudio:` specs.
    """

    def __init__(self, spec: str, config):
        from ..providers import get_provider

        self.spec = spec
        self.provider = get_provider(spec, config)
        self.name = spec
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    async def locate(self, target: str, frame: Frame) -> tuple[int, int] | None:
        from ..commands import GRID, NORM1000, coordinate_space, grid_to_frame

        grid = coordinate_space(self.provider) == NORM1000  # e.g. Gemini models point on a 0-1000 grid
        units = (
            f"on a 0-{GRID} grid (0 0 top-left, {GRID} {GRID} bottom-right)"
            if grid
            else f"in screenshot pixels (the screenshot is {frame.width}x{frame.height})"
        )
        prompt = (
            f"Click the center of: {target}.\n"
            f'Reply with exactly one line `click X Y` {units}, or `say "not found"` if it is not visible.'
        )
        msgs = [
            Message("system", "You are a GUI grounding model. Output one command line only."),
            Message("user", prompt),
        ]
        text = ""
        self.calls += 1
        async for chunk in self.provider.stream(msgs, images=[frame], max_tokens=200):
            text += chunk
        t = getattr(self.provider, "timing", None)
        self.input_tokens += getattr(t, "input_tokens", 0) or 0
        self.output_tokens += getattr(t, "output_tokens", 0) or 0
        for line in text.splitlines():
            if grid:
                p = parse_line(line, width=GRID + 1, height=GRID + 1)
                p = grid_to_frame(p, frame.width, frame.height) if isinstance(p, Command) else p
            else:
                p = parse_line(line, width=frame.width, height=frame.height)
            if isinstance(p, Command) and p.verb in POINTER and "x" in p.args:
                return int(p.args["x"]), int(p.args["y"])
        return None


AxQuery = Callable[[], Awaitable[list[dict] | None]]
AX_POLL_S = 0.25


class Resolver:
    """Tiers: AX fuzzy match (free, ms) -> a choice question over the numbered
    AX table (Decisions API, text only) -> pixel grounder on the frame."""

    def __init__(
        self,
        ax_query: AxQuery | None,
        grounder: ProviderGrounder | HoloGrounder | None,
        frame: Callable[[], Frame | None],
        chooser=None,
        max_choices: int = 40,
        *,
        elements: ElementStore | None = None,
        ring: FrameRing | None = None,
    ):
        self.ax_query = ax_query
        self.elements = elements
        self.ring = ring  # a changed frame wakes a pending AX retry
        self.grounder = grounder
        self.frame = frame
        self.chooser = chooser  # a Decider; None disables the choice tier
        self.max_choices = max_choices
        self.stats = {"ax": 0, "ax_choice": 0, "grounder": 0, "miss": 0}
        self.last_cands: list[dict] = []
        # Content-hashed per-frame visual grounding LRU (adapted from DeskDive's GroundingCache):
        # avoids re-invoking the 2-3 s vision grounder for the same target on an identical frame.
        self._ground_cache: OrderedDict[tuple[bytes, str], tuple[int, int]] = OrderedDict()
        # Echo (BRIEF-13): the plan step already read the AX table; the first
        # lookup reuses it while no changed frame arrived since (ring.changes),
        # instead of a second ax.query round trip (47 ms median, 281 ms p90).
        self.prefetched: tuple[int, float, list[dict], Frame | None] | None = None
        self._focus_prefetch_task: asyncio.Task | None = None
        self._last_focus_key: str = ""

    def schedule_focus_prefetch(self, focus_key: str = "", *, on_cands=None) -> bool:
        """Single-flight background UIA prefetch on foreground/focus changes
        (adapted from skyfall UiaReader single-flight gate): warms `self.prefetched`
        so the next UIA lookup hits in ~0 ms without piling up COM UIA walks."""
        if self.ax_query is None or self.ring is None:
            return False
        if focus_key and focus_key == self._last_focus_key and self.prefetched is not None:
            return False
        if focus_key and focus_key != self._last_focus_key:
            self.prefetch(None)
        if self._focus_prefetch_task is not None and not self._focus_prefetch_task.done():
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        self._last_focus_key = focus_key

        async def _run():
            changes_before = self.ring.changes if self.ring is not None else 0
            frame = self.frame()
            try:
                async with asyncio.timeout(0.9):
                    cands = await self.ax_query()
            except Exception:
                return
            if cands is None or self.ring is None or self.ring.changes != changes_before:
                return
            self.prefetch(cands, source=frame)
            if on_cands is not None:
                try:
                    on_cands(cands)
                except Exception:
                    pass

        self._focus_prefetch_task = loop.create_task(_run())
        return True

    def prefetch(self, cands: list[dict] | None, source: Frame | None = None) -> None:
        """The caller passes None when the screen changed during its read."""
        self.prefetched = None
        if cands is not None and self.ring is not None:
            self.prefetched = (self.ring.changes, time.monotonic(), cands, source or self.frame())

    def _take_prefetched(self) -> tuple[list[dict], Frame | None] | None:
        p = self.prefetched
        if p is None or self.ring is None:
            return None
        changes, t, cands, source = p
        if self.ring.changes != changes or time.monotonic() - t > 5.0:
            self.prefetched = None
            return None
        # Keep prefetched valid across multiple lookups on the exact same
        # unchanged screen (e.g. both endpoints of `drag @"A" @"B"`).
        return list(cands), source

    def visible_labels(self, limit: int = 20) -> list[str]:
        """Names of what the last lookup saw (menus first), for a miss reply."""
        out: list[str] = []
        cands = sorted(self.last_cands, key=lambda c: "menu" not in str(c.get("role", "")).lower())
        for c in cands:
            name = describe(c)
            if name and name not in out:
                out.append(name[:60])
            if len(out) >= limit:
                break
        return out

    def _found(self, c: dict, via: str, t0: float, score: float) -> Found:
        return Found(
            int(c["x"] + c["w"] / 2),
            int(c["y"] + c["h"] / 2),
            describe(c),
            via,
            (time.perf_counter() - t0) * 1000,
            score,
            c.get("role", ""),
            element=c,
        )

    async def _choose(self, target: str, cands: list[dict]) -> dict | None:
        from ..decide.base import Question

        usable = [c for c in cands if c.get("w", 0) > 0 and c.get("h", 0) > 0]
        # Echo: an open menu is what the next click is for, and its items sit
        # low in reading order: they go first, before the slice.
        usable.sort(key=lambda c: "menu" not in str(c.get("role", "")).lower())
        usable = usable[: self.max_choices]
        if not usable:
            return None
        # Reading order, numbered, so "second" and "below X" are answerable.
        usable.sort(key=lambda c: (round(c.get("y", 0) / 8), c.get("x", 0)))
        options = [
            f"{i + 1}. {describe(c)}" + (f" = {c['value'][:40]!r}" if c.get("value") else "")
            for i, c in enumerate(usable)
        ]
        options.append("none of these")
        q = Question(
            name="target",
            kind="choice",
            instructions=(
                f"Elements of the app on screen, in reading order (top to bottom). "
                f"Pick an element ONLY if it IS that exact control (or a direct synonym/translation of it) for: {target!r}. "
                f"NEVER pick a parent menu or container (e.g. never pick 'File' for 'Place Embedded...' or 'Open', "
                f"never pick 'Layer' for 'Layer Style'). If the exact control is not listed, choose 'none of these'."
            ),
            options=options,
        )
        try:
            # When a local grounder is running in parallel, cap slow cloud chooser
            # tails so an already-finished visual hit (~0.25 s) does not wait 1.2-6 s.
            async with asyncio.timeout(0.85 if self.grounder is not None else 6):
                answers = await self.chooser.decide([q])
        except Exception:
            return None
        a = answers[0] if answers else None
        if a is None or not a.choice or a.choice == "none of these":
            return None
        p = (a.probabilities or {}).get(a.choice, a.confidence if a.confidence is not None else 1.0)
        if p is not None and p < 0.4:
            return None
        if a.choice not in options:
            return None
        chosen = usable[options.index(a.choice)]
        # Rule-based guard: in Pro Apps (Photoshop, Premiere, After Effects) the OS UIA
        # tree often exposes only the top menu bar ("File", "Edit", "Layer") while custom
        # dropdown items ("Place Embedded...", "Layer Style", "Open") are invisible to UIA.
        # Never let ax+choice map a submenu/dialog target onto an unrelated top menu-bar item.
        if chosen.get("role") == "AXMenuBarItem" or chosen.get("win_role") == "menu bar item":
            t_words = [w for w in words(target) if w not in ROLE_WORDS]
            c_words = set(words(candidate_text(chosen)))
            if t_words and c_words:
                # Reject multi-word submenu targets ("Place Embedded...", "Layer Style") or
                # mismatched single-word targets ("Open" vs "File") unless every significant
                # target word appears in the menu bar item itself.
                if len(t_words) >= 2 and not all(_token_credit(w, c_words) >= 0.85 for w in t_words):
                    return None
                if len(t_words) == 1 and _token_credit(t_words[0], c_words) < 0.85:
                    # Allow single-word cross-language top-menu synonyms only (e.g. Archivo <-> File).
                    _MENU_SYNONYMS = {
                        "file": {"archivo", "fichier", "datei"},
                        "edit": {"edicion", "editar", "edition", "bearbeiten"},
                        "view": {"ver", "vista", "affichage", "ansicht"},
                        "layer": {"capa", "calque", "ebene"},
                        "image": {"imagen", "bild"},
                        "window": {"ventana", "fenetre", "fenster"},
                        "help": {"ayuda", "aide", "hilfe"},
                        "insert": {"insertar", "inserer", "einfugen"},
                        "format": {"formato"},
                        "tools": {"herramientas", "outils", "extras"},
                    }
                    tw = t_words[0]
                    syn_ok = any(
                        (tw == k and bool(c_words & vs)) or (tw in vs and k in c_words)
                        for k, vs in _MENU_SYNONYMS.items()
                    )
                    if not syn_ok:
                        return None
        return chosen

    async def _matching_table(self, target: str, previous: ElementTable | None) -> None:
        while True:
            previous = await self.elements.next_table(previous)
            if match_ax(target, mac_roles(list(previous.elements.values()))):
                return

    async def _wait_for_retry(self, target: str, previous: ElementTable | None, delay: float, seq: int) -> None:
        """Wait up to `delay` for a reason to query AX again: a pushed table
        that matches (never act on its coordinates) or a changed screen frame
        after `seq` (public #71: the control usually appears with the frame,
        so the retry runs then instead of at the end of a fixed delay)."""
        waits = []
        if self.elements is not None:
            waits.append(self._matching_table(target, previous))
        if self.ring is not None:
            waits.append(self.ring.wait_for(lambda f: f.seq > seq and f.changed, timeout=delay))
        if not waits:
            await asyncio.sleep(delay)
            return
        tasks = [asyncio.ensure_future(w) for w in waits]
        try:
            # The table can be truncated or the client may not push one: the delay still bounds the wait.
            await asyncio.wait(tasks, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def find(self, target: str, *, wait_s: float = 1.5, uia_only: bool = False) -> Found | None:
        """AX first (retrying briefly: the element may be about to appear),
        then the grounder.

        Echo: the grounder starts on the current frame at the first AX miss,
        in parallel with the choice question and the retries (it was last,
        adding 1.5 s after them: 3-5 s per vision click in Premiere). An AX
        answer cancels it; if the AX table changed meanwhile (the screen
        moved), its early answer is dropped and the grounder runs again."""
        t0 = time.perf_counter()
        deadline = t0 + wait_s
        cands: list[dict] | None = None
        chose_once, chosen_sig = False, None
        used_prefetch = False
        early: asyncio.Task | None = None
        early_sig = None
        early_changes = 0
        early_frame: Frame | None = None

        def found_ax(c, how, score):
            if early is not None:
                early.cancel()
            hit = self._found(c, how, t0, score)
            hit.source = ax_frame
            return hit

        try:
            while self.ax_query is not None:
                # A table can arrive while the client is answering ax.query.
                previous = self.elements.latest if self.elements is not None else None
                seq = self.ring.seq if self.ring is not None else 0  # a frame during the query wakes the retry
                changes = self.ring.changes if self.ring is not None else 0
                cached = None if used_prefetch else self._take_prefetched()
                if cached is None:
                    ax_frame = self.frame()
                    cands = await self.ax_query()
                else:
                    used_prefetch = True
                    cands, ax_frame = cached
                if cands is None:  # client cannot answer AX queries
                    break
                # Echo (BRIEF-13): the Windows table marks disabled controls enabled=false; never click one.
                cands = [c for c in mac_roles(cands) if c.get("enabled") is not False]
                self.last_cands = cands
                m = match_ax(target, cands)
                if m:
                    c, s = m
                    self.stats["ax"] += 1
                    return found_ax(c, "ax", s)
                sig = tuple((c.get("role"), c.get("title"), c.get("label"), c.get("x"), c.get("y")) for c in cands)
                if not uia_only and early is None and self.grounder is not None and (frame := self.frame()) is not None:
                    early, early_sig, early_changes, early_frame = (
                        asyncio.create_task(self._ground(target, frame)),
                        sig,
                        changes,
                        frame,
                    )
                if sig == chosen_sig and (uia_only or self.grounder is not None):
                    break  # nothing new on screen: stop waiting
                if self.chooser is not None and sig != chosen_sig:
                    # Echo: the element is usually on screen under another name
                    # ("Documents folder in sidebar" -> "Documents"): pick it from
                    # this table now instead of first waiting 1.5 s for a better
                    # match to appear (measured: 1.7-3.4 s per Live click).
                    chose_once, chosen_sig = True, sig
                    c = await self._choose(target, cands)
                    if c is not None:
                        self.stats["ax_choice"] += 1
                        return found_ax(c, "ax+choice", 0.8)
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    break
                if self.ring is not None and early is not None:
                    if self.ring.changes != changes:
                        continue  # screen already moved during AX/choice: re-query immediately
                    if early.done():
                        break  # grounder finished on an unchanged screen: skip redundant AX poll
                    # Race the in-flight grounder against a real screen/table update so we
                    # return immediately once the grounder finishes without an extra 0.25 s
                    # sleep or redundant ax_query on a still screen.
                    waits = [self.ring.wait_for(lambda f, s=seq: f.seq > s and f.changed, timeout=remaining)]
                    if self.elements is not None:
                        waits.append(self._matching_table(target, previous))
                    wait_tasks = [asyncio.ensure_future(w) for w in waits]
                    try:
                        done_set, _ = await asyncio.wait(
                            [early, *wait_tasks],
                            timeout=remaining,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    finally:
                        for t in wait_tasks:
                            t.cancel()
                        await asyncio.gather(*wait_tasks, return_exceptions=True)
                    if early in done_set and self.ring.changes == changes:
                        break
                    if self.ring.changes == changes and not any(t in done_set for t in wait_tasks):
                        break
                    continue
                await self._wait_for_retry(target, previous, min(AX_POLL_S, remaining), seq)
            if cands and self.chooser is not None and not chose_once:
                c = await self._choose(target, cands)
                if c is not None:
                    self.stats["ax_choice"] += 1
                    return found_ax(c, "ax+choice", 0.8)
            if uia_only:
                self.stats["miss"] += 1
                return None
            pt, fresh, hit_frame = None, True, None
            if early is not None:
                last_sig = tuple((c.get("role"), c.get("title"), c.get("label"), c.get("x"), c.get("y")) for c in cands or ())
                same_screen = (self.ring.changes == early_changes) if self.ring is not None else (last_sig == early_sig)
                if same_screen:
                    pt, fresh, hit_frame = await early, False, early_frame  # the same screen: its answer stands, even None
                elif self.ring is not None and not early.cancelled():
                    # On animated screens (OBS preview, blinking cursor, video), ring.changes
                    # increments even when the target button is stationary. Await an already
                    # in-flight grounder instead of cancelling it and starting a 2nd GPU pass,
                    # and accept its hit if the 17x17 patch around (x, y) is identical.
                    try:
                        cand_pt = early.result() if early.done() else await early
                    except Exception:
                        cand_pt = None
                    latest_frame = self.frame()
                    if (
                        cand_pt is not None
                        and early_frame is not None
                        and latest_frame is not None
                        and early_frame.seq <= latest_frame.seq
                        and _early_patch_stable(early_frame, latest_frame, cand_pt[0], cand_pt[1])
                    ):
                        pt, fresh, hit_frame = cand_pt, False, latest_frame
                else:
                    early.cancel()
            if fresh:
                frame = self.frame()
                if self.grounder is not None and frame is not None:
                    pt = await self._ground(target, frame, use_cache=(early is None))
                    hit_frame = frame
            if pt:
                self.stats["grounder"] += 1
                return Found(
                    pt[0], pt[1], target, f"grounder:{self.grounder.name}", (time.perf_counter() - t0) * 1000, 0.7, source=hit_frame
                )
            self.stats["miss"] += 1
            return None
        finally:
            if early is not None and not early.done():
                early.cancel()

    async def _ground(self, target: str, frame, *, use_cache: bool = True) -> tuple[int, int] | None:
        jpeg = getattr(frame, "jpeg", None)
        norm = " ".join((target or "").lower().split())
        key = (
            (hashlib.blake2b(jpeg, digest_size=8).digest(), norm)
            if isinstance(jpeg, (bytes, bytearray)) and jpeg and norm
            else None
        )
        if use_cache and key is not None and key in self._ground_cache:
            self._ground_cache.move_to_end(key)
            return self._ground_cache[key]
        try:
            async with asyncio.timeout(15):
                pt = await self.grounder.locate(target, frame)
        except asyncio.CancelledError:
            raise
        except Exception:
            return None
        if pt is not None and key is not None:
            self._ground_cache[key] = pt
            self._ground_cache.move_to_end(key)
            while len(self._ground_cache) > 8:
                self._ground_cache.popitem(last=False)
        return pt
