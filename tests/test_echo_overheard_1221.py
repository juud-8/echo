"""Echo, 2026-12-21: talk that is not for Echo must not press anything or make it speak."""
import asyncio
from types import SimpleNamespace

import pytest

from freefall.audio.utterance import is_stop
from freefall.early_start import is_complete_clause
from freefall.live import local as local_mod
from freefall.live.agent import LiveAgent
from freefall.live.local import LocalLiveBackend
from freefall.live.owl_plan import NOT_FOR_ME


@pytest.mark.parametrize("text,stop", [
    ("Para, para, para, para, para, que me vas a hacer daño. Para.", True),
    ("Stop stop stop stop", True), ("stop, stop", True), ("Para.", True),
    ("para mañana crea una nota", False), ("Stop the music", False), ("cancel cancel my alarm", False),
])
def test_repeated_stop_words(text, stop):
    assert is_stop(text) is stop


@pytest.mark.parametrize("text,done", [
    ("Abre la carpeta de", False), ("Busca vuelos a Madrid y", False), ("Crea una carpeta en", False),
    ("Abre la carpeta de fotos", True), ("Busca vuelos a Madrid", True), ("Open the folder in", False),
])
def test_spanish_sentences_wait_for_their_end(text, done):
    assert is_complete_clause(text) is done


class Host:
    def __init__(self): self.held = []
    def open_confirm(self): return None
    def hold(self, on): self.held.append(on)
    def recent_steps(self): return []


def backend():
    async def interp(*a): return {"do": "new", "goal": a[0], "add": "", "say": ""}
    b = LocalLiveBackend(interpreter=interp)
    b.host = Host()
    b.started = []
    async def start(goal): b.started.append(goal)
    b._start = start
    return b


def test_stop_and_silence_start_nothing_when_idle():
    b = backend()
    for text in ("Para, para, para, para que me haces daño.", "Stop.", "", " ... "):
        asyncio.run(b.understand(text))
    assert b.started == []


def test_a_question_nobody_answered_expires():
    b = backend()
    b._question, b._question_t = "Which file?", local_mod.time.monotonic() - 130
    asyncio.run(b.understand("  "))
    assert b.started == [] and b._question == ""


def test_overheard_talk_ends_without_a_word():
    b = backend()
    said = []
    async def say(text, **k): said.append(text)
    b._say = say

    async def go():
        b._busy, b._phase = True, {"c1": "operate"}
        await b.send_tool_result("c1", "operate", {"ok": False, "summary": f"Impossible: {NOT_FOR_ME}"})
        return [b._q.get_nowait().kind for _ in range(b._q.qsize())]

    kinds = asyncio.run(go())
    assert said == [] and kinds[-1] == "turn_complete" and not b._busy


@pytest.mark.parametrize("front,request_,line,refused", [
    ("claude", "que me vas a hacer daño", 'click @"Stop"', True),
    ("claude", "press the stop button", 'click @"Stop"', False),
    ("claude", "stop the task in claude", 'click @"Stop"', False),
    ("claude", "open my downloads", 'click @"Downloads"', False),
    ("notepad", "que me vas a hacer daño", 'click @"Stop"', False),
])
def test_clicks_in_claude_need_to_be_asked_for(front, request_, line, refused):
    a = SimpleNamespace(s=SimpleNamespace(state={"front_program": front}), request_text=request_, _goal_text="")
    assert bool(LiveAgent.click_guard(a, line)) is refused
