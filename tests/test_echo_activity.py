"""Echo's activity list, what requests cost, and the daily limit."""

import asyncio
import functools
import json
import time

import httpx
import pytest

from freefall import activity, spending
from freefall.config import Config
from freefall.live.base import Usage
from freefall.providers import _http, get_provider
from freefall.providers.base import Message, plain_failure


def run(f):
    @functools.wraps(f)
    def test(*a, **k):
        return asyncio.run(f(*a, **k))
    return test


HAIKU = "anthropic:claude-haiku-5-5"


@pytest.fixture
def kept(tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_ACTIVITY_DIR", str(tmp_path / "activity"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    return tmp_path / "activity"


def sse(*events):
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events)


CLAUDE = sse(
    {"type": "message_start", "message": {"usage": {"input_tokens": 1000, "cache_read_input_tokens": 9000, "cache_creation_input_tokens": 0}}},
    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "say Hello there\n"}},
    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "done\n"}},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 200}},
    {"type": "message_stop"},
)


def claude(monkeypatch, body=CLAUDE, status=200):
    calls = []

    def answer(request):
        calls.append(request)
        return httpx.Response(status, text=body, headers={"content-type": "text/event-stream"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(_http, "client", lambda *_a, **_k: client)
    return calls


async def ask(provider, stop_after=None):
    out = []
    stream = provider.stream([Message("user", "hello " * 50)])
    async for chunk in stream:
        out.append(chunk)
        if stop_after and len(out) >= stop_after:
            break
    await stream.aclose()
    return "".join(out)


# ---------------------------------------------------------------- prices

def test_what_a_call_costs():
    # 1,000 new, 9,000 from the cache, 200 written by Claude Haiku 5.5.
    assert spending.cost(HAIKU, 1000, 200, cached=9000) == pytest.approx((1000 * 0.10 + 200 * 0.50 + 9000 * 0.01) / 1e6)
    # The others count cached tokens inside the prompt.
    assert spending.cost("openai:gpt-6-luna", 10_000, 0, cached=9000) == pytest.approx((1000 * 0.10 + 9000 * 0.01) / 1e6)
    # A prompt of more than 100,000 tokens, cached ones included, costs five times as much.
    assert spending.cost(HAIKU, 1000, 0, cached=100_000) == pytest.approx((1000 * 0.50 + 100_000 * 0.05) / 1e6)


def test_deepseek_is_half_price_outside_its_busy_hours():
    busy, quiet, weekend = 1797904800, 1797940800, 1797645600  # Tue 22 Dec 2026 02:00 and 12:00 UTC, Sat 19 Dec 02:00
    assert [time.strftime("%a %H", time.gmtime(t)) for t in (busy, quiet, weekend)] == ["Tue 02", "Tue 12", "Sat 02"]
    full = spending.cost("deepseek:deepseek-flash", 1_000_000, 0, now=busy)
    assert full == pytest.approx(0.30)
    assert spending.cost("deepseek:deepseek-flash", 1_000_000, 0, now=quiet) == pytest.approx(0.15)
    assert spending.cost("deepseek:deepseek-flash", 1_000_000, 0, now=weekend) == pytest.approx(0.15)


def test_local_models_are_free_and_unknown_ones_are_not_called_free():
    assert spending.cost("llamacpp:qwen", 10_000, 10_000) == 0
    assert spending.cost("openrouter:someone/new-model", 10_000, 10_000) is None


# ---------------------------------------------------------------- counting

@run
async def test_a_call_is_counted(kept, monkeypatch):
    claude(monkeypatch)
    p = get_provider(HAIKU, Config())
    assert await ask(p) == "say Hello there\ndone\n"
    usd, calls, unknown = spending.spent()
    assert (calls, unknown) == (1, 0)
    assert usd == pytest.approx((1000 * 0.10 + 200 * 0.50 + 9000 * 0.01) / 1e6)
    written = "".join(f.read_text() for f in kept.glob("*"))
    assert "hello" not in written.lower() and "test-key" not in written  # numbers only


@run
async def test_a_call_that_is_cut_off_is_counted_too(kept, monkeypatch):
    claude(monkeypatch)
    p = get_provider(HAIKU, Config())
    await ask(p, stop_after=1)
    usd, calls, _ = spending.spent()
    assert calls == 1 and usd > (1000 * 0.10 + 9000 * 0.01) / 1e6


@run
async def test_an_error_reply_costs_nothing(kept, monkeypatch):
    claude(monkeypatch, "{}", 500)
    with pytest.raises(Exception, match="HTTP 500"):
        await ask(get_provider(HAIKU, Config()))
    assert spending.spent()[1] == 0


@run
async def test_nothing_is_written_without_echo(tmp_path, monkeypatch):
    monkeypatch.delenv("ECHO_ACTIVITY_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    claude(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    await ask(get_provider(HAIKU, Config()))
    assert spending.spent() == (0.0, 0, 0) and not list(tmp_path.iterdir())


def test_the_planner_still_sees_how_to_ask_for_less_thinking(kept):
    import inspect

    assert "thinking" in inspect.signature(get_provider(HAIKU, Config()).stream).parameters


# ---------------------------------------------------------------- the limit

@run
async def test_the_limit_stops_the_next_call_and_says_why(kept, monkeypatch):
    calls = claude(monkeypatch)
    p = get_provider(HAIKU, Config())
    spending.set_limit(0.0001, kept)
    await ask(p)  # nothing spent yet
    with pytest.raises(spending.LimitReached) as stopped:
        await ask(p)
    assert len(calls) == 1  # the second one never left this PC
    why, again = plain_failure(stopped.value, HAIKU)
    assert "daily limit" in why and "Activity" in why and not again and len(why) <= 200
    spending.set_limit(1.0, kept)
    await ask(p)
    spending.set_limit(None, kept)
    await ask(p)
    assert len(calls) == 3


@run
async def test_the_limit_starts_over_the_next_day(kept, monkeypatch):
    claude(monkeypatch)
    spending.set_limit(0.0001, kept)
    kept.joinpath(f"spending-{time.strftime('%Y-%m-%d', time.localtime(time.time() - 86400))}.jsonl").write_text(
        json.dumps({"t": time.time() - 86400, "model": HAIKU, "usd": 5.0}) + "\n")
    await ask(get_provider(HAIKU, Config()))


@run
async def test_a_model_without_a_known_price_is_not_used_under_a_limit(kept, monkeypatch):
    calls = claude(monkeypatch)
    p = get_provider("anthropic:claude-new-9", Config())
    await ask(p)  # no limit: counted as unknown
    assert spending.spent() == (0.0, 1, 1)
    spending.set_limit(1.0, kept)
    with pytest.raises(spending.LimitReached, match="claude-new-9") as stopped:
        await ask(p)
    assert len(calls) == 1 and len(str(stopped.value)) <= 200


@run
async def test_a_broken_limit_file_does_not_mean_no_limit(kept, monkeypatch):
    calls = claude(monkeypatch)
    kept.mkdir()
    (kept / "limit.json").write_text("{")
    with pytest.raises(spending.LimitReached):
        await ask(get_provider(HAIKU, Config()))
    assert not calls


def test_a_local_model_works_past_the_limit(kept):
    spending.set_limit(0.01, kept)
    spending.record(HAIKU, 1.0)
    spending.check("llamacpp:qwen")
    with pytest.raises(spending.LimitReached):
        spending.check(HAIKU)


def test_safety_questions_are_counted_but_never_held_back(kept):
    spending.set_limit(0.01, kept)
    spending.record(HAIKU, 1.0)
    spending.decision("openai:gpt-6-luna", {"usage": {"input_tokens": 1_000_000}}, "", 0)
    assert spending.spent()[0] == pytest.approx(1.10)


def test_a_cloud_live_session_stops_at_the_limit(kept):
    spending.set_limit(0.50, kept)
    spending.live("gemini-live-1", Usage(in_audio=100_000))
    with pytest.raises(spending.LimitReached):
        spending.live("gemini-live-1", Usage(in_audio=100_000))
    spending.live("owl", Usage(in_text=10**9))  # on this PC


# ---------------------------------------------------------------- the list

def test_a_finished_request_has_its_time_and_cost_and_survives_a_restart(tmp_path):
    log = activity.Activity(tmp_path)
    log.begin("open my calendar", "pc")
    (tmp_path / f"spending-{time.strftime('%Y-%m-%d')}.jsonl").write_text(json.dumps({"t": time.time(), "model": HAIKU, "usd": 0.002}) + "\n")
    log.end(True, "Your calendar is open.")
    log.begin("open the door", "phone")
    log.end(False, "I can't do that.")
    rows = activity.Activity(tmp_path).rows()
    assert [(r["text"], r["ok"], r["by"]) for r in rows] == [("open the door", False, "phone"), ("open my calendar", True, "pc")]
    assert rows[1]["usd"] == pytest.approx(0.002) and rows[1]["secs"] >= 0


@pytest.mark.parametrize("text,gone", [
    ("log in with password hunter2 please", "hunter2"),
    ("my PIN is 4821, unlock it", "4821"),
    ('type "correct horse" in the password field', "correct horse"),
    ("password: Tr0ub4dor&3", "Tr0ub4dor"),
    ("use the key sk-ant-abcdefghijklmnopqrstuvwx", "abcdefghijkl"),
    ("pay with 4111 1111 1111 1111", "1111 1111"),
    ("the passcode to use is swordfish", "swordfish"),
    ("set my password to opensesame", "opensesame"),
    ("the wifi code is k7f9x2", "k7f9x2"),
    ("password=letmein", "letmein"),
])
def test_passwords_are_never_written(tmp_path, text, gone):
    log = activity.Activity(tmp_path)
    log.begin(text, "pc")
    log.end(True, "Done: " + text)
    assert gone not in (tmp_path / "activity.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("text", [
    "open my password manager", "reset the password for the bank site", "pin this tab", "write \"hello\" in Notepad",
    "what is a token?", "open the pinned note from Anna's folder",
    "my password is wrong, open the reset page", "add a password to log in to the shop",
])
def test_ordinary_requests_stay_readable(text):
    assert activity.clean(text) == text


def test_one_request_is_one_row(tmp_path):
    log = activity.Activity(tmp_path)
    log.begin("open notepad", "pc")
    log.begin("open notepad", "voice")  # the brain says back what was typed
    log.end(True, "Done.")
    assert log.end(True, "Done.") is None
    log.begin("nice weather", "voice")
    log.drop()  # overheard
    log.begin("write a letter", "voice")
    log.begin("no, a postcard", "voice")
    log.end(True)
    assert [(r["text"], r["ok"]) for r in log.rows()] == [("no, a postcard", True), ("write a letter", None), ("open notepad", True)]


def test_clear_keeps_only_todays_sum(tmp_path):
    log = activity.Activity(tmp_path)
    log.begin("a", "pc")
    log.end(True)
    old, new = tmp_path / "spending-2026-01-01.jsonl", tmp_path / f"spending-{time.strftime('%Y-%m-%d')}.jsonl"
    old.write_text("{}\n")
    new.write_text(json.dumps({"t": time.time(), "model": HAIKU, "usd": 0.5}) + "\n")
    log.clear()
    assert log.rows() == [] and not old.exists() and spending.spent(d=tmp_path)[0] == 0.5


def test_the_list_does_not_grow_without_end(tmp_path, monkeypatch):
    monkeypatch.setattr(activity, "KEEP", 5)
    log = activity.Activity(tmp_path)
    for i in range(60):
        log.begin(f"request {i} " + "x" * 200, "pc")
        log.end(True)
    assert log.rows(1)[0]["text"].startswith("request 59") and (tmp_path / "activity.jsonl").stat().st_size < 8000
