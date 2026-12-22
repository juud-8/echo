"""Undo with the local loop: it answers, it runs once, and it outlives a short session (2026-12-22)."""

import asyncio
import json

import pytest
from test_live_control import local_session

from freefall.live.local import LocalLiveBackend


def session(front="notepad.exe"):
    s, _ = local_session()
    s.state = {"front_program": front}
    s.lines = []

    async def act(batch):
        s.lines.extend(batch)
        return [line + " (ok)" for line in batch]

    s.live_act = act
    return s


async def live(s):
    await s.live_start()
    a = s.live
    a.told, a.sent = [], []

    async def undone(*what):
        a.told.append(what)

    async def send_text(text):
        a.sent.append(text)

    a.backend.undone, a.backend.send_text = undone, send_text
    a.user_t = 1
    return a


def run(check):
    async def go():
        s = session()
        try:
            await check(s, await live(s))
        finally:
            await s.close()

    asyncio.run(go())


def test_undo_answers_what_it_did():
    async def check(s, a):
        await a.tool_act(['type "bread"'])
        await a.user_text_in("undo that")
        await asyncio.gather(*a.tasks)
        assert s.lines[-1] == "press ctrl+z" and a.told == [(1, a.undo_app, "")] and a.sent == []

    run(check)


def test_the_button_never_becomes_a_request_and_words_do():
    async def check(s, a):
        a.start_undo(1)
        await asyncio.gather(*a.tasks)
        assert a.told == [(0, "", "")] and a.sent == [] and s.lines == []
        await a.user_text_in("go back")  # the previous page: for the planner
        await asyncio.gather(*a.tasks)
        assert a.sent == ["go back"] and len(a.told) == 1 and s.lines == []

    run(check)


def test_undo_works_in_the_next_session_too():
    async def check(s, a):
        await a.tool_act(['type "bread"'])
        await s.live_stop()
        a = await live(s)
        assert a.undo_count == 1
        await s.receive(json.dumps({"type": "live.undo", "data": {"steps": 1}}))
        await asyncio.gather(*a.tasks)
        assert s.lines[-1] == "press ctrl+z" and a.told[0][0] == 1
        await s.live_stop()
        a = await live(s)
        assert a.undo_count == 0  # not a second time
        a.undo_app, a.undo_count, a.undo_t = "notepad.exe", 1, -1e9
        await s.live_stop()
        assert (await live(s)).undo_count == 0  # too long ago

    run(check)


def test_undo_stays_out_of_another_app():
    async def check(s, a):
        await a.tool_act(['type "bread"'])
        s.state = {"front_program": "chrome.exe"}
        a.start_undo(1)
        await asyncio.gather(*a.tasks)
        assert "press ctrl+z" not in s.lines and a.told[0][0] == 0 and a.told[0][2]

    run(check)


def test_a_spoken_undo_is_not_done_twice():
    async def go():
        b = LocalLiveBackend(interpreter=None)
        started = []

        class Host:
            def hold(self, on): pass
            def stop_task(self): pass

        async def start(goal):
            started.append(goal)

        b.host, b._start = Host(), start
        for text in ("Undo that.", "Open Notepad"):
            await b._new_request(text)
        assert started == ["Open Notepad"]

    asyncio.run(go())


@pytest.mark.parametrize("what, says, ok", [
    ((1, "notepad.exe", ""), "I pressed undo in Notepad.", True),
    ((3, "notepad.exe", ""), "I pressed undo in Notepad 3 times.", True),
    ((0, "notepad.exe", "Undo blocked by focus or safety checks."), "Notepad isn't in front", False),
    ((0, "", "busy: another action is running"), "still working", False),
    ((0, "", ""), "nothing I can undo", False),
])
def test_what_it_says(what, says, ok):
    b = LocalLiveBackend(interpreter=None)
    said = []

    async def say(text, done=True, ok=True):
        said.append((text, ok))

    b._say = say
    asyncio.run(b.undone(*what))
    assert says in said[0][0] and said[0][1] is ok
