"""Regression tests for BRIEF-16 items 1 & 2: refused planner lines and
unconfirmed-input guards must become planner feedback for a fresh re-plan,
never terminating the task."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image, ImageDraw

from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.live.agent import STALE_STEP, LiveAgent, is_replan_refusal
from freefall.live.fake import FakeLiveBackend
from freefall.live.resolve import Found, Resolver
from freefall.types import Frame


def _frame(color="white", rect=None, size=(1280, 720), seq_t=0.0, *, settled: bool = True):
    im = Image.new("RGB", size, color)
    if rect:
        ImageDraw.Draw(im).rectangle(rect, fill="black")
    buf = BytesIO()
    im.save(buf, "JPEG")
    meta = {"settled": True} if settled else {}
    return Frame(buf.getvalue(), size[0], size[1], seq_t, meta=meta)


class _ScriptedCloud:
    vendor = "fake"
    model = "fake"

    def __init__(self, replies):
        self._replies = iter(replies)
        self.prompts: list[str] = []

    async def stream(self, messages, images=(), max_tokens=200):
        self.prompts.append(messages[-1].content)
        yield next(self._replies)


def _make_agent(live_act, *, cands=None, caps=()):
    ring = FrameRing()
    ring.push(_frame("white", seq_t=1.0))

    async def ax_query():
        return list(cands or [])

    session = SimpleNamespace(
        ring=ring,
        clock=SessionClock(),
        state={"front_program": "explorer.exe", "front_title": "explorer_undo_rename"},
        capabilities=set(caps),
        cfg=SimpleNamespace(operator="owl:http://127.0.0.1:9", provider="fake:plan"),
        emit=AsyncMock(),
        live_turn=lambda: nullcontext(True),
        live_act=AsyncMock(side_effect=live_act),
    )
    resolver = Resolver(ax_query, None, ring.newest, ring=ring)
    agent = LiveAgent(session, FakeLiveBackend(), resolver, None)
    agent.operator = "owl:http://127.0.0.1:9"
    agent.skills.tips = lambda *a: []
    agent._frame_sent_mono = float("inf")
    return agent, session, ring


def test_refused_raw_coordinates_becomes_planner_feedback_not_task_failure(monkeypatch):
    """BRIEF-16 #1 (explorer_undo_rename 03:21): a refused raw-coordinate click
    must be fed back to the planner to re-plan, never ending the task."""
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    cands = [{"role": "text", "title": "draft_v1.txt", "x": 200, "y": 200, "w": 120, "h": 24}]
    sent_lines: list[str] = []

    async def live_act(lines):
        sent_lines.append(lines[0])
        ring.push(_frame("gray", rect=(200, 200, 320, 224), seq_t=len(sent_lines) + 1.0))
        return [f"{lines[0]} (ok)"]

    agent, _, ring = _make_agent(live_act, cands=cands)
    # Planner writes raw coordinates four different times before using a named target:
    # previously the 4th refusal hit `failures >= 4` and ended the whole task.
    cloud = _ScriptedCloud([
        "click 1100 420\npress ctrl+z",
        "click 1050 400\npress ctrl+z",
        "click 1000 380\npress ctrl+z",
        "click 950 360\npress ctrl+z",
        'click @"draft_v1.txt"\npress ctrl+z',
        'done "Renamed and undone"',
    ])
    agent._plan_cloud_provider = lambda: cloud

    out = asyncio.run(agent.tool_operate("undo rename and rename draft_v1.txt"))
    assert out["ok"] is True, out
    assert out["summary"] == "Renamed and undone"
    # Raw coordinates were never dispatched; named click + ctrl+z were.
    assert any(line.startswith("click 260 212") for line in sent_lines), sent_lines
    assert "press ctrl+z" in sent_lines
    assert not any("1100 420" in line for line in sent_lines)
    # Planner received explicit refusal feedback naming the refused line.
    assert "refused [click 1100 420]" in cloud.prompts[1]
    assert "not raw coordinates" in cloud.prompts[1]
    assert 'click @"visible description"' in cloud.prompts[1]
    # Nothing ran on the refused turn, so settle_ms was 0 (no wasted 1s wait).
    assert out["trace"][0]["settle_ms"] == 0


def test_unconfirmed_input_guard_blocks_resend_and_continues_with_fresh_look(monkeypatch):
    """BRIEF-16 #2 (sort 03:24): Previous input unconfirmed must still refuse to
    resend the same click, but continue with a fresh look instead of stopping."""
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    cands = [{"role": "text", "title": "notes.txt", "x": 200, "y": 200, "w": 100, "h": 24}]
    sent_lines: list[str] = []

    async def live_act(lines):
        sent_lines.append(lines[0])
        if lines[0].startswith("click "):
            # Identical screenshot after click -> pointer_effect sees no change
            # -> sets self._uncertain_input = "click 250 212".
            ring.push(_frame("white", seq_t=len(sent_lines) + 1.0))
        else:
            ring.push(_frame("gray", seq_t=len(sent_lines) + 1.0))
        return [f"{lines[0]} (ok)"]

    agent, _, ring = _make_agent(live_act, cands=cands)
    cloud = _ScriptedCloud([
        'click @"notes.txt"',
        # Planner retries the same click inside a different batch -> blocked by guard!
        'click @"notes.txt"\npress ctrl+x',
        # Planner sees feedback and switches strategy to keyboard shortcut.
        "press ctrl+x",
        'done "Moved notes.txt"',
    ])
    agent._plan_cloud_provider = lambda: cloud

    out = asyncio.run(agent.tool_operate("move notes.txt into Text"))
    assert out["ok"] is True, out
    # Guard prevented resending the click: only 1 click was ever sent, then ctrl+x ran.
    assert [l for l in sent_lines if l.startswith("click ")] == ["click 250 212"]
    assert "press ctrl+x" in sent_lines
    # Planner was told why it was refused and asked to change strategy.
    assert "Previous input unconfirmed" in cloud.prompts[2]
    assert 'refused [click @"notes.txt"]' in cloud.prompts[2]


def test_stale_target_and_stale_step_replan_with_fresh_frame(monkeypatch):
    """stale_target (sort L422/L427) must never end the task and must allow
    retrying the same named target on the fresh screen once coordinates update."""
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    cands = [{"role": "button", "title": "Text", "x": 300, "y": 300, "w": 80, "h": 24}]
    calls = 0

    async def live_act(lines):
        nonlocal calls
        calls += 1
        if calls <= 5:
            # Screen shifted 5 times in a row (more than old failures >= 4 limit)
            ring.push(_frame("white", rect=(300 + calls * 10, 300, 380 + calls * 10, 324), seq_t=calls + 1.0))
            return [f"{lines[0]} (error: stale_target)"]
        ring.push(_frame("gray", rect=(300, 300, 380, 324), seq_t=calls + 1.0))
        return [f"{lines[0]} (ok)"]

    agent, _, ring = _make_agent(live_act, cands=cands)
    # Planner retries the exact same named click after each stale_target:
    # must NOT hit last_refused_lines repeat block and must NOT stop at failures >= 4.
    cloud = _ScriptedCloud([
        'click @"Text"',
        'click @"Text"',
        'click @"Text"',
        'click @"Text"',
        'click @"Text"',
        'click @"Text"',
        'done "Opened Text"',
    ])
    agent._plan_cloud_provider = lambda: cloud

    out = asyncio.run(agent.tool_operate("open Text folder"))
    assert out["ok"] is True, out
    assert calls == 6
    assert "stale_target" in cloud.prompts[1]
    assert "already refused" not in cloud.prompts[2]


def test_stale_step_waits_for_fresh_frame_before_next_plan(monkeypatch):
    """When _need_frame_after is set (STALE_STEP), _operate_plan waits for a
    newer frame before calling the planner again so the next command can run."""
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    sent = []

    async def live_act(lines):
        sent.append(lines[0])
        ring.push(_frame("gray", seq_t=len(sent) + 2.0))
        return [f"{lines[0]} (ok)"]

    agent, _, ring = _make_agent(live_act)
    agent._need_frame_after = ring.seq  # simulate stale screen after unconfirmed step

    async def push_fresh_soon():
        await asyncio.sleep(0.05)
        ring.push(_frame("white", rect=(10, 10, 50, 50), seq_t=1.5))

    cloud = _ScriptedCloud([
        "press tab",
        "press ctrl+s",
        'done "Saved"',
    ])
    agent._plan_cloud_provider = lambda: cloud

    async def run():
        pusher = asyncio.create_task(push_fresh_soon())
        try:
            return await agent.tool_operate("save file")
        finally:
            await pusher

    out = asyncio.run(run())
    assert out["ok"] is True, out
    assert "No fresh screen after input" in cloud.prompts[1]
    assert sent == ["press ctrl+s"]


def test_repeated_refused_lines_do_not_claim_they_already_ran(monkeypatch):
    """Refused lines must not be saved as last_lines or reported as 'they already ran'."""
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    async def live_act(lines):
        ring.push(_frame("gray", seq_t=2.0))
        return [f"{lines[0]} (ok)"]

    agent, _, ring = _make_agent(live_act)
    cloud = _ScriptedCloud([
        "click 1100 420",
        "click 1100 420",
        "press ctrl+z",
        'done "Undone"',
    ])
    agent._plan_cloud_provider = lambda: cloud

    out = asyncio.run(agent.tool_operate("undo"))
    assert out["ok"] is True, out
    assert "they already ran" not in cloud.prompts[2]
    assert "refused" in cloud.prompts[2].lower()


def test_safety_denial_is_never_a_soft_replan_refusal(monkeypatch):
    """Safety floors (denied:) must stay real failures, never soft refusals."""
    assert not is_replan_refusal('click 10 20 (denied: target is button "Delete")')
    assert not is_replan_refusal("denied: dangerous shell text")
    assert not is_replan_refusal("Input timed out. " + STALE_STEP)
    assert is_replan_refusal("'click 1100 420': use @\"description\" or a find ref, not raw coordinates")
    assert is_replan_refusal("Previous input unconfirmed. No second input sent. Change strategy.")
    assert is_replan_refusal(STALE_STEP)
    assert is_replan_refusal("click 755 306 (error: stale_target)")

    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    async def deny_act(lines):
        return [f'{lines[0]} (denied: target is button "Delete")']

    agent, _, _ = _make_agent(deny_act)
    cloud = _ScriptedCloud([f"press f{i}" for i in (3, 4, 5, 6, 7, 8)])
    agent._plan_cloud_provider = lambda: cloud

    out = asyncio.run(agent.tool_operate("delete something"))
    assert out["ok"] is False
    assert "denied" in out["summary"]
    assert len(cloud.prompts) == 4  # stopped at failures == 4


def test_scattered_refusals_across_long_task_reset_on_progress(monkeypatch):
    """Scattered refusals interleaved with successful steps never accumulate to
    kill a long multi-step task."""
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    cands = [{"role": "text", "title": "notes.txt", "x": 100, "y": 100, "w": 80, "h": 24}]
    sent = []

    async def live_act(lines):
        sent.append(lines[0])
        ring.push(_frame("gray", rect=(100, 100, 180, 124), seq_t=len(sent) + 1.0))
        return [f"{lines[0]} (ok)"]

    agent, _, ring = _make_agent(live_act, cands=cands)
    # 5 separate refusals interleaved with real progress: must succeed!
    cloud = _ScriptedCloud([
        "click 100 100",
        "press ctrl+a",
        "click 200 200",
        "press ctrl+c",
        "click 300 300",
        "press ctrl+v",
        "click 400 400",
        "press ctrl+z",
        "click 500 500",
        'done "All steps completed"',
    ])
    agent._plan_cloud_provider = lambda: cloud

    out = asyncio.run(agent.tool_operate("sort files"))
    assert out["ok"] is True, out
    assert sent == ["press ctrl+a", "press ctrl+c", "press ctrl+v", "press ctrl+z"]
