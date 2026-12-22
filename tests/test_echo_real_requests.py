"""What the first run with Claude planning found (2026-12-22): four ways a request
went wrong that scripted replies could not show."""

import asyncio

import pytest
from test_live_plan_recovery import _frame, _make_agent, _ScriptedCloud
from test_live_voice import kinds, run

from freefall.live import voice
from freefall.live.agent import classify_question
from freefall.live.local import _short_done_reply

ASKED = "Deleting this account is permanent. Do you want me to press Delete account?"


@pytest.mark.parametrize("said", [
    "What does this page say about bulbs?", "Is this kettle any good?", "Summarise this page", "¿Qué dice esta página?",
])
def test_a_question_about_the_page_goes_to_the_one_who_sees_it(said):
    """Echo had asked something; the step that reads the reply cannot see the screen, and
    answered "I can't see any bulbs on this page"."""
    b, events, _ = run(said, {"do": "reply", "say": "I can't see any."}, busy=False, question=ASKED)
    assert events[-1].kind == "tool_call" and events[-1].args["goal"] == said
    assert "transcript_out" not in kinds(events) and not b._question


def test_an_unclear_answer_still_gets_a_short_question():
    _, events, _ = run("Hmm, which one", {"do": "reply", "say": "Delete the account?"}, busy=False, question=ASKED)
    assert "tool_call" not in kinds(events) and "transcript_out" in kinds(events)


def test_a_question_while_echo_works_does_not_stop_the_work():
    _, events, _ = run("Is this page done yet?", {"do": "reply", "say": "Almost."}, busy=True)
    assert "tool_call" not in kinds(events)


def test_the_ears_are_told_that_they_cannot_see():
    assert "cannot see the screen" in voice.SYSTEM


@pytest.mark.parametrize("goal,kind", [
    ("How do I start this soup?", None), ("Why is this kettle so loud?", None), ("How do I turn it on here?", None),
    ("Why are the shops closed this week?", "general"), ("How do vaccines work?", "general"),
    ("What is the capital of Japan?", "general"), ("What is this error?", "screen"),
])
def test_a_question_about_this_is_not_general_knowledge(goal, kind):
    assert classify_question(goal) == kind


@pytest.mark.parametrize("goal", ["Summarise this page", "Summarize this note", "Sum up this mail", "Describe this picture",
                                  "Translate this into English", "Resume esta página"])
def test_what_the_user_asked_to_hear_is_said(goal):
    text = "It has two storage tips: keep bulbs dry, and keep them out of the sun."
    assert _short_done_reply(text, goal).startswith("It has two storage tips")


def _press_send(monkeypatch, replies, **kw):
    for k, v in {"ECHO_PLAN_CLOUD": "always", "ECHO_PLAN_STREAM": "0", "ECHO_STEP_CHECK": "off"}.items():
        monkeypatch.setenv(k, v)
    asked = []

    async def live_act(lines):
        asked.append(lines[0])
        ring.push(_frame("gray", seq_t=len(asked) + 1.0))
        return [f'{lines[0]} (denied: target is button "Send" (not confirmed))' if len(asked) not in kw.get("yes", ()) else f"{lines[0]} (ok)"]

    agent, _, ring = _make_agent(live_act, cands=[{"role": "button", "title": "Send", "x": 200, "y": 200, "w": 80, "h": 24}])
    cloud = _ScriptedCloud(replies)
    agent._plan_cloud_provider = lambda: cloud
    return agent, cloud, asked


def test_after_a_no_the_same_step_is_not_asked_again(monkeypatch):
    agent, cloud, asked = _press_send(monkeypatch, ['click @"Send"', 'click  @"send"', 'click @"Send"', 'done "Sent."'])
    out = asyncio.run(agent.tool_operate("Press Send on this page"))
    assert len(asked) == 1  # one question, not three
    assert "said no" in cloud.prompts[1] and "not confirmed" not in cloud.prompts[1]
    assert out["ok"] is False and "said no" in str(out)


def test_a_new_request_may_ask_again(monkeypatch):
    agent, _, asked = _press_send(monkeypatch, ['click @"Send"', 'fail "You said no."', 'click @"Send"\ndone "Sent."'], yes=(2,))
    asyncio.run(agent.tool_operate("Press Send on this page"))
    agent.open_job(new_request=True)
    asyncio.run(agent.tool_operate("Press the Send button, the message is ready"))
    assert len(asked) == 2


def test_after_a_no_another_way_is_still_open(monkeypatch):
    agent, _, asked = _press_send(monkeypatch, ['click @"Send"', 'press ctrl+s\ndone "Saved."'], yes=(2,))
    out = asyncio.run(agent.tool_operate("Send it, or save it"))
    assert len(asked) == 2 and out["ok"] is True, out


def test_after_a_repeated_no_the_answer_still_comes(monkeypatch):
    """The second run with Claude planning: it had read "Meeting at ten", asked for the refused click once more,
    and the user got "You said no to that" instead of the time."""
    agent, cloud, asked = _press_send(monkeypatch, ['click @"Send"', 'click @"Send"', 'done "The meeting is at ten."'])
    out = asyncio.run(agent.tool_operate("When is the meeting on this page?"))
    assert len(asked) == 1 and len(cloud.prompts) == 3  # never asked again
    assert out["ok"] is True and "at ten" in str(out), out
