"""Regression tests for Round 6 fixes: VS Code untitled title normalization,
UWP ApplicationFrameHost key_guard handoff, and last-line chunk settle tracking."""

import asyncio
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from freefall.capture.ring import FrameRing
from freefall.live.agent import LiveAgent
from freefall.live.pending import _clean_title
from freefall.types import Frame


def _frame(seq, *, settled=None):
    im = Image.new("RGB", (64, 64), (10, 20, 30))
    buf = BytesIO()
    im.save(buf, "JPEG")
    meta = {"window": "w1"}
    if settled is not None:
        meta["settled"] = settled
    return Frame(jpeg=buf.getvalue(), width=64, height=64, t=float(seq), seq=seq, meta=meta)


def test_clean_title_normalizes_vscode_untitled_auto_rename():
    assert _clean_title("Untitled-1 - Visual Studio Code") == "Untitled-1 - Visual Studio Code"
    assert _clean_title("● a, b = 0, 1 • Untitled-1 - Visual Studio Code") == "Untitled-1 - Visual Studio Code"
    assert _clean_title("● a, b = 0, 1 - Untitled-4 - Visual Studio Code") == "Untitled-4 - Visual Studio Code"
    # Saved files still keep their filename (only leading dirty markers stripped)
    assert _clean_title("● fib.py - Visual Studio Code") == "fib.py - Visual Studio Code"
    assert _clean_title("*list.txt - Notepad") == "list.txt - Notepad"


def test_key_guard_allows_uwp_applicationframehost_handoff():
    async def run():
        agent = LiveAgent.__new__(LiveAgent)
        agent.s = SimpleNamespace(state={"front_program": "calculatorapp"})
        agent.armed_t = None
        agent.work_program = "applicationframehost"
        agent.user_t = None
        agent.keys_t = None

        err = await agent.key_guard(wait=False)
        assert err is None
        assert agent.work_program == "calculatorapp"

        # Still blocks NO_KEYS_PROGRAMS even when coming from applicationframehost
        agent.work_program = "applicationframehost"
        agent.s.state["front_program"] = "claude"
        err2 = await agent.key_guard(wait=False)
        assert err2 is not None and "claude" in err2

    asyncio.run(run())


def test_run_plan_lines_waits_for_last_line_seq_in_chunk():
    """An earlier line's settled frame inside a multi-line chunk must not
    short-circuit the settle wait for the chunk's final line (e.g. ctrl+s)."""
    async def run():
        ring = FrameRing()
        ring.push(_frame(1, settled=True))

        agent = LiveAgent.__new__(LiveAgent)
        agent.s = SimpleNamespace(capabilities=("settled",), platform="windows", state={}, ring=ring)
        agent.steer_notes = []

        async def _wait_voice():
            return None

        agent.wait_voice = _wait_voice
        seen_seq_at_chunk2 = []

        async def _fake_run_lines(chunk, *args, on_last_dispatched=None, **kwargs):
            if chunk == ('type "hello"', "press ctrl+s"):
                # Earlier line produced settled seq=2 BEFORE last line dispatched
                ring.push(_frame(2, settled=True))
                dispatch_seq = ring.seq  # 2
                if on_last_dispatched:
                    on_last_dispatched(dispatch_seq)
                # Last line's dialog arrives asynchronously as seq=3 shortly after
                async def _later():
                    await asyncio.sleep(0.05)
                    ring.push(_frame(3, settled=True))
                asyncio.create_task(_later())
            else:
                seen_seq_at_chunk2.append(ring.seq)
            return {"ok": True, "done": [f"{c} (ok)" for c in chunk]}

        agent._run_lines = _fake_run_lines

        out = await agent._run_plan_lines(['type "hello"', "press ctrl+s", "press alt+n"])
        assert out["ok"] is True
        # Chunk 2 must NOT have started while ring.seq was still 2!
        assert seen_seq_at_chunk2 == [3]

    asyncio.run(run())
