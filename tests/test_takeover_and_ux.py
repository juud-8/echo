"""Unit tests for Day Round 22 / BRIEF-21 UX & Takeover=Pause fixes."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from freefall.live.agent import (
    PAUSED_TASK_TTL_S,
    PausedTask,
    _human_step_label,
    is_cancel_phrase,
    is_resume_phrase,
)
from freefall.live.resolve import Resolver


def test_resume_and_cancel_phrases():
    for phrase in ("continue", "Continue.", "resume", "keep going", "go on", "continua", "continúa", "sigue", "please resume"):
        assert is_resume_phrase(phrase), phrase
        assert not is_cancel_phrase(phrase), phrase
    for phrase in ("stop", "cancel", "never mind", "abort", "para", "cancela"):
        assert is_cancel_phrase(phrase), phrase
        assert not is_resume_phrase(phrase), phrase
    assert not is_resume_phrase("open notepad and write hello")
    assert not is_cancel_phrase("open notepad and write hello")


def test_human_step_label_never_returns_bare_working():
    assert _human_step_label('click @"Enviar"') == "Clicking Enviar"
    assert _human_step_label('open "https://mail.google.com"') == "Opening Gmail"
    assert _human_step_label('open "Notepad"') == "Opening Notepad"
    assert _human_step_label('type "hello world"') == "Typing…"
    assert _human_step_label("press ctrl+s") == "Pressing Ctrl+S"
    assert _human_step_label("scroll 500 500 0 300") == "Scrolling…"
    assert _human_step_label("").lower() != "working"


def test_pause_resume_cancel_and_ttl_expiry():
    from freefall.live.agent import LiveAgent

    class FakeSession:
        def __init__(self):
            self.cfg = SimpleNamespace(resume_after_idle_s=0.0, early_start="off", stt_early="off")
            self.clock = SimpleNamespace(now=lambda: 10.0)
            self.ring = SimpleNamespace(newest=lambda: None, seq=0, changes=0)
            self.state = {"front_program": "notepad.exe"}
            self.emitted = []
            self.labels = []

        async def emit(self, kind, **data):
            self.emitted.append((kind, data))

        async def label(self, lbl, detail=None):
            self.labels.append((lbl, detail))

    class FakeBackend:
        def __init__(self):
            self.sent = []
            self.max_fps = 1.0

        async def send_text(self, text):
            self.sent.append(text)

    async def run():
        s = FakeSession()
        b = FakeBackend()
        agent = LiveAgent(s, b, resolver=None, decider=None)
        agent._active_goal = "Write hello in Notepad"
        agent._active_planner_history = ['open "Notepad" -> ok']
        agent.job_open = True
        assert agent.can_pause()

        pt = agent.pause_task("user_input")
        assert isinstance(pt, PausedTask)
        assert pt.goal == "Write hello in Notepad"
        assert pt.steps_done == 1
        assert agent.active_paused_task() is pt

        # Expired after > 10 minutes
        assert agent.active_paused_task(now=pt.paused_at + PAUSED_TASK_TTL_S + 1.0) is None
        assert agent.paused_task is None

        # Pause again and resume via "continue"
        agent._active_goal = "Write hello in Notepad"
        agent.job_open = True
        agent.pause_task("user_input")
        await agent.user_text_in("continue")
        assert agent.paused_task is None
        assert agent._resume_context is not None
        assert b.sent == ["Write hello in Notepad"]

        # Pause again and cancel via "stop"
        agent._active_goal = "Another task"
        agent.job_open = True
        agent.pause_task("user_input")
        await agent.user_text_in("stop")
        assert agent.paused_task is None
        assert ("Listening", None) in s.labels

    asyncio.run(run())


def test_chooser_rejects_unrelated_top_menubar_item_for_submenu_target():
    class FakeChooser:
        def __init__(self, idx):
            self.idx = idx

        async def decide(self, questions):
            choice = questions[0].options[self.idx]
            return [SimpleNamespace(choice=choice, confidence=0.9, probabilities={choice: 0.9})]

    async def run():
        cands = [
            {"role": "AXMenuBarItem", "win_role": "menu bar item", "title": "File", "x": 10, "y": 4, "w": 24, "h": 14},
            {"role": "AXMenuBarItem", "win_role": "menu bar item", "title": "Layer", "x": 70, "y": 4, "w": 30, "h": 14},
        ]
        # Photoshop bug: chooser picks "File" when asked for "Place Embedded..."
        r1 = Resolver(None, None, lambda: None, chooser=FakeChooser(0))
        assert await r1._choose("Place Embedded...", cands) is None
        assert await r1._choose("Open", cands) is None
        # Direct synonym ("Archivo" -> "File") IS still allowed
        chosen = await r1._choose("Archivo", cands)
        assert chosen is not None and chosen["title"] == "File"
        # Same for "Layer Style" -> must NOT pick top-level "Layer"
        r2 = Resolver(None, None, lambda: None, chooser=FakeChooser(1))
        assert await r2._choose("Layer Style", cands) is None

    asyncio.run(run())


def test_classify_question_screen_general_and_action_exclusion():
    from freefall.live.agent import classify_question

    # Screen questions
    assert classify_question("What do you see on my screen?") == "screen"
    assert classify_question("What's this error?") == "screen"
    assert classify_question("Explain what is on my screen") == "screen"
    assert classify_question("¿Qué hay en mi pantalla?") == "screen"

    # General knowledge questions
    assert classify_question("What is the capital of Japan?") == "general"
    assert classify_question("Who wrote Dune?") == "general"
    assert classify_question("Why is the sky blue?") == "general"

    # Tasks & live web lookups MUST NOT be intercepted as zero-action questions
    assert classify_question("Look up the population of Madrid on Wikipedia") is None
    assert classify_question("How tall is the Eiffel Tower on Wikipedia") is None
    assert classify_question("How much is 100 US dollars in euros") is None
    assert classify_question("Open Notepad and write hello") is None
    assert classify_question("Open Settings and check display resolution") is None
    assert classify_question("What is this error? Click OK and fix it") is None


def test_answer_question_speaks_directly_with_zero_clicks():
    from freefall.live.agent import LiveAgent
    from freefall.capture.ring import Frame

    class FakeSession:
        def __init__(self):
            self.cfg = SimpleNamespace(resume_after_idle_s=0.0, early_start="off", stt_early="off")
            self.clock = SimpleNamespace(now=lambda: 5.0)
            self.ring = SimpleNamespace(newest=lambda: Frame(b"\xff\xd8\xff\xd9", 960, 540, 1.0, seq=1), seq=1, changes=1)
            self.state = {"front_program": "msedge.exe", "front_title": "Wikipedia - Microsoft Edge"}
            self.emitted = []
            self.labels = []

        async def emit(self, kind, **data):
            self.emitted.append((kind, data))

        async def label(self, lbl, detail=None):
            self.labels.append((lbl, detail))

    class FakeCloud:
        def __init__(self):
            self.calls = []

        async def stream(self, msgs, images=(), max_tokens=220, thinking=None):
            self.calls.append((msgs, list(images), thinking))
            yield "Tokyo is the capital of Japan."

    async def run():
        s = FakeSession()
        agent = LiveAgent(s, SimpleNamespace(max_fps=1.0), resolver=None, decider=None)
        cloud = FakeCloud()
        agent._plan_cloud_provider = lambda: cloud
        trace = []
        out = await agent._answer_question(
            "What is the capital of Japan?",
            "general",
            trace,
            lambda summary, ok=False: {"ok": ok, "summary": summary},
        )
        assert out["ok"] is True and out["answered"] is True
        assert "Tokyo" in out["summary"]
        assert cloud.calls[0][1] == []  # general question sends NO screenshot
        assert cloud.calls[0][2] == "off"
        assert any(k == "say" and "Tokyo" in d["text"] for k, d in s.emitted)

        # Screen question DOES attach the frame
        out2 = await agent._answer_question(
            "What do you see on my screen?",
            "screen",
            trace,
            lambda summary, ok=False: {"ok": ok, "summary": summary},
        )
        assert out2["ok"] is True and out2["answered"] is True
        assert len(cloud.calls[1][1]) == 1

    asyncio.run(run())


def test_instant_sites_and_short_done_reply():
    from freefall import instant
    from freefall.live.local import _short_done_reply

    assert instant.match("go to Gmail").text == "https://mail.google.com"
    assert instant.match("go to Claude").text == "https://claude.ai"
    assert instant.match("go to Pinterest").text == "https://pinterest.com"
    assert instant.match("open Gmail").text == "Gmail"  # resolved by Rust website_fallback after installed apps
    assert instant.match("go to settings") is None  # not treated as https://settings.com

    assert _short_done_reply("Opened https://mail.google.com in the browser", "open Gmail") == "Done."
    assert _short_done_reply("Navigated to YouTube and opened the homepage", "open YouTube") == "Done."
    assert _short_done_reply("Done", "open Gmail") == "Done."
    assert "Tokyo" in _short_done_reply("Tokyo is the capital of Japan.", "What is the capital of Japan?")


def test_agent_screen_notes_show_update_hide():
    from freefall.live import owl_plan
    from freefall.live.agent import LiveAgent, classify_question
    from freefall.capture.ring import Frame

    # Requests to put/modify/clear text on screen must go to the planner, not zero-action speech
    assert classify_question("Write the answer on screen") is None
    assert classify_question("Show me the steps on screen") is None
    assert classify_question("Make it bigger") is None
    assert classify_question("Move it to the top right") is None
    assert classify_question("Clear it") is None

    # owl_plan parses note.show / note.update / note.hide cleanly
    lines, end, _ = owl_plan.parse(
        'note.show {"id":"steps","text":"1. Open Settings\\n2. Click Display","x":78,"y":20,"size":"md","color":"echo"}\n'
        'done "Done."'
    )
    assert len(lines) == 1 and lines[0].startswith("note.show ") and end == "done"

    class FakeSession:
        def __init__(self):
            self.cfg = SimpleNamespace(resume_after_idle_s=0.0, early_start="off", stt_early="off")
            self.clock = SimpleNamespace(now=lambda: 1.0)
            self.ring = SimpleNamespace(newest=lambda: Frame(b"\xff\xd8\xff\xd9", 1280, 720, 1.0, seq=1), seq=1, changes=1)
            self.emitted = []

        async def emit(self, kind, **data):
            self.emitted.append((kind, data))

    async def run():
        s = FakeSession()
        agent = LiveAgent(s, SimpleNamespace(max_fps=1.0), resolver=None, decider=None)

        # 1. Show note
        out = await agent._run_plan_lines([
            'note.show {"id":"steps","text":"1. Open Settings\\n2. Click Display","x":75,"y":20,"size":"md","color":"echo"}'
        ])
        assert out["ok"] is True
        assert s.emitted[-1][0] == "ink.draw"
        assert s.emitted[-1][1]["shape"] == "note"
        assert s.emitted[-1][1]["params"]["font_size"] == 18
        assert "steps" in agent._format_active_notes()

        # 2. Update: make it bigger, move to top-right, make it red (preserves text!)
        out2 = await agent._run_plan_lines([
            'note.update {"size":"bigger","pos":"top-right","color":"red"}'
        ])
        assert out2["ok"] is True
        p2 = s.emitted[-1][1]["params"]
        assert p2["id"] == "steps"
        assert p2["font_size"] == 24
        assert p2["color"] == "red"
        assert p2["x"] == round(0.82 * 1280)
        assert "Open Settings" in p2["text"]

        # 3. Multiple notes allowed
        out3 = await agent._run_plan_lines([
            'note.show {"id":"tip","text":"Second card","x":20,"y":80,"size":"sm","color":"blue"}'
        ])
        assert out3["ok"] is True
        assert len(agent._screen_notes) == 2

        # 4. Hide one by id, then clear all
        out4 = await agent._run_plan_lines(['note.hide {"id":"tip"}'])
        assert out4["ok"] is True and len(agent._screen_notes) == 1
        assert s.emitted[-1][1]["shape"] == "note_hide" and s.emitted[-1][1]["params"]["id"] == "tip"

        out5 = await agent._run_plan_lines(['note.hide {"id":"all"}'])
        assert out5["ok"] is True and len(agent._screen_notes) == 0

        # 5. Safety: refuses credential prompt on screen
        out_bad = await agent._run_plan_lines(['note.show {"id":"p","text":"Please enter your password"}'])
        assert out_bad["ok"] is False

    asyncio.run(run())


def test_planner_ttft_timeout_raises_cleanly():
    from freefall.live import owl_plan
    from freefall.capture.ring import Frame

    class HungProvider:
        async def stream(self, msgs, **kw):
            await asyncio.sleep(5.0)
            yield 'done "late"'

    async def run():
        planner = owl_plan.Planner("open Calculator")
        frame = Frame(b"\xff\xd8\xff\xd9", 960, 540, 1.0, seq=1)
        meta = {}
        try:
            await owl_plan.next_cloud(
                planner,
                HungProvider(),
                frame,
                [],
                on_meta=meta.update,
                first_token_timeout_s=0.08,
            )
            assert False, "expected TimeoutError"
        except TimeoutError as exc:
            assert "ttft" in str(exc).lower()
            assert meta.get("timeout_stage") == "ttft"

    asyncio.run(run())


def test_self_control_routing_and_new_tab_in_existing_browser():
    from freefall import instant
    from freefall.live.local import classify_self_control

    # Self-control routes BEFORE planner
    assert classify_self_control("hide") == "hide_bar"
    assert classify_self_control("hide yourself") == "hide_bar"
    assert classify_self_control("hide the orb") == "hide_bar"
    assert classify_self_control("show yourself") == "show_bar"
    assert classify_self_control("stop listening") == "stop_live"
    assert classify_self_control("be quiet") == "mute_voice"
    assert classify_self_control("clear that") == "clear_ui"
    assert classify_self_control("escóndete") == "hide_bar"
    assert classify_self_control("cállate") == "mute_voice"
    # Normal app requests must NOT be intercepted
    assert classify_self_control("hide the sidebar in VS Code") is None
    assert classify_self_control("open a new tab in my Edge window") is None

    # Opening a new tab in an existing browser focuses it and presses ctrl+t ONCE (no new window)
    lines = instant.instant_plan_lines("open a new tab in my Edge window")
    assert lines == ['open "Edge"', "press ctrl+t"]
    lines2 = instant.instant_plan_lines("open new tab in Chrome")
    assert lines2 == ['open "Google Chrome"', "press ctrl+t"]
