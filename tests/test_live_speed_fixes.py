"""Regression tests for BRIEF-16 item 4: avoidable delays in Local Live
(unused frame streaming/wait, lookahead settled alignment, inter-chunk
heartbeat wait, Resolver redundant AX poll, and done-check settled frame)."""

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
from freefall.live.agent import LiveAgent
from freefall.live.fake import FakeLiveBackend
from freefall.live.local import LocalLiveBackend
from freefall.live.lookahead import PlannerLookahead
from freefall.live.resolve import Resolver
from freefall.types import Frame


def _frame(color="white", rect=None, size=(640, 360), seq_t=0.0, *, settled: bool = False, changed: bool = True):
    im = Image.new("RGB", size, color)
    if rect:
        ImageDraw.Draw(im).rectangle(rect, fill="black")
    buf = BytesIO()
    im.save(buf, "JPEG")
    meta = {"settled": True} if settled else {}
    return Frame(buf.getvalue(), size[0], size[1], seq_t, changed=changed, meta=meta)


def test_local_backend_skips_unused_frame_streaming_and_wait():
    """LocalLiveBackend.send_frame is a no-op; LiveAgent must neither spawn
    the _frames JPEG-diff loop nor sleep FRESH_FRAME_WAIT_S (0.6 s) per click."""
    assert LocalLiveBackend.streams_frames is False

    async def run():
        ring = FrameRing()
        ring.push(_frame("white", seq_t=1.0, settled=True))

        async def ax_query():
            return [{"role": "button", "title": "Settings", "x": 100, "y": 100, "w": 60, "h": 30}]

        async def live_act(lines):
            ring.push(_frame("gray", rect=(100, 100, 160, 130), seq_t=2.0, settled=True))
            return [f"{lines[0]} (ok)"]

        session = SimpleNamespace(
            ring=ring,
            clock=SessionClock(),
            state={"front_program": "obs64.exe", "front_title": "OBS"},
            capabilities={"settled"},
            cfg=SimpleNamespace(operator="owl:http://127.0.0.1:9", provider="fake:plan"),
            emit=AsyncMock(),
            live_turn=lambda: nullcontext(True),
            live_act=AsyncMock(side_effect=live_act),
        )
        resolver = Resolver(ax_query, None, ring.newest, ring=ring)
        backend = LocalLiveBackend("owl")
        agent = LiveAgent(session, backend, resolver, None)
        agent.operator = "owl:http://127.0.0.1:9"
        # Leave _frame_sent_mono at 0.0 (never updated because _frames is not running).
        assert agent._frame_sent_mono == 0.0

        await agent.start()
        try:
            assert len(agent.loops) == 2  # _events + _audio only; no _frames pump
            t0 = time.monotonic()
            out = await agent._run_lines(('click @"Settings"',))
            elapsed = time.monotonic() - t0
            assert out["ok"] is True and out["fresh_frame"] is True
            # Previously burned FRESH_FRAME_WAIT_S (0.6 s) waiting for _frame_sent_mono.
            assert elapsed < 0.25, f"unexpected wait: {elapsed:.3f}s"
        finally:
            await agent.close()

        # Streaming backends (FakeLiveBackend, Gemini, OpenAI) still start _frames.
        fake_agent = LiveAgent(session, FakeLiveBackend(), resolver, None)
        await fake_agent.start()
        try:
            assert len(fake_agent.loops) == 3
        finally:
            await fake_agent.close()

    asyncio.run(run())


