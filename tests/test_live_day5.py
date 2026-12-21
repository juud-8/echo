"""Unit tests for BRIEF-19 Day Round 5: whole-task streaming plans & UIA-first resolution."""

from __future__ import annotations

import asyncio
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from freefall.live import owl_plan
from freefall.live.agent import _needs_chunk_barrier, repair_line
from freefall.live.resolve import match_ax
from freefall.types import Frame


def _jpeg(color=(30, 60, 90)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (128, 128), color).save(buf, "JPEG")
    return buf.getvalue()


def test_match_ax_fuzzy_token_and_overlay_priority():
    # Fuzzy single-word inflection/typo (>= 0.86) resolves via UIA without falling back to vision
    cands = [
        {"role": "AXButton", "win_role": "button", "title": "Settings", "x": 900, "y": 550, "w": 80, "h": 28},
        {"role": "AXButton", "win_role": "button", "title": "Cancel", "x": 800, "y": 550, "w": 80, "h": 28},
    ]
    hit = match_ax("Settngs", cands)
    assert hit is not None
    assert hit[0]["title"] == "Settings"
    # Distinct short/unrelated words must NOT false-match
    assert match_ax("Export", cands) is None

    # Open context menuitem or dialog button beats background button of same name
    overlay_cands = [
        {"role": "AXButton", "win_role": "button", "title": "Properties", "x": 100, "y": 50, "w": 80, "h": 24},
        {"role": "AXMenuItem", "win_role": "menuitem", "title": "Properties", "x": 580, "y": 600, "w": 120, "h": 24},
    ]
    hit2 = match_ax("Properties", overlay_cands)
    assert hit2 is not None
    assert hit2[0]["role"] == "AXMenuItem"

    dialog_cands = [
        {"role": "AXButton", "win_role": "button", "title": "Save", "x": 100, "y": 50, "w": 60, "h": 24},
        {"role": "AXButton", "win_role": "button", "title": "Save", "dialog": "Save As", "x": 700, "y": 650, "w": 60, "h": 24},
    ]
    hit3 = match_ax("Save", dialog_cands)
    assert hit3 is not None
    assert hit3[0].get("dialog") == "Save As"


def test_needs_chunk_barrier():
    assert _needs_chunk_barrier('open "Documents"', "press ctrl+shift+n")
    assert _needs_chunk_barrier("press ctrl+s", "press alt+n")
    assert _needs_chunk_barrier("press ctrl+shift+e", 'click @"Download PNG"')
    assert _needs_chunk_barrier("press ctrl+shift+n", 'type "Text"')
    assert _needs_chunk_barrier('click @"Echo Zip Test" right', 'click @"Compress to"')
    assert _needs_chunk_barrier('click @"Echo Zip Test"', "press shift+f10")
    assert _needs_chunk_barrier('click @"Settings"', 'click @"Video"')
    assert not _needs_chunk_barrier('click @"Search"', 'type "hello"')
    assert not _needs_chunk_barrier('type "hello"', "press enter")


def test_next_cloud_streams_and_aborts_on_stop_event():
    async def run():
        seen: list[str] = []
        stop = asyncio.Event()
        yielded = 0

        class SlowProvider:
            async def stream(self, messages, *, images=(), tools=(), max_tokens=800, thinking=None):
                nonlocal yielded
                for chunk in ('open "Documents"\n', 'click @"BadTarget"\n', 'type "never"\n', 'done "ok"\n'):
                    yielded += 1
                    yield chunk
                    await asyncio.sleep(0)

        def on_line(pl: str):
            seen.append(pl)
            if "BadTarget" in pl:
                stop.set()

        planner = owl_plan.Planner("Test streaming abort")
        frame = Frame(_jpeg(), 128, 128, 1.0, seq=1)
        await owl_plan.next_cloud(planner, SlowProvider(), frame, [], on_line=on_line, stop_event=stop)
        assert seen == ['open "Documents"', 'click @"BadTarget"']
        assert yielded == 2  # stopped streaming immediately on surprise!

    asyncio.run(run())


