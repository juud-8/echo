"""Regression tests for Round 5 reliability and latency improvements."""

import asyncio
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from freefall.capture.ring import FrameRing
from freefall.live.agent import LiveAgent
from freefall.live.pending import PendingLine
from freefall.types import Frame


def _jpeg(w=128, h=80, color=(20, 40, 60)):
    im = Image.new("RGB", (w, h), color)
    buf = BytesIO()
    im.save(buf, "JPEG")
    return buf.getvalue()


def _frame(seq, *, window=None, settled=None, color=(20, 40, 60)):
    meta = {}
    if window is not None:
        meta["window"] = window
    if settled is not None:
        meta["settled"] = settled
    return Frame(jpeg=_jpeg(color=color), width=128, height=80, t=float(seq), seq=seq, meta=meta)


def _dummy_agent(*, window=None, held=None):
    ring = FrameRing()
    f = _frame(1, window=window)
    ring.push(f)

    class _Session:
        capabilities = ("capture.crop", "settled")
        platform = "windows"
        state = {"front_program": None, "front_title": None}

        def __init__(self):
            self.ring = ring

        def frame_hold(self, _frame):
            return held

    s = _Session()

    class _Agent:
        job_id = 1
        closed = False
        heard_stop = False
        steer_notes = []

        def __init__(self):
            self.s = s

        async def wait_voice(self):
            return None

    return _Agent(), f


def test_pending_allows_open_without_foreground_window():
    """Closing the last app leaves desktop with no active window; open must still run."""
    async def run():
        agent, frame = _dummy_agent(window=None)
        open_line = PendingLine('open "ms-settings:display"', agent, 1, (None, None, None, None), frame, ())
        assert await open_line.check() is None

        # Foreground changing before open still allows open
        agent.s.state["front_program"] = "explorer.exe"
        assert await open_line.check() is None

        # Non-open lines MUST still fail closed with Live window unavailable
        click_line = PendingLine("click 10 20", agent, 1, (None, None, None, None), frame, ())
        assert await click_line.check() == "Live foreground changed"
        agent.s.state["front_program"] = None
        assert await click_line.check() == "Live window unavailable"

    asyncio.run(run())


def test_pending_still_blocks_open_on_privacy_hold_or_stop():
    async def run():
        agent, frame = _dummy_agent(window=None, held="privacy hold")
        open_line = PendingLine('open "https://excalidraw.com"', agent, 1, (None, None, None, None), frame, ())
        assert await open_line.check() == "Live capture held"

        agent2, frame2 = _dummy_agent(window=None)
        agent2.heard_stop = True
        open_line2 = PendingLine('open "Calculator"', agent2, 1, (None, None, None, None), frame2, ())
        assert await open_line2.check() == "Live request changed"

    asyncio.run(run())


def test_run_plan_lines_splits_dialog_and_context_menu_chunks():
    """press ctrl+s and click->shift+f10 must split chunks so dialogs/selections land first."""
    async def run():
        ring = FrameRing()
        ring.push(_frame(1, window="notepad", settled=True))

        class _Clock:
            def now(self):
                return 10.0

        class _Session:
            capabilities = ("settled",)
            platform = "windows"
            state = {"front_program": "notepad.exe", "front_title": "Untitled - Notepad"}
            clock = _Clock()

            def __init__(self):
                self.ring = ring

        agent = LiveAgent.__new__(LiveAgent)
        agent.s = _Session()
        agent.steer_notes = []

        async def _wait_voice():
            return None

        agent.wait_voice = _wait_voice

        async def _clean(*_a, **_k):
            return True  # the local after-open check sees the app's window

        agent._opened_cleanly = _clean
        recorded_chunks = []

        async def _fake_run_lines(chunk, *args, **kwargs):
            recorded_chunks.append(list(chunk))
            # Push a fresh settled frame after each chunk so wait_for returns immediately
            seq = ring.seq + 1
            # each shortcut opens its own window: with none, the path is not typed (NO_DIALOG)
            ring.push(_frame(seq, window=f"dialog{seq}", settled=True))
            return {"ok": True, "done": [f"{c} (ok)" for c in chunk]}

        agent._run_lines = _fake_run_lines

        # 1. Save-As sequence splits after open, press ctrl+n, and press ctrl+s
        out = await agent._run_plan_lines([
            'open "Notepad"',
            "press ctrl+n",
            "press ctrl+s",
            "press alt+n",
            'type "%USERPROFILE%\\Documents\\Echo Trip\\list.txt"',
            'click @"Save"',
        ])
        assert out["ok"] is True
        assert recorded_chunks == [
            ['open "Notepad"'],
            ["press ctrl+n"],
            ["press ctrl+s"],
            ["press alt+n", 'type "%USERPROFILE%\\Documents\\Echo Trip\\list.txt"', 'click @"Save"'],
        ]

        # 2. Explorer zip sequence splits between click and press shift+f10
        recorded_chunks.clear()
        out2 = await agent._run_plan_lines(['click @"Echo Zip Test"', "press shift+f10"])
        assert out2["ok"] is True
        assert recorded_chunks == [['click @"Echo Zip Test"'], ["press shift+f10"]]

    asyncio.run(run())


def test_warm_decider_runs_in_background_on_start():
    async def run():
        warmed = asyncio.Event()

        class _Backend:
            streams_frames = False

            async def connect(self, *_args, **_kwargs):
                return None

            async def events(self):
                await asyncio.sleep(10)
                if False:
                    yield None

            async def close(self):
                return None

        class _Decider:
            api_key = "test-key"

            async def warm(self):
                warmed.set()

        class _Clock:
            def now(self):
                return 1.0

        agent = LiveAgent.__new__(LiveAgent)
        agent.operator = ""
        agent.backend = _Backend()
        agent.decider = _Decider()
        agent.s = SimpleNamespace(clock=_Clock())
        agent.metrics = SimpleNamespace(started_t=0.0)
        agent.loops = []
        agent.tasks = set()
        agent.closed = False
        agent.job_open = False
        agent.recipe = None
        agent._nudge_task = None
        agent.refs = {}
        agent.ref_targets = {}
        agent._audio_q = asyncio.Queue()

        async def _noop():
            await asyncio.sleep(10)

        agent._events = _noop
        agent._audio = _noop

        await agent.start()
        try:
            await asyncio.wait_for(warmed.wait(), timeout=1.0)
        finally:
            await agent.close()

    asyncio.run(run())
