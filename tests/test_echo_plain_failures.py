"""When the planner cannot answer, Echo stops and says why in one sentence (2026-12-21).
It used to try four times at once and end with "Planner step failed (ProviderError)", and a
request Claude declined looked like an empty answer."""

import asyncio
import json

import httpx
import pytest

from freefall.providers import get_provider
from freefall.providers.base import ModelRefused, ProviderError, plain_failure

from test_live_plan_recovery import _frame, _make_agent
from test_providers import cfg_with, collect, mock, sse  # noqa: F401  (mock is a fixture)


def refusal(before: str = "", details: dict | None = None) -> list[dict]:
    events = [{"type": "message_start", "message": {"usage": {"input_tokens": 9}}}]
    if before:
        events.append({"type": "content_block_delta", "delta": {"type": "text_delta", "text": before}})
    return [*events,
            {"type": "message_delta", "delta": {"stop_reason": "refusal", "stop_details": details}, "usage": {"output_tokens": 3}},
            {"type": "message_stop"}]


@pytest.mark.parametrize(
    "before, details, category",
    [("", None, None), ("click 1 2\n", {"type": "refusal", "category": "cyber", "explanation": "no"}, "cyber"),
     ("", {"type": "refusal", "category": None, "explanation": None}, None), ("", {"category": "a_new_one"}, "a_new_one")],
)
def test_a_declined_request_is_an_error_not_an_empty_answer(mock, monkeypatch, before, details, category):  # noqa: F811
    mock(lambda r: sse(refusal(before, details)))
    p = get_provider("anthropic:claude-haiku-5-5", cfg_with(monkeypatch, ANTHROPIC_API_KEY="k"))
    with pytest.raises(ModelRefused) as exc:
        collect(p)
    assert exc.value.category == category and p.timing.output_tokens == 3


@pytest.mark.parametrize("stop, cut", [("end_turn", False), ("max_tokens", True), ("model_context_window_exceeded", True)])
def test_other_stop_reasons_end_normally(mock, monkeypatch, stop, cut):  # noqa: F811
    mock(lambda r: sse([
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "wait\n"}},
        {"type": "message_delta", "delta": {"stop_reason": stop, "stop_details": None}, "usage": {"output_tokens": 1}},
        {"type": "message_stop"}]))
    p = get_provider("anthropic:claude-haiku-5-5", cfg_with(monkeypatch, ANTHROPIC_API_KEY="k"))
    assert "".join(collect(p)) == "wait\n" and p.timing.truncated is cut


@pytest.mark.parametrize(
    "exc, says, again",
    [
        (ModelRefused("Claude", "cyber"), "declined this request", False),
        (ProviderError("HTTP 401 from api.anthropic.com: invalid x-api-key", status=401), "did not accept the API key", False),
        (ProviderError("HTTP 400 from api.anthropic.com: Your credit balance is too low", status=400), "out of credit", False),
        (ProviderError("HTTP 402 from api.deepseek.com: Insufficient Balance", status=402), "out of credit", False),
        (ProviderError("HTTP 429 from api.openai.com: insufficient_quota", status=429), "out of credit", False),
        (ProviderError("no Anthropic API key (set ANTHROPIC_API_KEY)"), "need an API key", False),
        (ProviderError("HTTP 404 from api.anthropic.com: model", status=404), "pick another planner", False),
        (ProviderError("HTTP 429 from api.anthropic.com: rate_limit_error", status=429), "too many requests", True),
        (ProviderError("HTTP 529 from api.anthropic.com: overloaded", status=529), "busy right now", True),
        (ProviderError("Anthropic error: overloaded_error"), "busy right now", True),
        (httpx.ConnectError("getaddrinfo failed"), "internet connection", True),
        (ProviderError("Anthropic stream ended before message_stop"), "could not use", True),
    ],
)
def test_every_failure_has_one_plain_sentence(exc, says, again):
    text, retry = plain_failure(exc, "anthropic:claude-haiku-5-5")
    assert says in text and retry is again and "Claude" in text
    assert "HTTP" not in text and "ANTHROPIC_API_KEY" not in text and len(text) < 200


class Cloud:
    """A planner that writes text and then fails, or just fails."""

    name = "anthropic:claude-haiku-5-5"
    vendor = model = "fake"

    def __init__(self, *turns):
        self.turns, self.calls = list(turns), 0

    async def stream(self, messages, images=(), max_tokens=200, thinking=None):
        self.calls += 1
        turn = self.turns.pop(0) if len(self.turns) > 1 else self.turns[0]
        for part in turn if isinstance(turn, tuple) else (turn,):
            if isinstance(part, BaseException):
                raise part
            yield part


