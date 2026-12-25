"""The capability registry (live/registry.py): what is defined once reaches every place that needs it."""

import re

import pytest

from freefall import background
from freefall.live import files, offscreen, owl_plan, registry

EVERY = [(cap, c) for cap in registry.ALL for c in cap.commands]


def test_the_prompt_has_every_capability_and_no_marker_is_left():
    assert "<capability" not in owl_plan.SYSTEM
    for cap in registry.ALL:
        for text in (*cap.lines, cap.rule):
            assert owl_plan.SYSTEM.split("\n").count(text) == 1


@pytest.mark.parametrize("cap, c", EVERY, ids=lambda x: getattr(x, "verb", ""))
def test_each_command_is_read_labeled_and_known(cap, c):
    line = f'{cap.name}.{c.verb} "Desktop\\\\a"'
    assert c.prompt.startswith(f"{cap.name}.{c.verb} ")
    assert owl_plan.parse(line)[0] == [line]
    assert owl_plan.parse(f'open "Desktop"  {line}')[0][-1] == line  # run together with another
    assert registry.command(line.upper()) is c
    assert offscreen.step_label(line) not in ("", cap.busy)
    assert bool(background.CAN.match(line)) is not cap.screen
    assert re.fullmatch(registry.PATTERN, f"{cap.name}.{c.verb}")
    assert not c.reads or c.answered  # the planner is told something while its answer waits


def test_the_code_that_runs_a_line_is_looked_up_then(monkeypatch):
    # Tests of the safety checks stand in for files.run; a kept reference would run the real one behind them.
    monkeypatch.setattr(files, "run", lambda line: "stand-in")
    assert registry.of('file.list "Desktop"').run('file.list "Desktop"') == "stand-in"


def test_only_a_command_that_changes_nothing_counts_as_reading():
    # Reading lines do not ask after a page gave orders, so this list is a safety decision.
    assert [f"{cap.name}.{c.verb}" for cap, c in EVERY if c.reads] == ["file.list"]
    for line in ('file.delete "a"', "file.lists", "file_list", "tool.run a.b", ""):
        assert not registry.reads(line)


def test_a_capability_is_in_the_prompt_only_when_the_request_calls_for_it():
    for cap in registry.ALL:
        assert not cap.wanted.search("open Spotify")
        assert not set(cap.lines) & set(owl_plan.system_for("open Spotify").split("\n"))
        if cap.in_every_job and not cap.screen:
            assert set(cap.lines) <= set(background.system_for("open Spotify").split("\n"))


def test_a_written_file_settles_text_that_was_still_owed():
    from freefall.live.agent import put_text

    assert put_text('file.write "notes.txt" "milk"')
    assert put_text('type "milk" (ok)')
    assert not put_text('file.list "Documents"')
    assert not put_text('type "milk" (denied: risk 1.00)')
