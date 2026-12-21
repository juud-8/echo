"""Regression tests for BRIEF-19 Day Round 1 speed optimizations."""

import asyncio
import time
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from freefall import instant
from freefall.live.agent import _step1_opens_away
from freefall.live.local import LocalLiveBackend
from freefall.live.pending import InstantPlan
from freefall.types import Frame


def test_preopen_url_matches_factual_web_lookups():
    assert instant.preopen_url("What is the population of Madrid? Look it up on Wikipedia and tell me") == (
        "https://en.wikipedia.org/wiki/Madrid"
    )
    assert instant.preopen_url("How tall is the Eiffel Tower? Look it up on Wikipedia and tell me") == (
        "https://en.wikipedia.org/wiki/Eiffel_Tower"
    )
    assert instant.preopen_url("How much is 100 US dollars in euros right now? Tell me") == (
        "https://www.google.com/search?q=100+US+dollars+in+euros"
    )
    assert instant.preopen_url("What is the weather in Tokyo right now? Tell me") == (
        "https://www.google.com/search?q=weather+Tokyo"
    )
    # Non-lookup tasks must NOT pre-open
    assert instant.preopen_url("Open OBS Studio and check Video settings") is None
    assert instant.preopen_url("In Documents\\sort_files, make two folders") is None
    # Padded 1900-space string must reject instantaneously (< 10 ms)
    t0 = time.monotonic()
    assert instant.preopen_url(" " * 1900 + "What is the population of Madrid?") is None
    assert (time.monotonic() - t0) < 0.01


def test_instant_plan_lines_safe_multi_step_paths():
    assert instant.instant_plan_lines("Use the Calculator app to work out 15 percent of 240") == [
        'open "Calculator"',
        'type "240*15%"',
        "press enter",
    ]
    assert instant.instant_plan_lines("Create a new folder on my Desktop called Echo Test") == [
        'open "Desktop"',
        "press ctrl+shift+n",
        'type "Echo Test"',
        "press enter",
    ]
    assert instant.instant_plan_lines("Play a lo-fi hip hop video on YouTube") == [
        'open "https://www.youtube.com/results?search_query=lo-fi+hip+hop+video"'
    ]
    # Multi-item or unsafe folder requests must fall through to the planner
    assert instant.instant_plan_lines("In my Documents folder, make a folder called Echo Trip with a text file inside named list.txt") is None
    assert instant.instant_plan_lines("Create a new folder on my Desktop called ..\\bad") is None
    # Non-browser target app disables web_search
    assert instant.instant_plan_lines("Play a lo-fi hip hop video on YouTube", web_search=False) is None


def test_local_backend_wraps_instant_plan_lines():
    im = Image.new("RGB", (64, 64))
    buf = BytesIO()
    im.save(buf, "JPEG")
    frame = Frame(buf.getvalue(), 64, 64, 1.0, seq=1)

    backend = LocalLiveBackend()
    backend.host = SimpleNamespace(
        s=SimpleNamespace(
            ring=SimpleNamespace(newest=lambda: frame),
            state={"front_program": "explorer.exe"},
            target_app=None,
        )
    )
    lines = backend._instant_lines("Use the Calculator app to work out 15 percent of 240")
    assert isinstance(lines, InstantPlan)
    assert list(lines) == ['open "Calculator"', 'type "240*15%"', "press enter"]

    # Bound target_app must NOT launch Calculator via InstantPlan
    backend.host.s.target_app = "Notepad"
    assert backend._instant_lines("Use the Calculator app to work out 15 percent of 240") is None


def test_step1_opens_away_skips_only_stale_window_ax():
    assert _step1_opens_away("Open OBS Studio, open Settings", "msedge.exe", "Edge") is True
    assert _step1_opens_away("Open OBS Studio, open Settings", "obs64.exe", "OBS") is False
    assert _step1_opens_away("Open https://excalidraw.com in Edge", "explorer.exe", "Documents") is True
    assert _step1_opens_away("In Documents\\Echo Skydive Tests\\sort_files, make two folders", "msedge.exe", "Edge") is True
    assert _step1_opens_away("In Documents\\Echo Skydive Tests\\sort_files, make two folders", "explorer.exe", "sort_files - File Explorer") is False
    # Acting in currently open Notepad must NOT skip AX
    assert _step1_opens_away("In the Notepad window that's open, replace all the text", "notepad.exe", "notes.txt - Notepad") is False
    # Retries (multiline goals) must NOT skip AX
    assert _step1_opens_away("Open OBS Studio\n(Last try stopped...)", "msedge.exe", "Edge") is False
