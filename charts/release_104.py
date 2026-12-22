"""Echo 1.0.4 vs 1.0.3: average time to finish a task, big enough to read on a phone.
usage: release_104.py <logs of bench/run_matrix.sh>...  -> echo-1.0.4.png"""
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw

import bench_grid as g

S, OUT = g.S, Path(__file__).with_name("echo-1.0.4.png")
# Every real-work task that was timed. The average covers all of them; SHOW get their own bars.
TASKS = {"ps_canvas_undo": "Photoshop", "vscode_fib_run": "VS Code", "pro_vscode_fix_pytest": "VS Code tests",
         "blender_red_cube": "Blender", "obs_video_specs": "OBS", "waa_calc_to_notepad": "Two apps",
         "waa20_paint_03": "Paint", "waa20_fe_02": "Move files", "sort": "Sort files", "explorer_undo_rename": "Explorer"}
SHOW = sys.argv[1].split(",")


def read(logs):
    runs = {}
    for log in logs:
        for line in Path(log).read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"(v103|stream)-new \| [\d:]+ \| (\w+) \| live \| (\w+) \| ([\d.]*) \|", line)
            if m and m[2] in TASKS:
                runs.setdefault(m[2], {}).setdefault(m[1], []).append(float(m[4]) if m[3] == "OK" else None)
    return runs


def mean(xs):
    return sum(xs) / len(xs)


def middle(xs):
    """The middle run, a failed one counting as the slowest: one cold app start cannot decide a task."""
    return sorted(xs, key=lambda x: float("inf") if x is None else x)[len(xs) // 2]


def center(d, x, y, text, font, fill):
    d.text((x - d.textlength(text, font=font) / 2, y), text, font=font, fill=fill)


def main():
    runs = read(sys.argv[2:])
    fair = [t for t in runs if len(runs[t]) == 2 and middle(runs[t]["v103"]) and middle(runs[t]["stream"])]
    for t in runs:
        print(f"{t:24}", runs[t])
    old, new = (mean([middle(runs[t][v]) for t in fair]) for v in ("v103", "stream"))
    done = {v: (sum(x is not None for t in runs for x in runs[t].get(v, [])), sum(len(runs[t].get(v, [])) for t in runs)) for v in ("v103", "stream")}
    print(f"average of {len(fair)} tasks: {old:.1f} -> {new:.1f} s, {100 * (1 - new / old):.0f}% less, {old / new:.2f}x; finished {done}")
    W, H, pad = 1200 * S, 1200 * S, 70 * S
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d, F = ImageDraw.Draw(img), g.font
    d.text((pad, 50 * S), f"Echo is now {old / new:.1f}x faster", font=F(g.FONT_B, 76), fill=g.INK)
    d.text((pad, 158 * S), "Average time to finish a task on Windows", font=F(g.FONT, 38), fill=g.SUB)
    x = pad
    for echo, label in ((False, "Old (1.0.3)"), (True, "New (1.0.4)")):
        if echo:
            img.paste(g.gradient_bar(34 * S, 34 * S), (int(x), 236 * S), g.rounded_mask(34 * S, 34 * S, 8 * S))
        else:
            d.rounded_rectangle([x, 236 * S, x + 34 * S, 270 * S], 8 * S, fill=g.GREYS[0])
        d.text((x + 48 * S, 230 * S), label, font=F(g.FONT_SB, 32), fill=g.INK)
        x += 290 * S
    groups = [("Average", old, new)] + [(TASKS[t], middle(runs[t]["v103"]), middle(runs[t]["stream"])) for t in SHOW]
    top, base = 390 * S, H - 150 * S
    vmax = max(v for _, a, b in groups for v in (a, b))
    slot = (W - 2 * pad) / len(groups)
    bw = int(slot * 0.36)
    d.line([(pad, base), (W - pad, base)], fill=g.LINE, width=2 * S)
    for i, (label, a, b) in enumerate(groups):
        cx = pad + slot * (i + 0.5)
        for v, bx, echo in ((a, cx - bw - 3 * S, False), (b, cx + 3 * S, True)):
            h = max(int((base - top) * v / vmax), 6 * S)
            bx, by = int(bx), int(base - h)
            if echo:
                img.paste(g.gradient_bar(bw, h), (bx, by), g.rounded_mask(bw, h, 10 * S))
                d.rectangle([bx, base - 10 * S, bx + bw - 1, base - 1], fill=g.PURPLE)
            else:
                d.rounded_rectangle([bx, by, bx + bw, base - 1], 10 * S, fill=g.GREYS[0])
                d.rectangle([bx, base - 10 * S, bx + bw, base - 1], fill=g.GREYS[0])
            center(d, bx + bw / 2, by - 50 * S, f"{v:.0f} s", F(g.FONT_B if echo else g.FONT_SB, 34), g.INK if echo else g.SUB)
        center(d, cx, base + 18 * S, label, F(g.FONT_B if i == 0 else g.FONT_SB, 34), g.INK)
    center(d, W / 2, H - 62 * S, f"Average of {len(fair)} real tasks, middle of 3 runs, same PC and same AI models", F(g.FONT, 26), g.SUB)
    img.resize((W // S, H // S), Image.LANCZOS).save(OUT, optimize=True)


if __name__ == "__main__":
    main()
