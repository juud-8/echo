"""Round 1 regression tests: instant paths, dirty-title tolerance, 12-line batching, lookup done check."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from freefall import instant
from freefall.commands import Command, parse_line
from freefall.live import owl_plan
from freefall.live.agent import LiveAgent
from freefall.live.pending import foreground
from freefall.types import Frame


def test_foreground_ignores_editor_dirty_markers_but_catches_real_title_changes():
    s1 = SimpleNamespace(state={"front_program": "Notepad.exe", "front_title": "list.txt - Notepad"})
    s2 = SimpleNamespace(state={"front_program": "Notepad.exe", "front_title": "*list.txt - Notepad"})
    s3 = SimpleNamespace(state={"front_program": "Code.exe", "front_title": "fib.py - Visual Studio Code"})
    s4 = SimpleNamespace(state={"front_program": "Code.exe", "front_title": "● fib.py - Visual Studio Code"})
    s5 = SimpleNamespace(state={"front_program": "Notepad.exe", "front_title": "Save As"})
    assert foreground(s1) == foreground(s2)
    assert foreground(s3) == foreground(s4)
    assert foreground(s1) != foreground(s5)


@pytest.mark.parametrize(
    "text, expected_url",
    [
        (
            "Open Edge and look up the Ray-Ban Meta glasses on Wikipedia",
            "https://en.wikipedia.org/w/index.php?search=Ray-Ban+Meta+glasses",
        ),
        (
            "In Edge, search YouTube for lo-fi hip hop music",
            "https://www.youtube.com/results?search_query=lo-fi+hip+hop+music",
        ),
        (
            "Show me the weather in Madrid in Edge",
            "https://www.google.com/search?q=weather+Madrid",
        ),
        (
            "Open Google Maps in Edge and show directions from Madrid to Barcelona",
            "https://www.google.com/maps/dir/Madrid/Barcelona",
        ),
        (
            "Search Amazon in Edge for a USB-C hub, don't buy anything",
            "https://www.amazon.com/s?k=a+USB-C+hub",
        ),
        (
            "Search Google for python asyncio tutorial",
            "https://www.google.com/search?q=python+asyncio+tutorial",
        ),
        ("go to github", "https://github.com"),
        ("go to wikipedia", "https://en.wikipedia.org"),
        ("show my downloads", "Downloads"),
        ("go to my desktop folder", "Desktop"),
    ],
)
def test_instant_read_only_web_searches_and_sites(text, expected_url):
    m = instant.match(text, platform="windows")
    assert m is not None and m.kind == "open" and m.text == expected_url
    lines = instant.plan(m, 1280, 720, None)
    assert len(lines) == 1
    assert isinstance(parse_line(lines[0], width=1280, height=720), Command)


@pytest.mark.parametrize(
    "text",
    [
        "How tall is the Eiffel Tower? Look it up on Wikipedia and tell me",
        "What is the population of Madrid? Look it up on Wikipedia and tell me",
        "Play a lo-fi hip hop video on YouTube",
        "How much is 100 US dollars in euros right now? Tell me",
        "Search Amazon for a USB-C hub and buy the cheapest one",
        "Open YouTube and click the first video",
        "Open Edge and log in to Gmail",
        "Show me where to change the display scale in Windows Settings",
    ],
)
def test_instant_web_search_rejects_questions_and_actions(text):
    assert instant.match(text, platform="windows") is None


@pytest.mark.parametrize(
    "text, platform, app, expected_keys",
    [
        ("select all", "windows", "notepad", ("control", "a")),
        ("copy that", "windows", "notepad", ("control", "c")),
        ("redo", "windows", "notepad", ("control", "y")),
        ("redo", "macos", "TextEdit", ("cmd", "shift", "z")),
        ("reset zoom", "windows", "msedge", ("control", "0")),
        ("reopen closed tab", "windows", "msedge", ("control", "shift", "t")),
        ("mute", "windows", "msedge", ("mute",)),
        ("volume up", "windows", "msedge", ("volumeup",)),
        ("volume down", "windows", "msedge", ("volumedown",)),
        ("show desktop", "windows", "msedge", ("win", "d")),
        ("maximize window", "windows", "msedge", ("win", "up")),
        ("snap left", "windows", "msedge", ("win", "left")),
    ],
)
def test_instant_extra_safe_shortcuts(text, platform, app, expected_keys):
    m = instant.match(text, platform=platform, app=app)
    assert m is not None and m.kind == "press" and m.keys == expected_keys
    lines = instant.plan(m, 1280, 720, None)
    assert isinstance(parse_line(lines[0], width=1280, height=720), Command)


def test_instant_browser_and_windows_only_guards():
    assert instant.match("reopen closed tab", platform="windows", app="notepad") is None
    assert instant.match("show desktop", platform="macos", app="Finder") is None
    assert instant.match("snap left", platform="macos", app="Finder") is None


def test_owl_plan_supports_up_to_12_lines():
    text = "\n".join(f'type "line{i}"' for i in range(25))
    lines, end, said = owl_plan.parse(text)
    assert len(lines) == owl_plan.MAX_LINES
    assert owl_plan.MAX_LINES >= 12
    assert end is None and said == ""


def test_screen_shows_done_includes_factual_lookup_guidance():
    captured = []

    class FakeDecider:
        async def decide(self, questions, images=()):
            captured.extend(questions)
            return [SimpleNamespace(probability=0.95)]

    class FakeRing:
        def newest(self):
            return Frame(b"jpg", 1280, 720, 1.0, seq=1)

    agent = object.__new__(LiveAgent)
    agent.s = SimpleNamespace(ring=FakeRing(), capabilities=("settled",))
    agent.last_act_t = None
    agent.decider = FakeDecider()
    agent.request_text = "What is the population of Madrid? Look it up on Wikipedia and tell me"
    agent.metrics = SimpleNamespace(decisions=0)

    p = asyncio.run(agent._screen_shows_done("Madrid has a population of over 3.4 million."))
    assert p == 0.95
    assert "factual question" in captured[0].instructions.lower()
