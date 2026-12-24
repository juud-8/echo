"""Which model plans: the mode decides, a hard or stuck request gets a stronger one, and Private is private (2026-12-23)."""

import asyncio
import json
import os
import threading

import pytest

from freefall import activity, modes, router, spending
from freefall.config import Config
from freefall.live import owl_plan
from freefall.providers import get_provider
from freefall.providers.anthropic import build_payload
from freefall.providers.base import Message, ProviderError, plain_failure

HAIKU, SONNET = "anthropic:claude-haiku-5-5", "anthropic:claude-sonnet-5-6"


@pytest.fixture
def mode(tmp_path, monkeypatch):
    for k in ("ECHO_PLAN_MODEL", "ECHO_LOCAL_ONLY", "ECHO_MODE", "ECHO_PLAN_CLOUD_OWN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "always")
    monkeypatch.setenv("ECHO_PLAN_THINKING", "low")
    monkeypatch.setenv("FREEFALL_ANTHROPIC_THINKING", "low")
    for k in ("ECHO_AUTO_TIDY", "ECHO_READ_ONLY", "ECHO_HEADLESS_ONLY"):
        monkeypatch.setenv(k, "0")
    monkeypatch.setenv("ECHO_MODE_DIR", str(tmp_path / "mode"))
    monkeypatch.setenv("ECHO_ACTIVITY_DIR", str(tmp_path / "activity"))
    return modes.ModeStore(tmp_path / "mode").set_mode


def spec(goal="open my mail", provider=HAIKU, **kw):
    return router.choose(goal, Config(provider=provider), **kw).spec


# --- which model ------------------------------------------------------------------

def test_the_mode_the_request_and_getting_stuck_decide(mode):
    mode("balanced")
    assert spec() == HAIKU and spec(stuck=1) == HAIKU and spec(stuck=2) == SONNET
    assert spec("Debug the build of my project") == SONNET and spec(strong=True) == SONNET
    mode("careful")
    assert spec() == SONNET
    mode("budget")
    assert spec(stuck=50) == HAIKU and spec(strong=True) == HAIKU


def test_it_never_goes_down_and_never_to_another_company(mode, monkeypatch):
    mode("careful")
    assert spec(provider="anthropic:claude-opus-5-6") == "anthropic:claude-opus-5-6"
    assert spec(provider="openai:gpt-6-luna", stuck=9) == "openai:gpt-6-luna"
    assert spec(provider="llamacpp:holo", stuck=9) == "llamacpp:holo"
    monkeypatch.setenv("ECHO_PLAN_MODEL", HAIKU)  # picked for planning, by hand
    assert spec(stuck=9) == HAIKU


def test_near_the_daily_limit_nothing_dearer_starts(mode, tmp_path):
    mode("careful")
    spending.set_limit(1.0, tmp_path / "activity")
    assert spec() == SONNET
    spending.record(HAIKU, 0.9)
    assert spec() == HAIKU
    (tmp_path / "activity" / "limit.json").write_text("{", encoding="utf-8")
    assert spec() == HAIKU


def test_plain_freefall_keeps_the_model_it_was_given(mode, monkeypatch):
    mode("careful")
    monkeypatch.delenv("ECHO_MODE_DIR")
    assert spec(stuck=9) == HAIKU


# --- Private ----------------------------------------------------------------------

@pytest.mark.parametrize("cloud", [HAIKU, "openai:gpt-6-luna", "chatgpt:"])
def test_private_sends_nothing_to_a_cloud_model(mode, monkeypatch, cloud):
    sent = []
    provider = get_provider(cloud, Config())
    inner = provider.stream
    mode("private")
    assert router.choose("anything", Config(provider=cloud)).tier == "blocked"

    async def ask(p):
        async for chunk in p.stream([Message("user", "hi")]):
            sent.append(chunk)

    for p in (provider, get_provider(cloud, Config())):  # made before the switch, and after it
        with pytest.raises(spending.PrivateMode) as e:
            asyncio.run(ask(p))
        said, again = plain_failure(e.value, cloud)
        assert "Private mode" in said and not again
    assert sent == [] and inner is not None


@pytest.mark.parametrize("line, named, asks", [
    ("click 400 300", False, True), ("double 400 300", False, True), ("drag 10 10 400 300", False, True),
    ("click 400 300", True, False), ("scroll 400 300 0 3", False, False), ("move 400 300", False, False),
])
def test_the_gate_asks_where_it_cannot_look_in_private(mode, monkeypatch, line, named, asks):
    """Its question about the screen went to a cloud model in Private mode too. It now answers from the words, and asks where they say nothing."""
    from freefall.commands import parse_line
    from freefall.decide import get_decider
    from freefall.safety.gate import SafetyGate

    asked = []

    class Net:
        async def post(self, *a, **k):
            asked.append(a)
            raise AssertionError("sent")

    monkeypatch.setenv("OPENAI_API_KEY", "not-a-key")
    decider = get_decider("openai:gpt-6-luna", Config())
    gate = SafetyGate(decider)
    targets = [{"role": "button", "name": "Bold", "x": 400, "y": 300}] if named else []

    def verdict():
        return asyncio.run(gate.assess(parse_line(line), None, "Task: open my notes", targets=targets)).action

    import freefall.decide.openai_decisions as od

    before, od.client = od.client, lambda *_: Net()
    try:
        mode("private")
        assert (verdict() == "confirm") is asks and asked == []
        mode("balanced")
        verdict()
        assert asked or line.startswith(("scroll", "move"))
    finally:
        od.client = before


def test_private_leaves_the_users_own_server_alone(mode):
    mode("private")
    p = get_provider("fake:", Config())

    async def ask():
        return [c async for c in p.stream([Message("user", "hi")])]

    asyncio.run(ask())
    assert router.choose("x", Config(provider="llamacpp:holo")).spec == "llamacpp:holo"


def test_a_mode_picked_in_the_menu_reaches_a_brain_that_runs(mode):
    """2026-12-23: the menu and the typed command only wrote the file, so nothing changed until Echo started again."""
    mode("private")
    modes.follow()
    assert os.environ["ECHO_PLAN_CLOUD"] == "never" and os.environ["ECHO_MODE"] == "private"
    mode("careful")
    modes.follow()  # leaving Private left the cloud planner off
    assert os.environ["ECHO_PLAN_CLOUD"] == "always" and os.environ["ECHO_PLAN_THINKING"] == "medium"
    assert not modes.private()


def test_leaving_private_keeps_the_users_own_choice_about_the_cloud(mode, monkeypatch):
    monkeypatch.setenv("ECHO_PLAN_CLOUD", "auto")
    mode("private")
    modes.follow()
    mode("balanced")
    modes.follow()
    assert os.environ["ECHO_PLAN_CLOUD"] == "auto"


# --- what is sent -----------------------------------------------------------------

@pytest.mark.parametrize("model", ["claude-sonnet-5-6", "claude-sonnet-5-5", "claude-opus-5-6", "claude-opus-5-5"])
def test_the_stronger_models_are_never_told_not_to_think(model):
    """They answer "thinking": disabled with an error 400."""
    for how, effort in (("off", "low"), ("adaptive_fast", "low"), ("low", "low"), ("medium", "medium"), ("high", "high")):
        sent = build_payload(model, [Message("user", "hi")], [], 1000, thinking=how)
        assert sent["thinking"] == {"type": "adaptive"} and sent["output_config"] == {"effort": effort}
        assert sent["max_tokens"] > 1000


# --- the activity list --------------------------------------------------------------

def test_the_list_says_which_models_did_it(mode, tmp_path):
    log = activity.Activity(tmp_path / "activity")
    log.begin("fix my spreadsheet", "pc")
    for m in (HAIKU, HAIKU, SONNET):
        spending.record(m, 0.001, tokens_in=9, tokens_out=9)
    assert log.end(True, "Done.")["models"] == ["Haiku 5.5", "Sonnet 5.6"]
    os.environ["ECHO_SPENDING_JOB"] = "job1"
    try:
        spending.record(SONNET, 0.001, tokens_in=9, tokens_out=9)
    finally:
        del os.environ["ECHO_SPENDING_JOB"]
    assert log.add("a job", "schedule", True, "Done.", job="job1", began=1.0)["models"] == ["Sonnet 5.6"]


# --- the planner's lines ------------------------------------------------------------

@pytest.mark.parametrize("line", [
    'paint.draw "rocket"',
    'paint.draw \'{"ops":[{"op":"line","x1":0.1,"y1":0.2,"x2":0.5,"y2":0.6,"color":"#ff0000"},{"op":"circle","x":0.5,"y":0.5,"r":0.2}]}\'',
])
def test_a_drawing_is_not_dropped(line):
    """2026-12-23: LINE did not know paint.draw, so every drawing the planner wrote was thrown away."""
    from freefall.live.paint_canvas import parse_draw_line

    assert owl_plan.parse(line) == ([line], None, "") and parse_draw_line(line)
    assert owl_plan.parse(f'open "Paint"\n{line}\ndone "drawn"') == (['open "Paint"', line], "done", "drawn")


def _loop(monkeypatch, tmp_path, goal, *replies):
    """The real planner loop with a scripted planner. Which model was asked at each look."""
    from test_live_minicpm import mock_agent

    asked = []

    class Cloud:
        vendor, base_url = "anthropic", "http://x"

        def __init__(self, name):
            self.name = name

        async def stream(self, messages, *, images=(), max_tokens=0, thinking=None):
            asked.append(self.name)
            yield replies[min(len(asked), len(replies)) - 1]

    monkeypatch.setattr("freefall.providers.get_provider", lambda name, cfg=None: Cloud(name))
    agent = mock_agent(lambda req: pytest.fail("the local planner was asked"))
    agent.s.cfg = Config(provider=HAIKU)
    monkeypatch.setenv("ECHO_STREAM_EXEC", "0")
    return asyncio.run(agent.tool_operate(goal)), asked


def test_the_loop_asks_the_stronger_model_once_it_is_stuck(mode, monkeypatch, tmp_path):
    mode("balanced")
    out, asked = _loop(monkeypatch, tmp_path, "save it", 'click @"Nowhere"')
    assert asked[0] == HAIKU and SONNET in asked
    assert asked[asked.index(SONNET):] == [SONNET] * (len(asked) - asked.index(SONNET))  # and stays there


def test_the_loop_starts_careful_work_with_the_stronger_model(mode, monkeypatch, tmp_path):
    mode("careful")
    _, asked = _loop(monkeypatch, tmp_path, "save it", 'done "saved"')
    assert set(asked) == {SONNET}


def test_when_the_stronger_model_wont_answer_the_usual_one_goes_on(mode, monkeypatch):
    mode("careful")
    from test_live_minicpm import mock_agent

    asked = []

    class Cloud:
        vendor, base_url = "anthropic", "http://x"

        def __init__(self, name):
            self.name = name

        async def stream(self, messages, *, images=(), max_tokens=0, thinking=None):
            asked.append(self.name)
            if self.name == SONNET:
                raise ProviderError("anthropic 404: model not found", status=404)
            yield 'done "saved"'

    monkeypatch.setattr("freefall.providers.get_provider", lambda name, cfg=None: Cloud(name))
    monkeypatch.setenv("ECHO_STREAM_EXEC", "0")
    agent = mock_agent(lambda req: pytest.fail("the local planner was asked"))
    agent.s.cfg = Config(provider=HAIKU)
    out = asyncio.run(agent.tool_operate("save it"))
    assert asked == [SONNET, HAIKU] and out["ok"], out


def test_private_says_so_instead_of_planning(mode, monkeypatch, tmp_path):
    mode("private")
    out, asked = _loop(monkeypatch, tmp_path, "save it", 'done "saved"')
    assert asked == [] and not out["ok"] and "Private mode" in out["summary"]


def test_the_worker_in_the_background_follows_the_mode(mode, monkeypatch):
    from freefall import background

    asked = []

    class Cloud:
        def __init__(self, name):
            self.name = name

        async def stream(self, messages, *, max_tokens=0, thinking=None):
            asked.append(self.name)
            yield 'fail "no"'

    monkeypatch.setattr("freefall.providers.get_provider", lambda name, cfg=None: Cloud(name))
    monkeypatch.setattr("freefall.config.load_config", lambda *a, **k: Config(provider=HAIKU))

    def run():
        said, lines = [], iter([json.dumps({"text": "Tidy my desktop"})])

        def read():
            for ln in lines:
                return ln
            threading.Event().wait()  # never "": that means the bridge is gone, and ends this whole process

        asyncio.run(background.serve(read, said.append))
        return said[-1]

    mode("careful")
    assert run()["state"] == "failed" and asked == [SONNET]
    mode("private")
    end = run()
    assert end["state"] == "failed" and "Private mode" in end["text"] and asked == [SONNET]