def test_streaming_exec_overlaps_execution_with_sse_stream(monkeypatch):
    from tests.test_live_minicpm import mock_agent

    async def run():
        monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
        monkeypatch.setenv("ECHO_GROUND_STREAM", "0")
        events: list[str] = []

        class SlowStreamCloud:
            async def stream(self, messages, *, images=(), tools=(), max_tokens=800, thinking=None):
                events.append("yield_1")
                yield 'press ctrl+n\n'
                await asyncio.sleep(0.05)
                events.append("yield_2")
                yield 'type "hi"\n'
                await asyncio.sleep(0.02)
                yield 'done "typed"\n'

        agent = mock_agent(lambda req: None)
        agent._plan_cloud_provider = lambda: SlowStreamCloud()
        orig_run = agent._run_lines
        parent_task = asyncio.current_task()
        exec_tasks: list = []

        async def tracked_run(lines, *a, **kw):
            exec_tasks.append(asyncio.current_task())
            events.append(f"exec:{lines[0]}")
            return await orig_run(lines, *a, **kw)

        agent._run_lines = tracked_run
        out = await agent.tool_operate("write hi")
        assert out["ok"], out
        # Line 1 MUST start executing BEFORE chunk 2 finishes streaming!
        assert events.index("exec:press ctrl+n") < events.index("yield_2"), events
        # Streamed execution MUST run in the parent task that owns live_turn()!
        assert exec_tasks and all(t is parent_task for t in exec_tasks)

    asyncio.run(run())


def test_embedded_quotes_in_named_target_parse_and_match_ax():
    # 7-Zip menu item literally includes double quotes: Add to "Echo Zip Test.zip"
    raw = 'click @"Add to "Echo Zip Test.zip""'
    lines, end, _ = owl_plan.parse(raw)
    assert end is None
    assert lines == [raw]
    repaired = repair_line(lines[0])
    assert repaired == 'click @"Add to Echo Zip Test.zip"'
    assert repair_line(r'click @"Add to \"Echo Zip Test.zip\""') == 'click @"Add to Echo Zip Test.zip"'
    # Drag lines with two targets must stay intact
    assert repair_line('drag @"a.txt" @"Text"') == 'drag @"a.txt" @"Text"'
    # Stripped target matches UIA menuitem whose title has quotes
    cands = [
        {"role": "AXMenuItem", "win_role": "menuitem", "title": 'Add to "Echo Zip Test.zip"', "x": 820, "y": 500, "w": 180, "h": 24},
        {"role": "AXMenuItem", "win_role": "menuitem", "title": "Add to archive...", "x": 820, "y": 476, "w": 180, "h": 24},
    ]
    hit = match_ax("Add to Echo Zip Test.zip", cands)
    assert hit is not None
    assert hit[0]["title"] == 'Add to "Echo Zip Test.zip"'


def test_click_to_key_does_not_burn_500ms_when_client_state_arrives_with_result():
    import time
    from contextlib import contextmanager
    from unittest.mock import AsyncMock
    from freefall.capture.ring import FrameRing
    from freefall.clock import SessionClock
    from freefall.live.agent import LiveAgent
    from freefall.live.fake import FakeLiveBackend

    async def run():
        session = SimpleNamespace(
            ring=FrameRing(),
            clock=SessionClock(),
            state={"front_program": "explorer"},
            state_t=1.0,
        )

        async def live_act(lines):
            # Simulate Rust send_results() delivering client.state right before live_act resumes
            session.state_t = time.monotonic()
            return [f"{lines[0]} (ok)"]

        @contextmanager
        def live_turn():
            yield True

        session.live_act, session.live_turn = live_act, live_turn
        agent = LiveAgent(session, FakeLiveBackend(), None, None)
        agent._resolve_line = AsyncMock(side_effect=lambda line: (line, None))
        t0 = time.monotonic()
        r = await agent.tool_act(['click @"Echo Rename Test.txt"', "press ctrl+a"])
        elapsed = time.monotonic() - t0
        assert r["ok"] is True
        assert elapsed < 0.25, f"expected fast handoff without 500ms timeout, took {elapsed:.3f}s"

    asyncio.run(run())


