"""Round 3 regression tests: raw() non-pointer speed, prefetched AX reuse,
patch-level grounder freshness on animated screens, parallel drag resolution,
lookahead timeout-without-double-AX, and tip safety/length."""

import asyncio
import time
from io import BytesIO
from types import SimpleNamespace

from PIL import Image, ImageDraw

from freefall.capture.ring import FrameRing
from freefall.elements import ElementStore
from freefall.live import skills
from freefall.live.agent import LiveAgent
from freefall.live.app_tips import APP_TIPS
from freefall.live.lookahead import PlannerLookahead
from freefall.live.resolve import Found, Resolver
from freefall.server.dispatch import SessionBrain
from freefall.types import Frame


def _frame_with(color="white", rect=None, t=1.0, window="win-1"):
    im = Image.new("RGB", (200, 200), color)
    if rect is not None:
        ImageDraw.Draw(im).rectangle(rect, fill="red")
    buf = BytesIO()
    im.save(buf, "JPEG", quality=95)
    return Frame(buf.getvalue(), 200, 200, t, changed=True, meta={"window": window})


def test_raw_skips_element_table_wait_for_keyboard_and_open_lines():
    class SpyElements(ElementStore):
        def __init__(self):
            super().__init__()
            self.waits: list[int] = []

        async def wait_for(self, seq: int, width: int, height: int, timeout: float = 0.3):
            self.waits.append(seq)
            return None

    async def run():
        ring = FrameRing()
        ring.push(Frame(b"jpg", 1280, 720, 1.0), seq=10)
        elements = SpyElements()
        brain = object.__new__(SessionBrain)
        brain.ring = ring
        brain.elements = elements
        brain.table = None
        brain.gate = SimpleNamespace(held=set())
        brain.executor = SimpleNamespace(pending_line=None, s=SimpleNamespace(serial=0))
        brain.clock = SimpleNamespace(now=lambda: 1.0)
        brain.interrupted = asyncio.Event()
        brain.timings = []
        brain.confirmed = []
        brain._plan_app = None
        brain._planned_held = set()

        from contextlib import contextmanager

        @contextmanager
        def _acting():
            yield

        async def _front():
            return "explorer.exe"

        async def _dispatch(cmd, timing, frame):
            timing.extra["verdict"] = "allow"
            brain.timings.append(timing)
            brain.confirmed.append(f"{cmd.raw} (ok)")

        async def _let_go(_reason):
            return None

        brain.acting = _acting
        brain.front_bundle = _front
        brain._dispatch = _dispatch
        brain._let_go_bounded = _let_go

        await brain.raw(['open "Desktop"'])
        await brain.raw(["press ctrl+shift+n"])
        await brain.raw(['type "Echo Test"'])
        await brain.raw(["press enter"])
        assert elements.waits == []

        await brain.raw(["click 500 300"])
        assert elements.waits == [10]

    asyncio.run(run())


def test_prefetched_ax_reused_across_two_finds_on_same_screen():
    async def run():
        ring = FrameRing()
        f1 = ring.push(_frame_with("white", t=1.0))
        ax_calls = 0

        async def ax_query():
            nonlocal ax_calls
            ax_calls += 1
            return [
                {"role": "text", "title": "notes.txt", "x": 20, "y": 20, "w": 60, "h": 20},
                {"role": "text", "title": "Text", "x": 120, "y": 20, "w": 60, "h": 20},
            ]

        resolver = Resolver(ax_query, None, ring.newest, ring=ring)
        resolver.prefetch(await ax_query(), source=f1)
        assert ax_calls == 1

        a = await resolver.find("notes.txt")
        b = await resolver.find("Text")
        assert a is not None and b is not None
        assert ax_calls == 1, "both finds on same unchanged screen should reuse prefetched AX"

        ring.push(_frame_with("white", rect=(0, 0, 20, 20), t=2.0))
        c = await resolver.find("Text")
        assert c is not None
        assert ax_calls == 2, "changed screen must invalidate prefetched AX"

    asyncio.run(run())


