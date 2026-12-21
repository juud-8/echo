"""Tests for BRIEF-20 #4 cloud planner speedup, image shrink, and telemetry."""
from __future__ import annotations

import asyncio
import io
from PIL import Image

from freefall.config import Config
from freefall.live import owl_plan
from freefall.live.agent import _choose_plan_thinking
from freefall.types import Frame


def test_step_adaptive_thinking_mode():
    # Clean forward steps (step 1-5) run with thinking disabled (~500 ms TTFT)
    assert _choose_plan_thinking("adaptive_fast", step=1) == "off"
    assert _choose_plan_thinking("adaptive_fast", step=2) == "off"
    assert _choose_plan_thinking("adaptive_fast", step=5) == "off"
    # Surprises or step >= 6 escalate automatically to low adaptive thinking
    assert _choose_plan_thinking("adaptive_fast", step=1, refusals=1) == "low"
    assert _choose_plan_thinking("adaptive_fast", step=2, failures=1) == "low"
    assert _choose_plan_thinking("adaptive_fast", step=2, repeats=1) == "low"
    assert _choose_plan_thinking("adaptive_fast", step=2, unresolved=True) == "low"
    assert _choose_plan_thinking("adaptive_fast", step=1, done_refusals=1) == "low"
    assert _choose_plan_thinking("adaptive_fast", step=6) == "low"
    # Explicit config overrides always win
    assert _choose_plan_thinking("low", step=1) == "low"
    assert _choose_plan_thinking("off", step=5, failures=2) == "off"


def test_shrink_cloud_frame_and_next_cloud_meta():
    im = Image.new("RGB", (1920, 1080), (40, 80, 120))
    for x in range(0, 1920, 16):
        im.putpixel((x, x % 1080), (255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    big = Frame(buf.getvalue(), 1920, 1080, 1.0, seq=7, meta={"window": "w1"})

    small = owl_plan.shrink_cloud_frame(big, max_width=960, quality=78)
    assert small.width == 960
    assert small.height == 540
    assert small.seq == 7
    assert small.meta["window"] == "w1"
    assert len(small.jpeg) < len(big.jpeg)

    meta_seen = {}
    sent_kw = {}

    class FakeProvider:
        async def stream(self, messages, **kw):
            sent_kw.update(kw)
            yield 'open "Calculator"\ndone "Opened"\n'

    planner = owl_plan.Planner("Open Calculator", [])
    lines, end, said, _ = asyncio.run(
        owl_plan.next_cloud(
            planner,
            FakeProvider(),
            big,
            [],
            thinking="off",
            image_width=960,
            on_meta=meta_seen.update,
        )
    )
    assert lines == ['open "Calculator"']
    assert end == "done"
    assert meta_seen["img_wh"] == "960x540"
    assert meta_seen["img_kb"] > 0
    assert sent_kw["images"][0].width == 960


def test_config_exposes_planner_switches():
    c = Config()
    assert c.plan_model == ""
    assert c.plan_thinking == "adaptive_fast"
    assert c.plan_cloud_width == 960