def run(monkeypatch, cloud, goal="open the reports folder"):
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_STREAM", "0")
    monkeypatch.setenv("ECHO_STEP_CHECK", "off")
    ran: list[str] = []

    async def live_act(lines):
        ran.extend(lines)
        ring.push(_frame("gray", rect=(200, 200, 320, 224), seq_t=len(ran) + 1.0))
        return [f"{line} (ok)" for line in lines]

    agent, _, ring = _make_agent(live_act)
    monkeypatch.setattr(agent, "_plan_cloud_provider", lambda: cloud)
    slept: list[float] = []
    real = asyncio.sleep

    async def sleep(s, *a):
        slept.append(s)
        await real(0)

    monkeypatch.setattr("freefall.live.agent.asyncio.sleep", sleep)
    return asyncio.run(agent.tool_operate(goal)), ran, slept


def test_a_declined_request_stops_at_once_and_says_so(monkeypatch):
    cloud = Cloud(ModelRefused("Claude"))
    out, ran, _ = run(monkeypatch, cloud)
    assert out["ok"] is False and out["final"] and "declined this request, so I stopped" in out["summary"]
    assert cloud.calls == 1 and ran == []


def test_the_live_session_does_not_send_a_declined_request_again():
    """It retries a failed task once by itself (found by tests/desktop, 2026-12-21)."""
    from freefall.live.local import LocalLiveBackend

    async def go(result):
        b = LocalLiveBackend("owl", None, None)
        b._phase["c1"], b._goal, b._tries, b._busy = "operate", "tidy up", 0, True
        await b.send_tool_result("c1", "operate", {"ok": False, **result})
        out = []
        while not b._q.empty():
            out.append(b._q.get_nowait())
        return [(e.kind, getattr(e, "text", "")) for e in out]

    said = "Claude declined this request, so I stopped."
    events = asyncio.run(go({"summary": said, "final": True}))
    assert ("transcript_out", said) in events and not any(k == "tool_call" for k, _ in events)
    assert any(k == "tool_call" for k, _ in asyncio.run(go({"summary": "Planner step failed (X)"})))


def test_a_wrong_key_is_not_tried_four_times(monkeypatch):
    cloud = Cloud(ProviderError("HTTP 401 from api.anthropic.com: invalid x-api-key", status=401))
    out, _, _ = run(monkeypatch, cloud)
    assert "did not accept the API key" in out["summary"] and cloud.calls == 1


def test_a_busy_planner_is_waited_for(monkeypatch):
    cloud = Cloud(ProviderError("HTTP 529 from api.anthropic.com: overloaded", status=529))
    out, _, slept = run(monkeypatch, cloud)
    assert "busy right now" in out["summary"] and cloud.calls == 4
    assert sorted(s for s in slept if s >= 1)[:3] == [1.0, 2.0, 3.0]


def test_a_question_that_cannot_be_answered_says_why(monkeypatch):
    out, _, _ = run(monkeypatch, Cloud(httpx.ConnectError("no route")), "what is the capital of France?")
    assert "internet connection" in out["summary"]


def test_a_reply_does_not_carry_the_one_before_it():
    """While the voice for one reply was made, the next request came: its reply read "Done.Done."."""
    from types import SimpleNamespace

    from freefall.live.local import LocalLiveBackend

    asked_for_voice = []

    async def tts(text):
        asked_for_voice.append(text)
        return b""

    async def go(speak):
        agent, session, _ = _make_agent(None)
        b = LocalLiveBackend("owl", None, tts)
        b.host = SimpleNamespace(speak=speak)
        await b._say("Done.")
        await b._say("It did not work.", ok=False)
        while not b._q.empty():
            ev = b._q.get_nowait()
            if ev.kind == "transcript_out":  # the turn of the first one has not ended yet
                await agent._on_event(ev)
        return [c.kwargs for c in session.emit.await_args_list if c.args[0] == "live.transcript"]

    want = [{"role": "agent", "text": "Done.", "final": True},
            {"role": "agent", "text": "It did not work.", "final": True, "ok": False}]
    assert asyncio.run(go(False)) == want
    assert asked_for_voice == []  # typed: nobody listens, so no voice is made
    assert asyncio.run(go(True)) == want
    assert asked_for_voice == ["Done.", "It did not work."]


def test_a_line_cut_at_the_length_limit_does_not_run():
    from types import SimpleNamespace

    from freefall.live import owl_plan

    class Cut(Cloud):
        timing = SimpleNamespace(truncated=True)

    for text, want in (("press f5\nscroll down 1", ["press f5"]), ("press f5\n", ["press f5"]), ("scroll down 1", [])):
        planner, seen = owl_plan.Planner("read the page", []), []
        lines, end, _, _ = asyncio.run(owl_plan.next_cloud(planner, Cut(text), _frame(), [], on_line=seen.append))
        assert lines == seen == want and end is None
        assert any("cut off" in h for h in planner.history) is (not text.endswith("\n"))
    assert json.dumps(planner.history)
