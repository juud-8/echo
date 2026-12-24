"""Live MS Paint canvas drawing engine (`paint.draw`).

Compiles high-level 0..100 aspect-preserved vector primitives (colors, lines,
polygons, circles, ellipses, arcs, and leak-proof scanline brush fills) into
real Win32 mouse strokes (`click`, `drag`, `move` + `hold mouse left` + ... +
`release mouse`) inside the live Windows 11 Paint canvas.

Every generated command runs through `Session.live_act` (normal safety gate,
normal mouse takeover & Esc-twice cancel) in batches of <= 5 strokes so it
never trips `MAX_STROKES_PER_TURN = 6` or `MAX_STROKE_POINTS = 40`.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from io import BytesIO
from typing import Any, Sequence

from PIL import Image, ImageDraw

MAX_BATCH_STROKES = 5
MAX_POINTS_PER_HOLD = 32  # comfortably below commands.MAX_STROKE_POINTS (40)

LINE_RE = re.compile(r"^\s*paint\.draw\b\s*(.+)$", re.I | re.S)

# Friendly color name -> (Windows 11 Paint UIA swatch names, target RGB)
PALETTE: dict[str, tuple[tuple[str, ...], tuple[int, int, int]]] = {
    "black": (("Black",), (0, 0, 0)),
    "gray": (("Gray", "Gray-50%", "Dark gray"), (127, 127, 127)),
    "dark_gray": (("Gray", "Gray-50%"), (110, 110, 110)),
    "light_gray": (("Light gray", "Gray-25%"), (195, 195, 195)),
    "silver": (("Light gray", "Gray"), (195, 195, 195)),
    "white": (("White",), (255, 255, 255)),
    "red": (("Red", "Dark red"), (237, 28, 36)),
    "dark_red": (("Dark red", "Red"), (136, 0, 21)),
    "orange": (("Orange", "Gold"), (255, 127, 39)),
    "gold": (("Gold", "Yellow", "Orange"), (255, 201, 14)),
    "yellow": (("Yellow", "Light yellow"), (255, 242, 0)),
    "green": (("Green", "Lime"), (34, 177, 76)),
    "sky": (("Light turquoise", "Turquoise", "Blue-gray"), (153, 217, 234)),
    "cyan": (("Turquoise", "Light turquoise"), (0, 162, 232)),
    "turquoise": (("Turquoise", "Light turquoise"), (0, 162, 232)),
    "blue": (("Indigo", "Turquoise", "Blue"), (63, 72, 204)),
    "purple": (("Purple", "Lavender"), (163, 73, 164)),
    "brown": (("Brown",), (185, 122, 87)),
}


@dataclass(frozen=True)
class CanvasBox:
    """Usable white drawing sheet in screenshot coordinates, plus aspect-safe square."""

    left: int
    top: int
    width: int
    height: int

    @property
    def square(self) -> tuple[float, float, float]:
        """(origin_x, origin_y, side) centered inside the usable canvas."""
        side = float(min(self.width, self.height))
        ox = self.left + (self.width - side) / 2.0
        oy = self.top + (self.height - side) / 2.0
        return ox, oy, side

    def map_pt(self, u: float, v: float) -> tuple[int, int]:
        """Map 0..100 normalized coordinates into clamped integer screenshot pixels."""
        ox, oy, side = self.square
        uc = max(1.0, min(99.0, float(u)))
        vc = max(1.0, min(99.0, float(v)))
        px = int(round(ox + (uc / 100.0) * side))
        py = int(round(oy + (vc / 100.0) * side))
        px = max(self.left + 2, min(self.left + self.width - 3, px))
        py = max(self.top + 2, min(self.top + self.height - 3, py))
        return px, py


def _pil_from_frame(frame: Any) -> Image.Image | None:
    if frame is None:
        return None
    if isinstance(frame, Image.Image):
        return frame.convert("RGB")
    raw = getattr(frame, "data", None) or getattr(frame, "bytes", None)
    if isinstance(raw, (bytes, bytearray)) and raw:
        try:
            return Image.open(BytesIO(raw)).convert("RGB")
        except Exception:
            return None
    return None


def find_canvas_box(frame: Any, elements: Sequence[dict] = ()) -> CanvasBox | None:
    """Locate the white drawing canvas inside MS Paint in screenshot pixel coordinates."""
    img = _pil_from_frame(frame)
    w = img.width if img is not None else int(getattr(frame, "width", 0) or 0)
    h = img.height if img is not None else int(getattr(frame, "height", 0) or 0)
    if w < 200 or h < 200:
        return None

    # 1. Start from UIA canvas pane bounds if reported, otherwise below ribbon & above status bar.
    search_x0, search_y0 = int(w * 0.01), int(h * 0.14)
    search_x1, search_y1 = int(w * 0.99), int(h * 0.93)
    for el in elements or ():
        name = str(el.get("title") or el.get("label") or el.get("name") or "").lower()
        role = str(el.get("role") or "").lower()
        if ("canvas" in name or "lienzo" in name) and role not in ("button", "menuitem"):
            ew, eh = int(el.get("w") or 0), int(el.get("h") or 0)
            ex, ey = int(el.get("x") or 0), int(el.get("y") or 0)
            # Some elements store center (x, y) and optional (w, h), or bbox.
            if ew >= 160 and eh >= 160:
                left = ex - ew // 2 if el.get("centered", True) and ex > ew // 2 else ex
                top = ey - eh // 2 if el.get("centered", True) and ey > eh // 2 else ey
                search_x0 = max(0, left)
                search_y0 = max(int(h * 0.12), top)
                search_x1 = min(w, search_x0 + ew)
                search_y1 = min(int(h * 0.95), search_y0 + eh)
                break

    # 2. Refine to the actual white drawing sheet via Pillow so we never draw on Paint's gray backdrop.
    if img is not None:
        step = max(2, min(w, h) // 240)
        px = img.load()
        white_cols: list[int] = []
        white_rows: list[int] = []
        for y in range(search_y0, search_y1, step):
            run = 0
            best_run = 0
            for x in range(search_x0, search_x1, step):
                r, g, b = px[x, y]
                if r >= 228 and g >= 228 and b >= 228:
                    run += step
                    if run > best_run:
                        best_run = run
                else:
                    run = 0
            if best_run >= max(120, int((search_x1 - search_x0) * 0.22)):
                white_rows.append(y)

        if len(white_rows) >= 10:
            ry0, ry1 = min(white_rows), max(white_rows)
            mid_y = (ry0 + ry1) // 2
            sample_ys = [
                ry0 + (ry1 - ry0) // 4,
                mid_y,
                ry0 + 3 * (ry1 - ry0) // 4,
            ]
            for x in range(search_x0, search_x1, step):
                if sum(1 for sy in sample_ys if all(c >= 228 for c in px[x, sy])) >= 2:
                    white_cols.append(x)
            if len(white_cols) >= 10:
                cx0, cx1 = min(white_cols), max(white_cols)
                cw, ch = cx1 - cx0, ry1 - ry0
                if cw >= 140 and ch >= 140:
                    pad = max(10, int(min(cw, ch) * 0.04))
                    return CanvasBox(cx0 + pad, ry0 + pad, cw - 2 * pad, ch - 2 * pad)

    # Fallback if no image pixels available (e.g. unit test frame stub): safe centered viewport box.
    cw = search_x1 - search_x0
    ch = search_y1 - search_y0
    pad_x, pad_y = max(20, int(cw * 0.08)), max(20, int(ch * 0.08))
    if cw - 2 * pad_x < 100 or ch - 2 * pad_y < 100:
        return None
    return CanvasBox(search_x0 + pad_x, search_y0 + pad_y, cw - 2 * pad_x, ch - 2 * pad_y)


def find_color_click(color_name: str, frame: Any, elements: Sequence[dict] = ()) -> tuple[int, int] | None:
    """Find (x, y) of a color swatch in Windows 11 Paint via UIA first, then ribbon RGB scan."""
    key = re.sub(r"[\s-]+", "_", (color_name or "").strip().lower())
    entry = PALETTE.get(key)
    if entry is None:
        return None
    uia_names, target_rgb = entry
    img = _pil_from_frame(frame)
    w = img.width if img is not None else int(getattr(frame, "width", 0) or 0)
    h = img.height if img is not None else int(getattr(frame, "height", 0) or 0)
    ribbon_max_y = int(h * 0.28) if h else 300

    # 1. Exact UIA match in Paint's top ribbon
    want_low = {n.lower() for n in uia_names}
    for el in elements or ():
        ey = int(el.get("y") or 0)
        if ey <= 0 or ey > ribbon_max_y:
            continue
        for field in ("title", "label", "name", "help"):
            val = str(el.get(field) or "").strip().lower()
            if val in want_low or any(val.startswith(n + " ") for n in want_low):
                return int(el["x"]), ey

    # 2. Ribbon RGB swatch cluster scan (Paint's palette sits in the upper ribbon)
    if img is None or w < 300 or h < 200:
        return None
    px = img.load()
    tr, tg, tb = target_rgb
    y0, y1 = max(4, int(h * 0.03)), min(h - 4, int(h * 0.22))
    x0, x1 = max(4, int(w * 0.30)), min(w - 4, int(w * 0.96))
    best_dist = 62.0
    best_pt: tuple[int, int] | None = None
    for y in range(y0, y1, 2):
        for x in range(x0, x1, 2):
            r, g, b = px[x, y]
            d = math.sqrt((r - tr) ** 2 + (g - tg) ** 2 + (b - tb) ** 2)
            if d < best_dist:
                # Verify a 5x5 uniform swatch neighborhood so we don't hit random icon pixels.
                ok = True
                for dx, dy in ((-2, 0), (2, 0), (0, -2), (0, 2)):
                    nr, ng, nb = px[x + dx, y + dy]
                    if math.sqrt((nr - tr) ** 2 + (ng - tg) ** 2 + (nb - tb) ** 2) > 70.0:
                        ok = False
                        break
                if ok:
                    best_dist = d
                    best_pt = (x, y)
    return best_pt


# ---------------------------------------------------------------- Built-in presets

def rocket_ops() -> list[dict[str, Any]]:
    """Multi-color showcase Rocket Ship in 0..100 coordinates."""
    return [
        # 1. Outer Red exhaust flame + left/right booster fins + nose cone
        {"op": "color", "name": "red"},
        {"op": "poly", "pts": [[41, 76], [34, 91], [43, 85], [50, 96], [57, 85], [66, 91], [59, 76]], "closed": True, "fill": True},
        {"op": "poly", "pts": [[39, 54], [23, 72], [26, 78], [39, 69]], "closed": True, "fill": True},
        {"op": "poly", "pts": [[61, 54], [77, 72], [74, 78], [61, 69]], "closed": True, "fill": True},
        {"op": "poly", "pts": [[50, 9], [61, 29], [39, 29]], "closed": True, "fill": True},

        # 2. Middle Orange exhaust core
        {"op": "color", "name": "orange"},
        {"op": "poly", "pts": [[44, 76], [40, 87], [50, 92], [60, 87], [56, 76]], "closed": True, "fill": True},

        # 3. Inner Yellow hot flame core + sky stars
        {"op": "color", "name": "yellow"},
        {"op": "poly", "pts": [[46, 76], [50, 86], [54, 76]], "closed": True, "fill": True},
        {"op": "line", "pts": [18, 22, 24, 22]},
        {"op": "line", "pts": [21, 19, 21, 25]},
        {"op": "line", "pts": [77, 18, 83, 18]},
        {"op": "line", "pts": [80, 15, 80, 21]},
        {"op": "line", "pts": [76, 44, 82, 44]},
        {"op": "line", "pts": [79, 41, 79, 47]},

        # 4. Silver / Light-gray fuselage shading & thruster nozzle
        {"op": "color", "name": "light_gray"},
        {"op": "poly", "pts": [[39, 29], [44, 29], [44, 69], [39, 69]], "closed": True, "fill": True},
        {"op": "color", "name": "dark_gray"},
        {"op": "poly", "pts": [[43, 69], [57, 69], [60, 76], [40, 76]], "closed": True, "fill": True},

        # 5. Sky-blue circular porthole window
        {"op": "color", "name": "turquoise"},
        {"op": "circle", "cx": 50, "cy": 45, "r": 6.5, "fill": True},

        # 6. Crisp Black structural outlines & details
        {"op": "color", "name": "black"},
        {"op": "poly", "pts": [[50, 9], [61, 29], [39, 29]], "closed": True, "fill": False},
        {"op": "poly", "pts": [[39, 29], [61, 29], [61, 69], [39, 69]], "closed": True, "fill": False},
        {"op": "poly", "pts": [[39, 54], [23, 72], [26, 78], [39, 69]], "closed": True, "fill": False},
        {"op": "poly", "pts": [[61, 54], [77, 72], [74, 78], [61, 69]], "closed": True, "fill": False},
        {"op": "poly", "pts": [[43, 69], [57, 69], [60, 76], [40, 76]], "closed": True, "fill": False},
        {"op": "circle", "cx": 50, "cy": 45, "r": 7.4, "fill": False},
        {"op": "line", "pts": [50, 58, 50, 71]},
    ]


PRESETS: dict[str, Any] = {
    "rocket": rocket_ops,
    "rocket ship": rocket_ops,
    "rocketship": rocket_ops,
    "spaceship": rocket_ops,
}


def parse_draw_line(line: str) -> list[dict[str, Any]]:
    """Parse `paint.draw ...` into a validated list of drawing op dicts."""
    m = LINE_RE.match(line or "")
    if not m:
        raise ValueError("not a paint.draw line")
    raw = m.group(1).strip()
    # Unwrap outer quotes if given as paint.draw '{"ops":...}' or paint.draw "rocket"
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        inner = raw[1:-1]
        if raw[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        raw = inner.strip()

    if raw.lower() in PRESETS:
        return PRESETS[raw.lower()]()

    try:
        spec = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"paint.draw needs valid JSON (or preset name): {exc}") from None

    if isinstance(spec, list):
        ops = spec
    elif isinstance(spec, dict):
        preset_name = str(spec.get("preset") or "").strip().lower()
        base = PRESETS[preset_name]() if preset_name in PRESETS else []
        extra = spec.get("ops") if isinstance(spec.get("ops"), list) else []
        ops = base + extra
    else:
        raise ValueError("paint.draw JSON must be an object or array of ops")

    if not ops or len(ops) > 120:
        raise ValueError("paint.draw needs between 1 and 120 ops")
    return ops


# ---------------------------------------------------------------- Geometry -> Wire lines

def _circle_points(cx: float, cy: float, rx: float, ry: float, start_deg: float = 0.0, end_deg: float = 360.0, steps: int = 24) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        ang = math.radians(start_deg + (end_deg - start_deg) * (i / steps))
        pts.append((cx + rx * math.cos(ang), cy + ry * math.sin(ang)))
    return pts


def _scanline_zigzags(poly_px: list[tuple[int, int]], step_px: int = 7) -> list[list[tuple[int, int]]]:
    """Compute leak-proof continuous zig-zag brush paths clipped strictly inside `poly_px`."""
    if len(poly_px) < 3:
        return []
    ys = [p[1] for p in poly_px]
    y_min, y_max = min(ys) + 2, max(ys) - 2
    if y_max < y_min:
        mid_y = (min(ys) + max(ys)) // 2
        xs = [p[0] for p in poly_px]
        return [[(min(xs), mid_y), (max(xs), mid_y)]] if max(xs) > min(xs) else []

    paths: list[list[tuple[int, int]]] = []
    cur_zig: list[tuple[int, int]] = []
    flip = False
    n = len(poly_px)
    for y in range(y_min, y_max + 1, max(3, step_px)):
        xs: list[float] = []
        for i in range(n):
            x1, y1 = poly_px[i]
            x2, y2 = poly_px[(i + 1) % n]
            if y1 == y2:
                continue
            if (y1 <= y < y2) or (y2 <= y < y1):
                t = (y - y1) / float(y2 - y1)
                xs.append(x1 + t * (x2 - x1))
        xs.sort()
        spans: list[tuple[int, int]] = []
        for j in range(0, len(xs) - 1, 2):
            lx = int(round(xs[j])) + 2
            rx = int(round(xs[j + 1])) - 2
            if rx - lx >= 2:
                spans.append((lx, rx))
        if len(spans) == 1:
            lx, rx = spans[0]
            a, b = ((rx, y), (lx, y)) if flip else ((lx, y), (rx, y))
            cur_zig.extend([a, b])
            flip = not flip
        else:
            if len(cur_zig) >= 2:
                paths.append(cur_zig)
                cur_zig = []
            for lx, rx in spans:
                paths.append([(lx, y), (rx, y)])
    if len(cur_zig) >= 2:
        paths.append(cur_zig)
    return paths


def _polyline_commands(pts_px: list[tuple[int, int]]) -> list[str]:
    """Emit continuous `move` + `hold mouse left` + paced `move`... + `release mouse` strokes.
    Short waits prevent WinUI3 / MS Paint from coalescing fast SendInput moves."""
    dedup: list[tuple[int, int]] = []
    for p in pts_px:
        if not dedup or dedup[-1] != p:
            dedup.append(p)
    if len(dedup) < 2:
        return []
    if len(dedup) == 2:
        (x1, y1), (x2, y2) = dedup
        return [f"drag {x1} {y1} {x2} {y2}"]

    cmds: list[str] = []
    idx = 0
    while idx < len(dedup) - 1:
        chunk = dedup[idx : idx + MAX_POINTS_PER_HOLD]
        if len(chunk) < 2:
            break
        cmds.append(f"move {chunk[0][0]} {chunk[0][1]}")
        cmds.append("hold mouse left")
        cmds.append("wait 18")
        for x, y in chunk[1:]:
            cmds.append(f"move {x} {y}")
            cmds.append("wait 10")
        cmds.append("release mouse")
        cmds.append("wait 16")
        idx += MAX_POINTS_PER_HOLD - 1  # overlap last vertex so multi-chunk path is unbroken
    return cmds


def compile_ops(
    ops: Sequence[dict[str, Any]],
    canvas: CanvasBox,
    *,
    frame: Any = None,
    elements: Sequence[dict] = (),
) -> tuple[list[str], list[str]]:
    """Compile drawing ops into Freefall wire lines + any non-fatal notes."""
    cmds: list[str] = []
    notes: list[str] = []
    # Adaptive scanline step (~4 px on 1080p, ~6 px on 4K so brush strokes overlap cleanly)
    _, _, side = canvas.square
    fill_step = max(3, min(5, int(round(side / 175.0))))
    current_color = ""

    for op in ops:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "").strip().lower()
        if kind == "color":
            cname = str(op.get("name") or "").strip().lower()
            if not cname or cname == current_color:
                continue
            pt = find_color_click(cname, frame, elements)
            if pt is not None:
                cmds.append(f"click {pt[0]} {pt[1]} left")
                cmds.append("wait 80")
                current_color = cname
            else:
                notes.append(f"color swatch {cname!r} not found; drawing with active color")
        elif kind == "line":
            pts = op.get("pts") or []
            if len(pts) == 4:
                x1, y1 = canvas.map_pt(pts[0], pts[1])
                x2, y2 = canvas.map_pt(pts[2], pts[3])
                if (x1, y1) != (x2, y2):
                    cmds.append(f"drag {x1} {y1} {x2} {y2}")
        elif kind == "poly":
            raw_pts = op.get("pts") or []
            if len(raw_pts) < 2:
                continue
            px_pts = [canvas.map_pt(p[0], p[1]) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
            if len(px_pts) < 2:
                continue
            closed = bool(op.get("closed", True))
            if bool(op.get("fill")) and len(px_pts) >= 3:
                for path in _scanline_zigzags(px_pts, step_px=fill_step):
                    cmds.extend(_polyline_commands(path))
            outline = px_pts + ([px_pts[0]] if closed and px_pts[0] != px_pts[-1] else [])
            cmds.extend(_polyline_commands(outline))
        elif kind in ("circle", "ellipse"):
            cx = float(op.get("cx", 50))
            cy = float(op.get("cy", 50))
            rx = float(op.get("r", op.get("rx", 10)))
            ry = float(op.get("r", op.get("ry", rx)))
            uv_pts = _circle_points(cx, cy, rx, ry, 0.0, 360.0, steps=24)
            px_pts = [canvas.map_pt(u, v) for u, v in uv_pts]
            if bool(op.get("fill")):
                for path in _scanline_zigzags(px_pts[:-1], step_px=fill_step):
                    cmds.extend(_polyline_commands(path))
            cmds.extend(_polyline_commands(px_pts))
        elif kind == "arc":
            cx = float(op.get("cx", 50))
            cy = float(op.get("cy", 50))
            rx = float(op.get("r", op.get("rx", 10)))
            ry = float(op.get("r", op.get("ry", rx)))
            start = float(op.get("start", 0.0))
            end = float(op.get("end", 180.0))
            uv_pts = _circle_points(cx, cy, rx, ry, start, end, steps=18)
            px_pts = [canvas.map_pt(u, v) for u, v in uv_pts]
            cmds.extend(_polyline_commands(px_pts))
    return cmds, notes


def chunk_batches(cmds: Sequence[str], max_strokes: int = MAX_BATCH_STROKES) -> list[list[str]]:
    """Split compiled commands into safe `live_act` batches of <= `max_strokes` strokes.
    Never splits inside a `hold mouse` ... `release mouse` sequence."""
    batches: list[list[str]] = []
    cur: list[str] = []
    strokes = 0
    in_hold = False
    pending_move: str | None = None

    for cmd in cmds:
        low = cmd.strip().lower()
        if low.startswith("move ") and not in_hold:
            pending_move = cmd
            continue
        if low.startswith("hold mouse"):
            if strokes >= max_strokes and cur:
                batches.append(cur)
                cur, strokes = [], 0
            if pending_move is not None:
                cur.append(pending_move)
                pending_move = None
            cur.append(cmd)
            in_hold = True
            strokes += 1
            continue
        if pending_move is not None:
            cur.append(pending_move)
            pending_move = None
        if in_hold:
            cur.append(cmd)
            if low.startswith("release mouse"):
                in_hold = False
            continue
        if low.startswith("drag "):
            if strokes >= max_strokes and cur:
                batches.append(cur)
                cur, strokes = [], 0
            cur.append(cmd)
            strokes += 1
        else:
            cur.append(cmd)
            # Color click + wait 80 starts a fresh batch cleanly (ignore stroke waits 10-18)
            if low == "wait 80" and cur:
                batches.append(cur)
                cur, strokes = [], 0
    if pending_move is not None:
        cur.append(pending_move)
    if cur:
        batches.append(cur)
    return batches


def render_preview(ops: Sequence[dict[str, Any]], size: int = 600, brush_px: int = 5) -> Image.Image:
    """Render the exact compiled mouse strokes onto an RGB Pillow canvas for verification."""
    img = Image.new("RGB", (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    box = CanvasBox(12, 12, size - 24, size - 24)

    # Track swatch positions along a fake top bar so color clicks switch active RGB in preview too!
    active_rgb = (0, 0, 0)
    _, _, side = box.square
    fill_step = max(3, min(7, int(round(side / 120.0))))

    for op in ops:
        kind = str(op.get("op") or "").lower()
        if kind == "color":
            cname = re.sub(r"[\s-]+", "_", str(op.get("name") or "").strip().lower())
            if cname in PALETTE:
                active_rgb = PALETTE[cname][1]
            continue
        single_cmds, _ = compile_ops([op], box)
        held = False
        last_pt: tuple[int, int] | None = None
        for c in single_cmds:
            parts = c.split()
            if parts[0] == "drag" and len(parts) == 5:
                x1, y1, x2, y2 = map(int, parts[1:5])
                draw.line([(x1, y1), (x2, y2)], fill=active_rgb, width=brush_px)
            elif parts[0] == "move" and len(parts) == 3:
                pt = (int(parts[1]), int(parts[2]))
                if held and last_pt is not None:
                    draw.line([last_pt, pt], fill=active_rgb, width=brush_px)
                last_pt = pt
            elif parts[0] == "hold":
                held = True
            elif parts[0] == "release":
                held = False
                last_pt = None
    return img