def test_lookahead_settled_mode_waits_for_settled_frame_and_hits_across_heartbeat():
    """On settled-capable clients, lookahead waits for the settled frame before
    calling ax_query (avoiding premature mid-animation AX misses) and hits take()
    even when a later identical heartbeat bumps ring.seq."""

    async def run():
        ring = FrameRing()
        f1 = ring.push(_frame("white", seq_t=1.0, settled=True))
        ax_at_seq: list[int] = []

        async def ax_query():
            ax_at_seq.append(ring.seq)
            return [{"role": "button", "title": "Video", "x": 100, "y": 100, "w": 60, "h": 30}]

        resolver = Resolver(ax_query, None, ring.newest, ring=ring)
        la = PlannerLookahead(ring, resolver)
        la.prepare_next(after_seq=f1.seq, wait_s=1.0, settled=True)

        await asyncio.sleep(0.02)
        # Intermediate unsettled frame during animation: must NOT trigger ax_query yet.
        ring.push(_frame("gray", rect=(0, 0, 50, 50), seq_t=1.1, settled=False, changed=True))
        await asyncio.sleep(0.03)
        assert ax_at_seq == [], f"ax_query fired mid-animation: {ax_at_seq}"

        # Settled frame arrives -> lookahead runs ax_query once.
        f_settled = ring.push(_frame("gray", rect=(0, 0, 100, 100), seq_t=1.2, settled=True, changed=True))
        await asyncio.sleep(0.03)
        assert ax_at_seq == [f_settled.seq]

        # Identical heartbeat arrives (changed=False): ring.seq advances, ring.changes does not.
        ring.push(_frame("gray", rect=(0, 0, 100, 100), seq_t=2.2, settled=False, changed=False))
        ready = await la.take(min_seq=f1.seq + 1)
        assert ready is not None
        assert ready.names == ["button 'Video'"]
        assert la.stats["hits"] == 1 and la.stats["stale"] == 0

    asyncio.run(run())


def test_inter_chunk_settled_wait_does_not_burn_500ms_after_heartbeat():
    """In _run_plan_lines, if chunk 1 already got a settled frame and a heartbeat
    later bumped ring.seq, chunk 2 must start immediately without a 0.5 s timeout."""

    async def run():
        ring = FrameRing()
        ring.push(_frame("white", seq_t=1.0, settled=True))
        cands = [
            {"role": "button", "title": "First Button", "x": 100, "y": 100, "w": 80, "h": 30},
            {"role": "button", "title": "Second Button", "x": 300, "y": 100, "w": 80, "h": 30},
        ]
        clicks = 0

        async def live_act(lines):
            nonlocal clicks
            clicks += 1
            ring.push(_frame("gray", rect=(100 * clicks, 100, 100 * clicks + 80, 130), seq_t=clicks + 1.0, settled=True))
            # Simulate an identical heartbeat arriving immediately after settled.
            ring.push(
                _frame(
                    "gray",
                    rect=(100 * clicks, 100, 100 * clicks + 80, 130),
                    seq_t=clicks + 1.05,
                    settled=False,
                    changed=False,
                )
            )
            return [f"{lines[0]} (ok)"]

        session = SimpleNamespace(
            ring=ring,
            clock=SessionClock(),
            state={"front_program": "obs64.exe", "front_title": "OBS"},
            capabilities={"settled"},
            cfg=SimpleNamespace(operator="owl:http://127.0.0.1:9", provider="fake:plan"),
            emit=AsyncMock(),
            live_turn=lambda: nullcontext(True),
            live_act=AsyncMock(side_effect=live_act),
        )
        resolver = Resolver(AsyncMock(return_value=cands), None, ring.newest, ring=ring)
        agent = LiveAgent(session, LocalLiveBackend("owl"), resolver, None)

        t0 = time.monotonic()
        out = await agent._run_plan_lines(['click @"First Button"', 'click @"Second Button"'])
        elapsed = time.monotonic() - t0
        assert out["ok"] is True and clicks == 2
        # Old code set `now = ring.seq` (heartbeat) and timed out for 0.5 s waiting for settled.
        assert elapsed < 0.3, f"inter-chunk burned settle timeout: {elapsed:.3f}s"

    asyncio.run(run())


