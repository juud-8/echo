"""Benchmark grid in the style of AI model launch charts: one small panel per benchmark,
Echo highlighted with its gradient, the others in grey, score on top of each bar.
All numbers are measured by us or advertised by each project (sources in SOURCES)."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

S = 2  # supersample
OUT = Path(__file__).with_name("echo-benchmarks.png")
FONT = r"C:\Windows\Fonts\segoeui.ttf"
FONT_B = r"C:\Windows\Fonts\segoeuib.ttf"
FONT_SB = r"C:\Windows\Fonts\seguisb.ttf"

PEACH, PINK, PURPLE = (255, 176, 136), (235, 110, 163), (157, 107, 224)
GREYS = [(196, 199, 207), (176, 180, 190), (158, 162, 174), (140, 145, 158)]
INK, SUB, LINE = (20, 20, 28), (110, 112, 122), (230, 231, 236)

# Row 1: Freefall's own speed benchmark (same 5 scenarios for both agents).
# (title, subtitle, unit, higher_is_better, [(label, value, is_echo)])
FF = "Freefall's speed benchmark"
PANELS = [
    ("Search the web", FF, "ms", False, [("Echo", 2785, True), ("Freefall", 3057, False)]),
    ("Click a button", FF, "ms", False, [("Echo", 2735, True), ("Freefall", 2988, False)]),
    ("Find on screen", FF + ", success", "%", True, [("Echo", 100.0, True), ("Freefall", 0.0, False)]),
    ("Real desktop tasks", "16 tasks, one round, vs estimate", "s", False, [("Echo", 100.1, True), ("Person (est.)", 351.0, False)]),
]
# Row 2: every vision model we ran on the same 72 Windows 11 targets (best setting of each).
MODELS = [  # label, accuracy %, median ms per click, is_echo
    ("Echo Vision 1 (9B)", 83.3, 958, True),
    ("Holo4 (35B)", 81.9, 3777, False),
    ("GUI-Owl 1.5 (8B)", 80.6, 1454, False),
    ("UI-Mate (9B)", 72.2, 2235, False),
    ("Holo 3.1 (9B)", 72.2, 1658, False),
    ("UI-Venus 2 (9B)", 70.8, 1596, False),
    ("OpenSkydive (9B)", 52.8, 2912, False),
    ("Gemini Flash-Lite (cloud)", 30.6, 857, False),
]
WIDE = [
    ("Click accuracy", "Same 72 real Windows 11 targets, every model we ran", "%", True, [(m[0], m[1], m[3]) for m in MODELS]),
    ("Time per click", "Same 72 targets, median, on one RX 7800 XT", "ms", False, [(m[0], m[2], m[3]) for m in MODELS if "cloud" not in m[0]]),
]

SOURCES = ("Top row: Freefall's own benchmark harness (github.com/walidboulanouar/freefall, BENCHMARKS.md). Echo ran the same "
           "scenarios on Windows 11; Freefall numbers are the ones it publishes. Person: our estimate for a skilled user, not timed. Bottom row: open models ran locally "
           "(llama.cpp, Vulkan) on the same PC, Gemini through its API; same 72 targets for all, each model is shown at its best setting.")


def font(path, size):
    return ImageFont.truetype(path, size * S)


def fmt(v, unit):
    if unit == "%":
        return (f"{v:.1f}" if v % 1 else f"{v:.0f}") + "%"
    if unit == "ms":
        return f"{v:,.0f} ms"
    return (f"{v:.1f}" if v < 100 else f"{v:.0f}") + " s"


def gradient_bar(w, h):
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        t = y / max(1, h - 1)
        if t < 0.5:
            a, b, u = PEACH, PINK, t * 2
        else:
            a, b, u = PINK, PURPLE, (t - 0.5) * 2
        c = tuple(round(a[i] + (b[i] - a[i]) * u) for i in range(3))
        for x in range(w):
            px[x, y] = c
    return im


def rounded_mask(w, h, r):
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1], r, fill=255)
    return m


def panel(img, x0, y0, pw, ph, spec):
    title, sub, unit, higher, bars = spec
    d = ImageDraw.Draw(img)
    d.text((x0, y0), title, font=font(FONT_B, 19), fill=INK)
    d.text((x0, y0 + 27 * S), sub, font=font(FONT, 13), fill=SUB)
    arrow = "\u2191 Higher is better" if higher else "\u2193 Lower is better"
    af = font(FONT_SB, 12)
    tw = d.textlength(arrow, font=af)
    d.rounded_rectangle([x0, y0 + 48 * S, x0 + tw + 16 * S, y0 + 70 * S], 11 * S, fill=(246, 240, 250))
    d.text((x0 + 8 * S, y0 + 50 * S), arrow, font=af, fill=PURPLE)
    top, base = y0 + 116 * S, y0 + ph - 46 * S
    d.line([(x0, base), (x0 + pw, base)], fill=LINE, width=S)
    vmax = max(v for _, v, _ in bars) or 1
    n = len(bars)
    slot = pw / n
    bw = min(int(slot * 0.62), 92 * S)
    grey_i = 0
    for i, (label, v, echo) in enumerate(bars):
        cx = x0 + slot * (i + 0.5)
        h = max(int((base - top) * (v / vmax)), 3 * S)
        bx, by = int(cx - bw / 2), base - h
        if echo:
            bar = gradient_bar(bw, h)
            img.paste(bar, (bx, by), rounded_mask(bw, h, 8 * S))
        else:
            d.rounded_rectangle([bx, by, bx + bw, base], 8 * S, fill=GREYS[grey_i % len(GREYS)])
            grey_i += 1
        val = fmt(v, unit)
        f = font(FONT_B if echo else FONT_SB, 17 if echo else 15)
        tw = d.textlength(val, font=f)
        d.text((cx - tw / 2, by - 26 * S), val, font=f, fill=INK if echo else SUB)
        lf = font(FONT_SB if echo else FONT, 12)
        lw = d.textlength(label, font=lf)
        d.text((cx - lw / 2, base + 10 * S), label, font=lf, fill=INK if echo else SUB)


def hpanel(img, x0, y0, pw, ph, spec):
    title, sub, unit, higher, bars = spec
    d = ImageDraw.Draw(img)
    d.text((x0, y0), title, font=font(FONT_B, 19), fill=INK)
    d.text((x0, y0 + 27 * S), sub, font=font(FONT, 13), fill=SUB)
    arrow = "\u2191 Higher is better" if higher else "\u2193 Lower is better"
    af = font(FONT_SB, 12)
    tw = d.textlength(arrow, font=af)
    d.rounded_rectangle([x0, y0 + 48 * S, x0 + tw + 16 * S, y0 + 70 * S], 11 * S, fill=(246, 240, 250))
    d.text((x0 + 8 * S, y0 + 50 * S), arrow, font=af, fill=PURPLE)
    bars = sorted(bars, key=lambda b: -b[1] if higher else b[1])
    top = y0 + 88 * S
    rowh = (ph - 100 * S) / len(bars)
    lab_w = 190 * S
    val_w = 80 * S
    span = pw - lab_w - val_w
    vmax = max(v for _, v, _ in bars) or 1
    for i, (label, v, echo) in enumerate(bars):
        cy = top + rowh * (i + 0.5)
        bh = int(rowh * 0.62)
        lf = font(FONT_B if echo else FONT, 13)
        d.text((x0, cy - 10 * S), label, font=lf, fill=INK if echo else SUB)
        w = max(int(span * v / vmax), 3 * S)
        bx, by = x0 + lab_w, int(cy - bh / 2)
        if echo:
            g = gradient_bar(w, bh).rotate(90, expand=True).resize((w, bh))
            img.paste(g, (bx, by), rounded_mask(w, bh, 6 * S))
        else:
            d.rounded_rectangle([bx, by, bx + w, by + bh], 6 * S, fill=GREYS[0])
        vf = font(FONT_B if echo else FONT_SB, 14)
        d.text((bx + w + 10 * S, cy - 10 * S), fmt(v, unit), font=vf, fill=INK if echo else SUB)


def main():
    cols = 4
    pw, ph, gap, pad = 330 * S, 350 * S, 48 * S, 48 * S
    wh = 420 * S
    head = 120 * S
    W = pad * 2 + cols * pw + (cols - 1) * gap
    H = head + ph + gap + wh + 100 * S
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.text((pad, 36 * S), "Echo", font=font(FONT_B, 34), fill=INK)
    d.text((pad + 92 * S, 50 * S), "voice-controlled AI agent for Windows", font=font(FONT, 17), fill=SUB)
    lx = W - pad - 300 * S
    img.paste(gradient_bar(18 * S, 18 * S), (lx, 52 * S), rounded_mask(18 * S, 18 * S, 4 * S))
    d.text((lx + 26 * S, 50 * S), "Echo", font=font(FONT_SB, 14), fill=INK)
    d.rounded_rectangle([lx + 90 * S, 52 * S, lx + 108 * S, 70 * S], 4 * S, fill=GREYS[0])
    d.text((lx + 116 * S, 50 * S), "Other projects", font=font(FONT, 14), fill=SUB)
    for i, spec in enumerate(PANELS):
        x = pad + i * (pw + gap)
        y = head
        d.rounded_rectangle([x - 18 * S, y - 18 * S, x + pw + 18 * S, y + ph], 18 * S, outline=LINE, width=S)
        panel(img, x, y, pw, ph, spec)
    y = head + ph + gap
    half = (W - 2 * pad - gap) // 2
    for i, spec in enumerate(WIDE):
        x = pad + i * (half + gap)
        d.rounded_rectangle([x - 18 * S, y - 18 * S, x + half + 18 * S, y + wh], 18 * S, outline=LINE, width=S)
        hpanel(img, x, y, half, wh, spec)
    # footnote, wrapped
    f = font(FONT, 11)
    words, line, yy = SOURCES.split(), "", H - 66 * S
    for w in words:
        t = (line + " " + w).strip()
        if d.textlength(t, font=f) > W - 2 * pad:
            d.text((pad, yy), line, font=f, fill=(150, 152, 162))
            yy += 17 * S
            line = w
        else:
            line = t
    d.text((pad, yy), line, font=f, fill=(150, 152, 162))
    img.resize((W // S, H // S), Image.LANCZOS).save(OUT, optimize=True)
    print(OUT)


if __name__ == "__main__":
    main()
