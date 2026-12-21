"""Regression tests for BRIEF-16 item 3: timeout root causes in
obs_video_specs, vscode_fib_run, and excalidraw_flow."""

from __future__ import annotations

import asyncio
import time
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image, ImageDraw

from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.decide.base import Answer
from freefall.live import owl_plan, skills
from freefall.live.agent import LiveAgent, repair_line
from freefall.live.app_tips import APP_TIPS
from freefall.live.fake import FakeLiveBackend
from freefall.live.local import LocalLiveBackend
from freefall.live.resolve import Resolver
from freefall.types import Frame


def _frame(color="white", rect=None, size=(1280, 720), seq_t=0.0, *, settled: bool = False, changed: bool = True):
    im = Image.new("RGB", size, color)
    if rect:
        ImageDraw.Draw(im).rectangle(rect, fill="black")
    buf = BytesIO()
    im.save(buf, "JPEG")
    meta = {"settled": True} if settled else {}
    return Frame(buf.getvalue(), size[0], size[1], seq_t, changed=changed, meta=meta)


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
    ring.push(_frame("white", seq_t=1.0, settled=True))

    async def ax_query():
        return list(cands or [])

    session = SimpleNamespace(
        ring=ring,
        clock=SessionClock(),
        state={"front_program": "obs64.exe", "front_title": "OBS"},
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


def test_effect_settled_catches_quiet_screen_and_falls_back_on_animation():
    """Windows settled frames arrive at 0.5-0.7 s on quiet screens and up to 1.5 s
    on animating screens; _effect must not spuriously return None / STALE_STEP."""

    async def run():
        # Case A: settled arrives at 0.65 s (just past old 0.6 s FRESH_FRAME_WAIT_S).
        agent, _, ring = _make_agent(lambda lines: [f"{lines[0]} (ok)"], caps=("settled",))
        before = ring.newest()

        async def push_settled():
            await asyncio.sleep(0.65)
            ring.push(_frame("white", rect=(100, 100, 200, 140), seq_t=2.0, settled=True))

        pusher = asyncio.create_task(push_settled())
        eff = await agent._effect(before, "click 150 120", 0.6)
        await pusher
        assert eff is not None and eff["changed"] is True

        # Case B: animating screen pushes unsettled post-action frames but never settles in time.
        agent2, _, ring2 = _make_agent(lambda lines: [f"{lines[0]} (ok)"], caps=("settled",))
        before2 = ring2.newest()
        ring2.push(_frame("white", rect=(100, 100, 200, 140), seq_t=2.0, settled=False))
        eff2 = await agent2._effect(before2, "click 150 120", 0.1)
        assert eff2 is not None and eff2["changed"] is True

        # Case C: genuinely stale stream (no post-action frame at all) still returns None.
        agent3, _, ring3 = _make_agent(lambda lines: [f"{lines[0]} (ok)"], caps=("settled",))
        before3 = ring3.newest()
        eff3 = await agent3._effect(before3, "click 150 120", 0.05)
        assert eff3 is None

    asyncio.run(run())


def test_deferred_done_preserves_summary_so_closed_dialog_is_not_reopened(monkeypatch):
    """BRIEF-16 #3 (obs_video_specs): when done is held after a click with
    NO_EFFECT, the planner keeps the read summary in history instead of forgetting
    it and reopening Settings."""
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    cands = [{"role": "button", "title": "Cancel", "x": 800, "y": 500, "w": 80, "h": 30}]

    async def live_act(lines):
        # Push identical frame so pointer_effect reports NO_EFFECT and holds done.
        ring.push(_frame("white", seq_t=2.0, settled=True))
        return [f"{lines[0]} (ok)"]

    agent, _, ring = _make_agent(live_act, cands=cands)
    cloud = _ScriptedCloud([
        'click @"Cancel"\ndone "Base Canvas Resolution is 2560x1440 and FPS is 60."',
        'done "Base Canvas Resolution is 2560x1440 and FPS is 60."',
    ])
    agent._plan_cloud_provider = lambda: cloud

    out = asyncio.run(agent.tool_operate("read OBS resolution and FPS, close Settings, tell me both"))
    assert out["ok"] is True, out
    assert "2560x1440" in out["summary"] and "60" in out["summary"]
    assert "held done summary: Base Canvas Resolution is 2560x1440 and FPS is 60." in cloud.prompts[1]


def test_screen_shows_done_handles_read_and_close_prompt():
    """_screen_shows_done instructs the decider that closing a dialog after
    reading values counts as completed when the summary gives the answer."""
    seen = []

    class FakeDecider:
        async def decide(self, questions, *, images=()):
            seen.append(questions[0].instructions)
            return [Answer("done", "predicate", probability=0.95)]

    agent, _, ring = _make_agent(lambda lines: [f"{lines[0]} (ok)"])
    agent.decider = FakeDecider()
    agent.request_text = "Open OBS Settings, read Base Canvas Resolution and FPS, close Settings, tell me both"
    p = asyncio.run(agent._screen_shows_done("Base Canvas Resolution is 2560x1440 and FPS is 60."))
    assert p == 0.95
    assert seen and "close a dialog or panel" in seen[0]


def test_wait_turn_waits_for_visual_change_instead_of_spinning_at_120ms(monkeypatch):
    """Explicit `wait` turns wait for a changed frame (up to 2 s) rather than
    exiting after wait_still's 0.12 s FIRST threshold and burning cloud calls."""
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    agent, _, ring = _make_agent(lambda lines: [f"{lines[0]} (ok)"])
    cloud = _ScriptedCloud(["wait", 'done "OBS opened"'])
    agent._plan_cloud_provider = lambda: cloud
    call_times: list[float] = []
    orig_stream = cloud.stream

    async def timed_stream(messages, images=(), max_tokens=200):
        call_times.append(time.monotonic())
        async for chunk in orig_stream(messages, images=images, max_tokens=max_tokens):
            yield chunk

    cloud.stream = timed_stream

    async def run():
        async def app_appears():
            await asyncio.sleep(0.28)
            ring.push(_frame("gray", seq_t=2.0, changed=True))

        t = asyncio.create_task(app_appears())
        try:
            return await agent.tool_operate("open OBS Studio")
        finally:
            await t

    out = asyncio.run(run())
    assert out["ok"] is True, out
    assert len(call_times) == 2
    # Must have waited past the 0.28 s frame arrival (old wait_still returned at 0.12 s).
    assert call_times[1] - call_times[0] >= 0.25


def test_owl_plan_parses_and_executes_named_drag(monkeypatch):
    """BRIEF-16 #3 (excalidraw_flow / sort): drag lines must parse in owl_plan,
    repair common near-misses, and resolve both named endpoints through _operate_plan."""
    lines, end, _ = owl_plan.parse('click @"Rectangle"\ndrag @"left of canvas" @"center of canvas"')
    assert lines == ['click @"Rectangle"', 'drag @"left of canvas" @"center of canvas"'] and end is None
    assert repair_line('drag @"Source Box" to @"Target Box"') == 'drag @"Source Box" @"Target Box"'
    assert repair_line('drag "Source Box" "Target Box"') == 'drag @"Source Box" @"Target Box"'
    assert repair_line('drag "Source Box" to "Target Box"') == 'drag @"Source Box" @"Target Box"'
    assert repair_line("drag @t1 to @t2") == "drag @t1 @t2"
    # Raw coordinates stay untouched so _resolve_line still refuses them.
    assert repair_line("drag 100 200 300 400") == "drag 100 200 300 400"

    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    cands = [
        {"role": "button", "title": "Source Box", "x": 100, "y": 200, "w": 40, "h": 40},
        {"role": "button", "title": "Target Box", "x": 400, "y": 200, "w": 40, "h": 40},
    ]
    sent: list[str] = []

    async def live_act(batch):
        sent.append(batch[0])
        ring.push(_frame("gray", rect=(100, 200, 440, 240), seq_t=len(sent) + 1.0, settled=True))
        return [f"{batch[0]} (ok)"]

    agent, _, ring = _make_agent(live_act, cands=cands)
    cloud = _ScriptedCloud(['drag @"Source Box" to @"Target Box"\ndone "Drawn"'])
    agent._plan_cloud_provider = lambda: cloud

    out = asyncio.run(agent.tool_operate("draw flowchart"))
    assert out["ok"] is True, out
    assert sent == ["drag 120 220 420 220"]


def test_read_goal_holds_done_after_open_while_non_read_finishes_in_one_step(monkeypatch):
    """madrid flakiness: an open + done reply on a question/read goal holds done
    for one look at the opened page, whereas a non-read open + done (amazon) stays 1 step."""
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")

    async def live_act_read(lines):
        ring1.push(_frame("gray", seq_t=2.0, settled=True))
        return [f"{lines[0]} (ok)"]

    agent1, _, ring1 = _make_agent(live_act_read, caps=("settled",))
    cloud1 = _ScriptedCloud([
        'open "https://en.wikipedia.org/wiki/Madrid"\ndone "About 3.4 million"',
        'done "Madrid has a population of 3.4 million according to Wikipedia."',
    ])
    agent1._plan_cloud_provider = lambda: cloud1
    out1 = asyncio.run(agent1.tool_operate("What is the population of Madrid? Look it up on Wikipedia and tell me"))
    assert out1["ok"] is True, out1
    assert len(cloud1.prompts) == 2
    assert "held done: inspect the newly opened page or app" in cloud1.prompts[1]

    async def live_act_nav(lines):
        ring2.push(_frame("gray", seq_t=2.0, settled=True))
        return [f"{lines[0]} (ok)"]

    agent2, _, ring2 = _make_agent(live_act_nav, caps=("settled",))
    cloud2 = _ScriptedCloud([
        'open "https://www.amazon.com/s?k=USB-C+hub"\ndone "Opened Amazon search"',
        'done "Opened Amazon search"',
    ])
    agent2._plan_cloud_provider = lambda: cloud2
    out2 = asyncio.run(agent2.tool_operate("Search Amazon in Edge for a USB-C hub, don't buy anything"))
    assert out2["ok"] is True, out2
    # 2026-12-21: every open is looked at once before done (an app can open on an error popup).
    assert len(cloud2.prompts) == 2


def test_local_done_retry_carries_previous_summary_and_visibility_hint():
    """When tool_done doubts the screen on try 1, LocalLiveBackend passes the
    previously reported summary and loading/scroll guidance into retry operate."""

    async def run():
        backend = LocalLiveBackend("default")
        backend._goal = "Open OBS Settings, read resolution and FPS, close Settings, tell me both"
        backend._summary = "Base Canvas Resolution is 2560x1440, FPS is 60."
        cid = "local_done_1"
        backend._phase[cid] = "done"
        await backend.send_tool_result(cid, "done", {"ok": False, "error": "Not done"})
        ev = await asyncio.wait_for(backend._q.get(), timeout=1.0)
        assert ev.kind == "tool_call" and ev.name == "operate"
        goal = ev.args["goal"]
        assert "2560x1440" in goal
        assert "scroll" in goal and "loading" in goal

    asyncio.run(run())


def test_new_app_tips_pass_safety_clean_and_length():
    for app in ("obs64", "code"):
        for tip in APP_TIPS[app]:
            assert len(tip) < 160, f"{app}: too long: {tip}"
            assert skills.clean(tip) == tip, f"{app}: failed clean(): {tip}"
