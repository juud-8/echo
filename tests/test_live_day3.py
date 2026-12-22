"""Unit tests for BRIEF-19 Day Round 3 speed optimizations."""

from __future__ import annotations

import asyncio
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from freefall import instant
from freefall.commands import parse_line
from freefall.live import owl_plan
from freefall.live.pending import PendingLine, foreground
from freefall.live.resolve import Resolver, match_ax
from freefall.providers.anthropic import build_payload, thinking_options
from freefall.types import Frame, Message


def _jpeg(color=(30, 60, 90)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (128, 128), color).save(buf, "JPEG")
    return buf.getvalue()


def test_match_ax_collapses_overlapping_win32_button_nodes():
    cands = [
        {"role": "AXButton", "win_role": "button", "title": "Cancel", "x": 850, "y": 530, "w": 60, "h": 28},
        {"role": "AXStaticText", "win_role": "text", "title": "Cancel", "x": 856, "y": 534, "w": 46, "h": 18},
    ]
    hit = match_ax("Cancel", cands)
    assert hit is not None
    el, score = hit
    assert el["role"] == "AXButton"
    assert score >= 0.8


def test_match_ax_still_rejects_distant_duplicate_win32_buttons():
    cands = [
        {"role": "AXButton", "win_role": "button", "title": "Save", "x": 100, "y": 100, "w": 60, "h": 28},
        {"role": "AXButton", "win_role": "button", "title": "Save", "x": 800, "y": 600, "w": 60, "h": 28},
    ]
    assert match_ax("Save", cands) is None


def test_resolver_awaits_inflight_early_grounder_and_reuses_same_patch():
    async def run():
        jpg = _jpeg()
        f1 = Frame(jpg, 128, 128, 1.0, seq=1, meta={"window": 100})
        f2 = Frame(jpg, 128, 128, 1.1, seq=2, meta={"window": 100})
        calls = {"n": 0}

        class FakeRing:
            def __init__(self):
                self.changes = 1
                self.seq = 1
                self._f = f1

            def newest(self):
                return self._f

            async def wait_for(self, pred, timeout=0.5):
                await asyncio.sleep(min(timeout, 0.01))
                return self._f if pred(self._f) else None

        class FakeGrounder:
            name = "fake"

            async def locate(self, target, frame):
                calls["n"] += 1
                await asyncio.sleep(0.05)
                return (64, 64)

        ring = FakeRing()

        ax_calls = {"n": 0}

        async def slow_ax():
            ax_calls["n"] += 1
            await asyncio.sleep(0.01)
            if ax_calls["n"] == 2:
                ring.changes = 2
                ring.seq = 2
                ring._f = f2
            return []

        resolver = Resolver(frame=ring.newest, grounder=FakeGrounder(), ax_query=slow_ax, ring=ring)
        found = await resolver.find("Download PNG")
        assert found is not None
        assert (found.x, found.y) == (64, 64)
        assert calls["n"] == 1

    asyncio.run(run())


def test_pending_allows_same_hwnd_editor_title_change():
    async def run():
        jpg = _jpeg()
        frame = Frame(jpg, 128, 128, 1.0, seq=1, meta={"window": 555})

        class FakeRing:
            def newest(self):
                return frame

        session = SimpleNamespace(
            ring=FakeRing(),
            capabilities=("capture.crop",),
            platform="windows",
            state={"front_program": "Code.exe", "front_title": "Untitled-1 - Visual Studio Code"},
        )
        agent = SimpleNamespace(s=session, job_id=1, closed=False, heard_stop=False, steer_notes=[])

        async def wait_voice():
            return None

        agent.wait_voice = wait_voice
        front0 = foreground(session)
        pending = PendingLine("press enter", agent, 1, front0, frame, ())

        session.state["front_title"] = "a, b = 0, 1 - Visual Studio Code"
        assert await pending.check() is None

        frame2 = Frame(jpg, 128, 128, 1.1, seq=2, meta={"window": 999})
        session.ring.newest = lambda: frame2
        assert await pending.check() == "Live foreground changed"

    asyncio.run(run())


def test_anthropic_thinking_override_and_adaptive_max_tokens():
    opts_off = thinking_options("claude-haiku-5-5", mode_override="off")
    assert opts_off == {"thinking": {"type": "disabled"}}
    opts_low = thinking_options("claude-haiku-5-5", mode_override="low")
    assert opts_low == {"thinking": {"type": "adaptive"}, "output_config": {"effort": "low"}}
    payload = build_payload("claude-haiku-5-5", [Message("user", "hi")], (), 400, thinking="off")
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["max_tokens"] == 400


