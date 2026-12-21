"""Tests for BRIEF-20 #8 adaptive voice end-of-turn & focus-prefetch invalidation."""
from __future__ import annotations

import array
import asyncio
import math

from freefall.capture.ring import FrameRing
from freefall.early_start import DEFAULT_END_MS, FAST_END_MS, HOLD_END_MS, adaptive_end_ms
from freefall.live.local import LocalLiveBackend
from freefall.live.resolve import Resolver
from freefall.types import Frame

RATE = 16_000


def _pcm(ms: int, amp: int) -> bytes:
    n = RATE * ms // 1000
    return array.array("h", (int(amp * math.sin(i / 5)) for i in range(n))).tobytes()


def test_adaptive_end_ms_rules():
    # Complete punctuated commands & instant commands cut fast (360 ms vs 600 ms)
    assert adaptive_end_ms("Open the display settings.", voiced_ms=700) == FAST_END_MS
    assert adaptive_end_ms("What is the population of Madrid?", voiced_ms=800) == FAST_END_MS
    assert adaptive_end_ms("scroll down", voiced_ms=450, is_instant_or_workflow=True) == FAST_END_MS
    assert adaptive_end_ms("Open Notepad and type hello", voiced_ms=1100) == FAST_END_MS
    assert adaptive_end_ms("Click the search field and type Jev and press Enter", voiced_ms=1100) == FAST_END_MS
    assert adaptive_end_ms("Open File menu, actually no, open Calculator", voiced_ms=1100) == FAST_END_MS
    assert adaptive_end_ms("stop", voiced_ms=350) == FAST_END_MS

    # Short 2-word unpunctuated clause keeps safe 600 ms default so "and ..." isn't cut
    assert adaptive_end_ms("Open Notepad", voiced_ms=600, is_instant_or_workflow=False) == DEFAULT_END_MS

    # Dangling / mid-sentence pauses hold patiently (850 ms) — zero false early cuts!
    assert adaptive_end_ms("Create a new folder on my Desktop called", voiced_ms=1200) == HOLD_END_MS
    assert adaptive_end_ms("Open Notepad and", voiced_ms=800) == HOLD_END_MS
    assert adaptive_end_ms("Click the", voiced_ms=500) == HOLD_END_MS
    assert adaptive_end_ms("Open Notepad,", voiced_ms=700) == HOLD_END_MS


def test_local_vad_cuts_complete_fast_and_holds_mid_sentence_pause():
    async def run():
        # Case 1: complete utterance finishes after ~360 ms quiet (not 600 ms)
        heard_complete: list[str] = []

        async def stt_complete(pcm: bytes, rate: int) -> str:
            return "What is the population of Madrid?"

        b1 = LocalLiveBackend(stt=stt_complete, early_start=False)
        b1.understand = lambda text: _append_async(heard_complete, text)  # type: ignore[method-assign]
        await b1.send_audio(_pcm(600, 6000), RATE)
        for _ in range(10):  # 10 * 40 ms = 400 ms quiet (< 600 ms!)
            await b1.send_audio(_pcm(40, 20), RATE)
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.02)
        assert heard_complete == ["What is the population of Madrid?"]

        # Case 2: mid-sentence dangling pause of 680 ms (> 600 ms old END_MS!) must NOT cut early
        heard_hold: list[str] = []

        async def stt_hold(pcm: bytes, rate: int) -> str:
            dur_ms = len(pcm) / 2 / rate * 1000
            if dur_ms < 1600:
                return "Create a new folder called"
            return "Create a new folder called Echo Test."

        b2 = LocalLiveBackend(stt=stt_hold, early_start=False)
        b2.understand = lambda text: _append_async(heard_hold, text)  # type: ignore[method-assign]
        await b2.send_audio(_pcm(600, 6000), RATE)
        for _ in range(17):  # 680 ms mid-sentence thinking pause (would have false-cut at 600 ms!)
            await b2.send_audio(_pcm(40, 20), RATE)
            await asyncio.sleep(0.005)
        assert heard_hold == []  # held cleanly!
        # User finishes speaking
        await b2.send_audio(_pcm(600, 6000), RATE)
        for _ in range(12):  # 480 ms trailing silence
            await b2.send_audio(_pcm(40, 20), RATE)
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.02)
        assert heard_hold == ["Create a new folder called Echo Test."]

    async def _append_async(dst: list[str], val: str):
        dst.append(val)

    asyncio.run(run())


def test_focus_prefetch_clears_stale_prefetched_on_focus_change():
    async def run():
        ring = FrameRing()
        f = ring.push(Frame(b"x", 1280, 720, 0.0, meta={"window": "w1"}))
        started = asyncio.Event()
        gate = asyncio.Event()

        async def slow_ax():
            started.set()
            await gate.wait()
            return [{"role": "AXMenuItem", "title": "7-Zip", "x": 100, "y": 200, "w": 80, "h": 24}]

        res = Resolver(slow_ax, None, ring.newest, ring=ring)
        res.prefetch([{"role": "AXRow", "title": "Echo Zip Test", "x": 690, "y": 380, "w": 120, "h": 24}], source=f)
        assert res.prefetched is not None
        # Focus changes (e.g. context menu opened): stale Explorer tree MUST clear immediately
        assert res.schedule_focus_prefetch("explorer|Documents|2") is True
        assert res.prefetched is None
        await started.wait()
        gate.set()
        await asyncio.sleep(0.02)
        assert res.prefetched is not None and res.prefetched[2][0]["title"] == "7-Zip"

    asyncio.run(run())
