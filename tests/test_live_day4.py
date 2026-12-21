"""Unit tests for BRIEF-19 Day Round 4 speed optimizations."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from freefall import instant
from freefall.live.agent import LiveAgent
from freefall.live.resolve import match_ax


def test_match_ax_prefers_full_phrase_send_to_over_stripped_send():
    cands = [
        {"role": "AXButton", "win_role": "button", "title": "Send", "x": 100, "y": 50, "w": 60, "h": 28},
        {"role": "AXMenuItem", "win_role": "menuitem", "title": "Send to", "x": 580, "y": 600, "w": 120, "h": 24},
    ]
    hit = match_ax("Send to", cands)
    assert hit is not None
    el, _ = hit
    assert el["title"] == "Send to"


def test_preopen_start_zip_folder():
    assert instant.preopen_start("Make a zip file of the Echo Zip Test folder in my Documents") == ("Documents", False)
    assert instant.preopen_start("Zip Echo Zip Test in Documents") == ("Documents", False)
    assert instant.preopen_start("Compress reports in Desktop") == ("Desktop", False)


def test_f2_target_problem_uses_request_text_when_goal_text_unset(monkeypatch):
    monkeypatch.setattr("freefall.live.agent.explorer_selection", lambda: ["Echo Rename Test.txt"])

    agent = object.__new__(LiveAgent)
    agent.s = SimpleNamespace(state={"front_program": "explorer.exe"})
    agent._goal_text = ""
    agent.request_text = r"In Documents\Echo Skydive Tests\rename_test, rename the file Echo Rename Test.txt to Echo Renamed.txt"

    assert asyncio.run(agent._f2_target_problem()) is None

    # Still blocks renaming an unrelated file not mentioned in request_text!
    monkeypatch.setattr("freefall.live.agent.explorer_selection", lambda: ["Adobe"])
    problem = asyncio.run(agent._f2_target_problem())
    assert problem is not None and "Adobe" in problem