def test_claude_has_room_to_think_before_a_short_answer():
    """2026-12-22: "Show me how" allowed 400 tokens. After a mistake Claude used all of them to think,
    three times, and the lesson ended with three empty answers."""
    from freefall.providers.anthropic import THINKING_HEADROOM

    for model, thinking in (("claude-haiku-5-5", "low"), ("claude-haiku-5-5", None), ("claude-opus-5-6", None)):
        payload = build_payload(model, [Message("user", "hi")], (), 20, thinking=thinking)
        assert payload["max_tokens"] == 20 + THINKING_HEADROOM, (model, thinking)


def test_next_cloud_streams_lines_and_keeps_3000_tokens_for_adaptive():
    async def run():
        seen: list[str] = []
        recorded_kw: dict = {}

        class FakeProvider:
            async def stream(self, messages, *, images=(), tools=(), max_tokens=800, thinking=None):
                recorded_kw["max_tokens"] = max_tokens
                recorded_kw["thinking"] = thinking
                yield 'click @"Set'
                yield 'tings"\n'
                assert seen == ['click @"Settings"']
                yield 'click @"Video"\n'
                assert seen == ['click @"Settings"', 'click @"Video"']
                yield 'done "ok"\n'

        planner = owl_plan.Planner("Open Settings")
        frame = Frame(_jpeg(), 128, 128, 1.0, seq=1)
        lines, end, said, _ = await owl_plan.next_cloud(planner, FakeProvider(), frame, [], on_line=seen.append)
        assert lines == ['click @"Settings"', 'click @"Video"']
        assert end == "done"
        assert said == "ok"
        assert recorded_kw["max_tokens"] == 3000
        assert recorded_kw["thinking"] is None

    asyncio.run(run())


def test_next_cloud_uses_1800_tokens_only_when_thinking_off():
    async def run():
        recorded_kw: dict = {}

        class FakeProvider:
            async def stream(self, messages, *, images=(), tools=(), max_tokens=800, thinking=None):
                recorded_kw["max_tokens"] = max_tokens
                recorded_kw["thinking"] = thinking
                yield 'done "93.69 euros"'

        planner = owl_plan.Planner("How much is 100 USD in euros?")
        frame = Frame(_jpeg(), 128, 128, 1.0, seq=1)
        lines, end, said, _ = await owl_plan.next_cloud(planner, FakeProvider(), frame, [], thinking="off")
        assert lines == []
        assert end == "done"
        assert recorded_kw["max_tokens"] == 1800
        assert recorded_kw["thinking"] == "off"

    asyncio.run(run())


def test_instant_plan_rename_and_rejects_undo_chain():
    lines = instant.instant_plan_lines(
        r"In Documents\Echo Skydive Tests\rename_test, rename the file Echo Rename Test.txt to Echo Renamed.txt"
    )
    assert lines is not None and len(lines) == 5
    cmd0 = parse_line(lines[0], width=1280, height=720)
    assert cmd0.verb == "open"
    assert r"Documents\Echo Skydive Tests\rename_test" in cmd0.args.values()
    assert lines[1:] == [
        'click @"Echo Rename Test.txt"',
        "press f2",
        'type "Echo Renamed.txt"',
        "press enter",
    ]
    assert instant.instant_plan_lines(
        r"In Documents\Echo Skydive Tests\explorer_undo_rename, rename draft_v1.txt to wrong_name.txt, then undo it"
    ) is None


def test_preopen_start_safe_targets():
    assert instant.preopen_start("What is the population of Madrid? Look it up on Wikipedia and tell me") == (
        "https://en.wikipedia.org/wiki/Madrid",
        True,
    )
    assert instant.preopen_start(
        r"Open the folder Documents\Echo Skydive Tests\vscode_fib_run in Visual Studio Code, create fib.py"
    ) == (r"Documents\Echo Skydive Tests\vscode_fib_run in Visual Studio Code", False)
    assert instant.preopen_start(
        r"Open https://excalidraw.com in Microsoft Edge, draw a flowchart"
    ) == ("https://excalidraw.com", False)
    assert instant.preopen_start("Open OBS Studio, open Settings and go to Video tab") == ("OBS Studio", False)
    assert instant.preopen_start("Open http://127.0.0.1:8888/ in Edge and log in as echo_test") is None
    assert instant.preopen_start("Open https://example.com and log in with password secret") is None
    assert instant.preopen_start("Show me where to change display scale in Settings") is None