def test_resolver_find_returns_early_grounder_immediately_on_unchanged_screen():
    """With ring + grounder on an unchanged screen, Resolver.find must return the
    parallel grounder hit as soon as it finishes without sleeping AX_POLL_S or
    running a redundant second ax_query (both with chooser=None and chooser miss).
    If a changed frame arrives while grounding, it still re-queries AX."""

    async def run():
        # Case A: chooser=None, grounder finishes in 0.08 s -> must NOT burn wait_s=1.0 s.
        ring = FrameRing()
        ring.push(_frame("white", seq_t=1.0))
        ax_calls = 0
        ground_calls = 0

        async def ax_query():
            nonlocal ax_calls
            ax_calls += 1
            return [{"role": "button", "title": "Unrelated", "x": 10, "y": 10, "w": 40, "h": 20}]

        class FastGrounder:
            name = "owl"

            async def locate(self, target, frame):
                nonlocal ground_calls
                ground_calls += 1
                await asyncio.sleep(0.08)
                return (250, 180)

        r = Resolver(ax_query, FastGrounder(), ring.newest, ring=ring)
        t0 = time.perf_counter()
        hit = await r.find("Canvas rectangle", wait_s=1.0)
        elapsed = time.perf_counter() - t0
        assert hit is not None and (hit.x, hit.y) == (250, 180)
        assert ax_calls == 1 and ground_calls == 1
        assert elapsed < 0.25, f"burned AX poll loop: {elapsed:.3f}s"

        # Case B: chooser returns None in 0.05 s, grounder finishes in 0.08 s -> 1 AX query total.
        ax_calls_b = 0

        async def ax_query_b():
            nonlocal ax_calls_b
            ax_calls_b += 1
            return [{"role": "button", "title": "Unrelated", "x": 10, "y": 10, "w": 40, "h": 20}]

        r2 = Resolver(ax_query_b, FastGrounder(), ring.newest, chooser=object(), ring=ring)
        r2._choose = AsyncMock(return_value=None)
        t0 = time.perf_counter()
        hit2 = await r2.find("Canvas arrow", wait_s=1.0)
        elapsed2 = time.perf_counter() - t0
        assert hit2 is not None and (hit2.x, hit2.y) == (250, 180)
        assert ax_calls_b == 1
        assert elapsed2 < 0.25, f"burned AX_POLL_S after chooser miss: {elapsed2:.3f}s"

        # Case C: screen changes while grounder is running -> wakes immediately, finds new AX item!
        ring3 = FrameRing()
        ring3.push(_frame("white", seq_t=1.0))
        tables = [
            [{"role": "button", "title": "File", "x": 10, "y": 10, "w": 40, "h": 20}],
            [{"role": "menuitem", "title": "Save As", "x": 10, "y": 40, "w": 80, "h": 24}],
        ]
        idx = 0
        cancelled = False

        async def ax_query_c():
            nonlocal idx
            out = tables[min(idx, len(tables) - 1)]
            idx += 1
            return out

        class SlowGrounder:
            name = "owl"

            async def locate(self, target, frame):
                nonlocal cancelled
                try:
                    await asyncio.sleep(1.0)
                except asyncio.CancelledError:
                    cancelled = True
                    raise
                return (99, 99)

        r3 = Resolver(ax_query_c, SlowGrounder(), ring3.newest, ring=ring3)

        async def menu_opens():
            await asyncio.sleep(0.05)
            ring3.push(_frame("gray", seq_t=2.0, changed=True))

        opener = asyncio.create_task(menu_opens())
        try:
            hit3 = await r3.find("Save As", wait_s=1.0)
            await asyncio.sleep(0)  # let cancelled early grounder run its except block
        finally:
            await opener
        assert hit3 is not None and hit3.via == "ax" and (hit3.x, hit3.y) == (50, 52)
        assert cancelled is True

    asyncio.run(run())


def test_screen_shows_done_uses_fast_settled_frame_without_heartbeat_wait():
    """On settled-capable clients, a settled frame at last_act_t + 0.10 s is
    already at rest; _screen_shows_done must not wait 1.0 s for +0.15 s."""

    async def run():
        ring = FrameRing()
        # Settled frame arrived 0.10 s after last_act_t (Windows SETTLE_QUIET_S).
        ring.push(_frame("white", seq_t=10.10, settled=True))

        class FakeDecider:
            async def decide(self, questions, *, images=()):
                return [Answer("done", "predicate", probability=0.92)]

        session = SimpleNamespace(
            ring=ring,
            clock=SessionClock(),
            state={},
            capabilities={"settled"},
            cfg=SimpleNamespace(operator="owl:http://127.0.0.1:9", provider="fake:plan"),
            emit=AsyncMock(),
            live_turn=lambda: nullcontext(True),
            live_act=AsyncMock(),
        )
        agent = LiveAgent(session, LocalLiveBackend("owl"), Resolver(None, None, ring.newest, ring=ring), FakeDecider())
        agent.last_act_t = 10.0
        agent.request_text = "Create folder Echo Trip"

        t0 = time.monotonic()
        p = await agent._screen_shows_done("Created Echo Trip")
        elapsed = time.monotonic() - t0
        assert p == 0.92
        assert elapsed < 0.2, f"waited for heartbeat instead of using settled frame: {elapsed:.3f}s"

    asyncio.run(run())
