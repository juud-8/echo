"""Echo says "Done." only when it is (2026-12-23, seen with the real planner on the desktop):
it said so with Notepad's Save as dialog still open, and after its typing had been refused."""

import asyncio

import pytest

from freefall.live import owl_plan
from freefall.live.agent import MAX_DIALOG_HOLDS

from test_echo_plain_failures import Cloud
from test_live_plan_recovery import _frame, _make_agent

SAVE = "Save as"
REFUSED = "type refused: keyboard focus is currently on a button, not an editable text box."


def run(monkeypatch, turns, goal="add bread to the list and save it", titles=None, outs=None):
    """The planner says `turns`; `titles` is what is in front after each line that ran."""
    for k, v in {"ECHO_PLAN_CLOUD": "always", "ECHO_PLAN_STREAM": "0", "ECHO_STEP_CHECK": "off"}.items():
        monkeypatch.setenv(k, v)
    ran: list[str] = []
    asked: list[str] = []
    titles, outs = dict(titles or {}), list(outs or [])

    class Seen(Cloud):
        async def stream(self, messages, *a, **k):
            asked.append(str(messages))
            async for part in super().stream(messages, *a, **k):
                yield part

    async def live_act(lines):
        ran.extend(lines)
        ring.push(_frame("gray", rect=(200, 200, 320, 224), seq_t=len(ran) + 1.0))
        for line in lines:
            if line in titles:
                session.state["front_title"] = titles[line]
        return [f"{line} (ok)" for line in lines]

    agent, session, ring = _make_agent(live_act)
    if outs:
        real_run = agent._run_plan_lines

        async def run_lines(lines, **k):
            return outs.pop(0) if outs else await real_run(lines, **k)

        monkeypatch.setattr(agent, "_run_plan_lines", run_lines)
    cloud = Seen(*turns)
    monkeypatch.setattr(agent, "_plan_cloud_provider", lambda: cloud)
    real = asyncio.sleep
    monkeypatch.setattr("freefall.live.agent.asyncio.sleep", lambda s, *a: real(0))
    return asyncio.run(agent.tool_operate(goal)), ran, asked


def test_done_waits_while_the_save_dialog_is_open(monkeypatch):
    out, ran, asked = run(monkeypatch, ['press ctrl+s\ndone "Done."', 'press escape\ndone "Saved."'],
                          titles={"press ctrl+s": SAVE, "press escape": "groceries.txt - Notepad"})
    assert out["ok"] and out["summary"] == "Saved." and ran == ["press ctrl+s", "press escape"]
    assert 'the "Save as" window is still open' in asked[1]


def test_a_dialog_that_never_closes_is_not_reported_as_done(monkeypatch):
    out, _, asked = run(monkeypatch, ['press ctrl+s\ndone "Done."', 'done "Done."'], titles={"press ctrl+s": SAVE})
    assert not out["ok"] and out["summary"] == 'I could not finish that: the "Save as" window is still open'
    assert len(asked) == MAX_DIALOG_HOLDS + 1


@pytest.mark.parametrize("goal, title", [
    ("open the save as dialog in Notepad", SAVE),
    ("press ctrl+s in Notepad", SAVE),
    ("add bread to the list and save it", "groceries.txt - Notepad"),
    ("add bread to the list and save it", "Open orders - Google Chrome"),
])
def test_done_is_not_held_without_a_reason(monkeypatch, goal, title):
    out, _, asked = run(monkeypatch, ['press ctrl+s\ndone "Done."'], goal=goal, titles={"press ctrl+s": title})
    assert out["ok"] and len(asked) == 1


def test_refused_typing_is_not_reported_as_done(monkeypatch):
    refused = {"ok": False, "replan": True, "error": REFUSED, "done": ["press ctrl+end (ok)"]}
    out, ran, asked = run(monkeypatch, ['press ctrl+end\ntype "bread"\ndone "Done."', 'done "Done."', 'fail "The file is not open"'],
                          outs=[refused])
    assert not out["ok"] and "The file is not open" in out["summary"] and ran == []
    assert "your text was refused" in asked[2]


def test_done_is_taken_once_the_text_went_in_or_the_planner_looked_again(monkeypatch):
    refused = {"ok": False, "replan": True, "error": REFUSED, "done": []}
    typed = {"ok": True, "done": ['type "bread" (ok)']}
    out, _, asked = run(monkeypatch, ['type "bread"\ndone "Done."', 'type "bread"\ndone "Added."'], outs=[refused, typed])
    assert out["ok"] and out["summary"] == "Added." and len(asked) == 2
    out, _, asked = run(monkeypatch, ['type "bread"\ndone "Done."', 'done "It is there."'], outs=[refused])
    assert out["ok"] and len(asked) == 3  # held once, then the planner's own look decides


def test_the_planner_is_told_to_open_a_file_directly():
    told = owl_plan.system_for("add a line to list.txt in Notepad")
    assert 'open "Documents\\Notes\\list.txt"' in told and "NEVER open the app first" in told
