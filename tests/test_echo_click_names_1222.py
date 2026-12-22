"""Echo: "click Export" with Export on screen needs no planner."""

import asyncio
from types import SimpleNamespace

import pytest

from freefall import instant
from freefall.live.local import LocalLiveBackend


@pytest.mark.parametrize("said,names", [
    ("click Export", ["Export"]),
    ("Click on the Save As button.", ["Save As"]),
    ("click File, then Save As", ["File", "Save As"]),
    ("File > Export > PNG", ["File", "Export", "PNG"]),
    ("click file and then click export please", ["file", "export"]),
    ("pulsa Exportar", ["Exportar"]),
    ("haz clic en el bot\u00f3n Guardar", ["Guardar"]),
    ("what does Export do", None),
    ("write a long story about a cat that lives in Madrid", None),
    ("click the third result that talks about the cheapest flight", None),
])
def test_names(said, names):
    assert instant.click_names(said) == names


def test_same_name():
    assert instant.same_name("Save As...\tCtrl+Shift+S", "save as") and instant.same_name("&File", "file")
    assert not instant.same_name("Export As...", "export") and not instant.same_name("", "")


def _lines(goal, *cands):
    async def query():
        return [dict(role="menuitem", title=t, x=i, y=i) for i, t in enumerate(cands)]
    live = SimpleNamespace(host=SimpleNamespace(resolver=SimpleNamespace(ax_query=query)))
    return asyncio.run(LocalLiveBackend._named_clicks(live, goal))


def test_only_an_exact_name_that_is_there_once():
    assert _lines("click save as", "Save", "Save As...") == ['click @"Save As..."']
    assert _lines("click file, then export", "File", "Edit") == ['click @"File"', 'click @"export"']
    assert _lines("click export", "File", "Edit") is None
    assert _lines("click save", "Save", "Save") is None


def test_a_path_in_a_save_box_replaces_what_is_there():
    from freefall.live import owl_plan
    lines, _, _ = owl_plan.parse('press alt+n\ntype "%USERPROFILE%\\\\Documents\\\\a.txt"\nclick @"Save"')
    assert lines[:2] == ["press alt+n", "press ctrl+a"] and lines[2].startswith('type "%USERPROFILE%')
    assert owl_plan.parse('press alt+n\ntype "hello"')[0] == ["press alt+n", 'type "hello"']


def test_a_warning_still_on_screen_gets_more_tries_than_a_plain_miss():
    from freefall.live import local

    def tries(result):
        async def go():
            live = local.LocalLiveBackend("owl", stt=None, tts=None)
            live._goal, live._busy, calls, said = "save it", True, [], []

            async def call(name, args):
                calls.append(name)

            async def say(text, done=True, ok=True):
                said.append(text)

            live._call, live._say = call, say
            for i in range(6):
                live._phase[f"c{i}"] = "done"
                await live.send_tool_result(f"c{i}", "done", result)
                if said:
                    break
            return len(calls)
        return asyncio.run(go())

    assert tries({"ok": False, "error": "x"}) == local.RETRIES
    assert tries({"ok": False, "error": "x", "popup": True}) == local.POPUP_RETRIES