def test_resolver_ground_cache_reuses_identical_frame_hit():
    from freefall.live.resolve import Resolver

    async def run():
        calls = 0

        class CountingGrounder:
            name = "fake"

            async def locate(self, target, frame):
                nonlocal calls
                calls += 1
                return (420, 310)

        f1 = Frame(_jpeg((10, 20, 30)), 128, 128, 1.0, seq=1)
        f2 = Frame(_jpeg((10, 20, 30)), 128, 128, 2.0, seq=2)  # identical bytes
        f3 = Frame(_jpeg((90, 80, 70)), 128, 128, 3.0, seq=3)  # different screen
        resolver = Resolver(None, CountingGrounder(), lambda: f1)
        assert await resolver._ground("Cancel", f1) == (420, 310)
        assert await resolver._ground("  cancel  ", f2) == (420, 310)
        assert calls == 1  # cached hit on identical frame!
        assert await resolver._ground("Cancel", f3) == (420, 310)
        assert calls == 2  # different frame misses cache

    asyncio.run(run())


def test_dialog_shortcut_settle_ignores_premature_unchanged_settled_frame():
    import time
    from freefall.capture.ring import FrameRing
    from freefall.clock import SessionClock
    from freefall.live.agent import LiveAgent
    from freefall.live.fake import FakeLiveBackend

    async def run():
        ring = FrameRing()
        ring.push(Frame(_jpeg((1, 2, 3)), 128, 128, 1.0))  # seq 1 before ctrl+s
        session = SimpleNamespace(ring=ring, clock=SessionClock(), capabilities=("settled",))
        agent = LiveAgent(session, FakeLiveBackend(), None, None)

        async def push_frames():
            await asyncio.sleep(0.03)
            # Premature SETTLE_FIRST_S frame before Save As dialog actually opens (changed=False)
            ring.push(Frame(_jpeg((1, 2, 3)), 128, 128, 1.03, changed=False, meta={"settled": True}))
            await asyncio.sleep(0.08)
            # Real Save As dialog opens (changed=True, then settled)
            ring.push(Frame(_jpeg((40, 50, 60)), 128, 128, 1.11, changed=True, meta={"settled": True}))

        assert _needs_chunk_barrier("press enter", "press ctrl+shift+n")
        t0 = time.monotonic()
        pusher = asyncio.create_task(push_frames())
        await agent._settle_between_chunks("press ctrl+s", ["press alt+n"], 1)
        elapsed = time.monotonic() - t0
        await pusher
        assert ring.seq == 3, "must wait for the real changed dialog frame, not seq 2 unchanged settle"
        assert elapsed >= 0.09

    asyncio.run(run())


def test_file_dialog_settle_waits_for_save_dialog_title():
    import time
    from freefall.capture.ring import FrameRing
    from freefall.clock import SessionClock
    from freefall.live.agent import LiveAgent
    from freefall.live.fake import FakeLiveBackend

    async def run():
        ring = FrameRing()
        ring.push(Frame(_jpeg((1, 2, 3)), 128, 128, 1.0))  # seq 1
        session = SimpleNamespace(
            ring=ring,
            clock=SessionClock(),
            capabilities=("settled",),
            state={"front_program": "code", "front_title": "vscode_fib_run - Visual Studio Code", "ax_focus": {"role": "document"}},
        )
        agent = LiveAgent(session, FakeLiveBackend(), None, None)

        async def simulate_vscode_save():
            await asyncio.sleep(0.02)
            # Dialog starts animating (frame changed + settled), but title is still VS Code
            ring.push(Frame(_jpeg((50, 60, 70)), 128, 128, 1.02, changed=True, meta={"settled": True}))
            await asyncio.sleep(0.08)
            # Save As dialog takes foreground
            session.state["front_title"] = "Save As"

        t0 = time.monotonic()
        sim = asyncio.create_task(simulate_vscode_save())
        await agent._settle_between_chunks("press ctrl+s", ["press alt+n"], 1)
        elapsed = time.monotonic() - t0
        await sim
        assert session.state["front_title"] == "Save As"
        assert elapsed >= 0.09

    asyncio.run(run())