def test_grounder_reuses_finished_hit_when_unrelated_region_animates():
    """On OBS/Excalidraw/YouTube, animation elsewhere increments ring.changes while
    the target button pixels stay identical: reuse finished early grounder via same_patch."""

    class CountingGrounder:
        name = "fake"

        def __init__(self):
            self.calls = 0

        async def locate(self, target, frame):
            self.calls += 1
            return (150, 150)

    class SlowMissChooser:
        def __init__(self, ring, change_rect):
            self.ring = ring
            self.change_rect = change_rect

        async def decide(self, questions):
            await asyncio.sleep(0.08)
            # Simulate animation while chooser runs
            self.ring.push(_frame_with("white", rect=self.change_rect, t=2.0))
            return [SimpleNamespace(choice="none of these", confidence=1.0, probabilities={})]

    async def run():
        # Case 1: animation at top-left (0,0)-(40,40), button at (150,150) unchanged -> 1 grounder call
        ring1 = FrameRing()
        ring1.push(_frame_with("white", t=1.0))
        g1 = CountingGrounder()
        r1 = Resolver(
            ax_query=lambda: asyncio.sleep(0, result=[{"role": "button", "title": "Other", "x": 10, "y": 10, "w": 20, "h": 20}]),
            grounder=g1,
            frame=ring1.newest,
            chooser=SlowMissChooser(ring1, (0, 0, 40, 40)),
            ring=ring1,
        )
        hit1 = await r1.find("Cancel", wait_s=0.3)
        assert hit1 is not None and (hit1.x, hit1.y) == (150, 150)
        assert g1.calls == 1, f"expected 1 grounder call via same_patch reuse, got {g1.calls}"

        # Case 2: pixels RIGHT AT (150,150) changed -> must re-run grounder (2 calls)
        ring2 = FrameRing()
        ring2.push(_frame_with("white", t=1.0))
        g2 = CountingGrounder()
        r2 = Resolver(
            ax_query=lambda: asyncio.sleep(0, result=[{"role": "button", "title": "Other", "x": 10, "y": 10, "w": 20, "h": 20}]),
            grounder=g2,
            frame=ring2.newest,
            chooser=SlowMissChooser(ring2, (130, 130, 170, 170)),
            ring=ring2,
        )
        hit2 = await r2.find("Cancel", wait_s=0.3)
        assert hit2 is not None and (hit2.x, hit2.y) == (150, 150)
        assert g2.calls == 2, f"changed target patch must re-ground, got {g2.calls}"

    asyncio.run(run())


def test_resolve_line_resolves_drag_targets_in_parallel():
    async def run():
        ring = FrameRing()
        frame = ring.push(_frame_with("white", t=1.0))
        agent = object.__new__(LiveAgent)
        agent.s = SimpleNamespace(ring=ring, state={})
        agent.refs = {}
        agent.ref_targets = {}
        agent._ref_serial = 0
        agent._line_targets = []
        agent.resolver = SimpleNamespace(visible_labels=lambda: [])

        async def slow_find(desc, **kw):
            await asyncio.sleep(0.15)
            pt = (40, 50) if desc == "Voice" else (140, 150)
            return Found(pt[0], pt[1], desc, "grounder:fake", 150.0, source=frame)

        agent._find = slow_find
        t0 = time.perf_counter()
        resolved, err = await agent._resolve_line('drag @"Voice" @"Echo"')
        dt = time.perf_counter() - t0
        assert err is None
        assert resolved == "drag 40 50 140 150"
        assert dt < 0.27, f"drag targets should resolve concurrently, took {dt:.3f}s"

    asyncio.run(run())


def test_lookahead_timeout_marks_timed_out_changes():
    async def slow_ax():
        await asyncio.sleep(2.0)
        return []

    async def run():
        ring = FrameRing()
        ring.push(_frame_with("white", t=1.0))
        la = PlannerLookahead(ring, SimpleNamespace(ax_query=slow_ax, grounder=None), enabled=True)
        la.warm_for_speech()
        assert await la.take(min_seq=1, wait_s=0.1) is None
        assert la.timed_out_changes == ring.changes

    asyncio.run(run())


def test_edited_app_tips_pass_clean_and_length():
    for app in ("obs64", "code"):
        for tip in APP_TIPS[app]:
            assert len(tip) < 160, f"{app}: too long ({len(tip)}): {tip}"
            assert skills.clean(tip) == tip, f"{app}: failed clean(): {tip}"
