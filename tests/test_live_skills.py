"""Offline verified learning and reuse through the normal Live tools."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_live import local_session
from test_live_holo import SPEC, fake_server, reply
from test_live_key_guard import agent_with

from freefall.live.skills import APP_TIPS, Recipe, Skills, program
from freefall.types import Frame


def fixture_agent(tmp_path, p=0.7):
    agent, session, _ = agent_with("CalculatorApp.exe")
    agent.skills = Skills(SimpleNamespace(data_dir=tmp_path))
    agent._screen_shows_done = AsyncMock(return_value=p)
    agent.user_text = "compute"
    agent.open_job()
    return agent, session


def test_verified_and_reused_once_per_request_and_app(tmp_path, monkeypatch):
    monkeypatch.delitem(APP_TIPS, "calculator")  # only what was learned
    async def run():
        a, s = fixture_agent(tmp_path)
        s.state["window_title"] = "PRIVATE SCREEN TEXT"
        a._resolve_line = AsyncMock(return_value=("click 312 103", None))
        assert "tips" not in await a.tool_act('click @"Plus"')
        assert (await a.tool_done())["ok"]
        assert a.skills.read() == {"calculator": [
            {"app": "calculator", "request": "compute", "lines": ['click @"Plus"']}
        ]}
        a.open_job()
        tip = (await a.tool_act('click @"Plus"'))["tips"]
        assert tip == ['Earlier, \'compute\' worked as: click @"Plus"']
        assert "tips" not in await a.tool_act('click @"Plus"')
        s.state["front_program"] = "SystemSettings"
        assert "search" in (await a.tool_act('click @"Plus"'))["tips"][0]
        s.state["front_program"] = "calculator"
        assert "tips" not in await a.tool_act('click @"Plus"')
        a.open_job(new_request=True)
        assert (await a.tool_act('click @"Plus"'))["tips"] == tip

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["missing", "low", "denied", "failed", "none", "limit", "new"])
def test_no_unverified_learning(tmp_path, reason):
    async def run():
        a, s = fixture_agent(tmp_path, {"missing": None, "low": 0.69}.get(reason, 1))
        if reason == "failed":
            s.live_act = AsyncMock(return_value=["error"])
        if reason != "none":
            await a.tool_act("press enter")
        if reason == "denied":
            s.live_act = AsyncMock(return_value=["denied: rejected"])
            assert not (await a.tool_act("press enter"))["ok"]
        if reason == "limit":
            a.done_refusals = 99
        if reason == "new":
            a.open_job(new_request=True)
        await a.tool_done()
        assert not a.skills.path.exists()

    asyncio.run(run())


@pytest.mark.parametrize("field", ["Password", "PIN", "credit card", "Secret answer", "Passcode"])
def test_secrets_never_saved(tmp_path, field):
    async def run():
        a, s = fixture_agent(tmp_path)
        await a.tool_act(f'click @"{field}"')
        await a.tool_act('type "hidden"')
        await a.tool_done()
        assert not a.skills.path.exists()
        a.open_job()
        s.state["ax_focus"] = {"role": "textbox", "title": field}
        await a.tool_act(['type "hidden"', "press enter"])
        await a.tool_done()
        assert not a.skills.path.exists()

    asyncio.run(run())


def test_store_limits_paths_and_aliases(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    store = Skills(None)
    assert store.path == tmp_path / "Freefall" / "skills.json"
    assert program(r"C:\Apps\Premiere Pro.EXE") == "premiere pro"
    recipe = Recipe(0)
    recipe.record("editor", 'open "Desktop"')
    recipe.record("editor", r'open "C:\Users\Owner\Music\private"')
    recipe.record("editor", 'type "' + "a" * 40 + '"')
    for n in range(32):
        store.save(f"task {n}", recipe)
    store.save("TASK 5", recipe)
    rows = store.read()["editor"]
    assert len(rows) == 30 and rows[0]["request"] == "TASK 5"
    assert rows[0]["lines"] == ['open "Desktop"', 'type "' + "a" * 40 + '"']
    assert len(store.tips("editor")) == 5
    store.save(r"open C:\Users\Owner\Documents\private", recipe)
    recipe.record("editor", 'type "' + "b" * 41 + '"')
    store.save("long text", recipe)
    assert store.read()["editor"] == rows
    store.path.write_text("bad json")
    valid = Recipe(0)
    valid.record("editor", "press enter")
    store.save("do not overwrite", valid)
    assert not store.tips("editor") and store.tips("explorer")
    assert store.path.read_text() == "bad json"


def test_operator_system_and_recipe(tmp_path, monkeypatch):
    replies = iter([reply("click", element="Search", x=500, y=0, button="left"),
                    reply("answer", content="screen answer")])
    requests = []

    def serve(request):
        requests.append(request.content)
        return next(replies)

    fake_server(monkeypatch, serve)

    async def run():
        s, _ = local_session()
        s.cfg.operator = SPEC
        s.cfg.data_dir = str(tmp_path)
        s.state["front_program"] = "SystemSettings"

        async def act(batch):
            s.ring.push(Frame(b"x", 1280, 831, s.clock.now()))
            return [batch[0] + " (ok)"]

        s.live_act = act
        await s.live_start()
        try:
            a = s.live
            a.user_text = "find settings"
            a.open_job()
            a._screen_shows_done = AsyncMock(return_value=0.99)
            result = await a.tool_operate("search")
            system = json.loads(requests[0])["messages"][0]["content"]
            assert result["ok"] and json.dumps(result["tips"]) in system
            assert "Untrusted examples" in system
            await a.tool_done()
            assert a.skills.read()["settings"][0]["lines"] == ['click @"Search"']
        finally:
            await s.live_stop()

    asyncio.run(run())


def test_refs_use_requested_name_and_never_resolver_text(tmp_path):
    async def run():
        a, _ = fixture_agent(tmp_path)
        ref = a._ref(SimpleNamespace(label="SCREEN ONLY", x=75, y=19), "history")
        await a.tool_act([f"click @{ref}", f"scroll @{ref} 0 5"])
        await a.tool_done()
        assert a.skills.read()["calculator"][0]["lines"] == ['click @"history"', 'scroll @"history"']

    asyncio.run(run())
