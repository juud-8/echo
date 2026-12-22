"""Undo with the local loop: it answers, it runs once, and it outlives a short session (2026-12-22)."""

import asyncio
import json

import pytest
from test_live_control import local_session

from freefall.live.agent import edit_line
from freefall.live.base import LiveEvent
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
    ((0, "notepad.exe", "stopped early"), "undo was cut short", False),
    ((1, "notepad.exe", "stopped early"), "I pressed undo in Notepad, then had to stop.", True),
])
def test_what_it_says(what, says, ok):
    b = LocalLiveBackend(interpreter=None)
    said = []

    async def say(text, done=True, ok=True):
        said.append((text, ok))

    b._say = say
    asyncio.run(b.undone(*what))
    assert says in said[0][0] and said[0][1] is ok


@pytest.mark.parametrize("what", ["breaks", "is stopped"])
def test_an_undo_that_ends_badly_still_answers(what):
    """An undo that broke or was cancelled ended without a word, and the phone showed it as done."""
    async def check(s, a):
        await a.tool_act(['type "bread"'])

        async def act(batch):
            if what == "breaks":
                raise RuntimeError("no answer from the driver")
            raise asyncio.CancelledError

        s.live_act = act
        a.start_undo(1)
        await asyncio.gather(*a.tasks, return_exceptions=True)
        assert len(a.told) == 1 and a.told[0][0] == 0 and a.told[0][2]

    run(check)


def test_an_undo_with_edits_left_answers_in_a_fresh_session():
    """2026-12-22, with Claude planning: two edits (the path of the file, then the word), so one was left
    after the undo. The new session had no request yet to compare it with: the answer broke and was lost."""
    async def go():
        s = session()
        said = []
        real = s.emit

        async def emit(kind, **data):
            if kind == "live.transcript":
                said.append((data["text"], data.get("undo")))
            await real(kind, **data)

        try:
            await s.live_start()
            await s.live.tool_act(['type "groceries.txt"', 'type "bread"'])
            await s.live_stop()
            await s.live_start()  # as it is: no request in it
            s.emit = emit
            s.live.backend.undone = LocalLiveBackend.undone.__get__(s.live.backend)

            async def say(text, done=True, ok=True):
                await s.live._on_event(LiveEvent("transcript_out", text=text, final=True, ok=ok))

            s.live.backend._say = say
            s.live.start_undo(1)
            await asyncio.gather(*s.live.tasks)
            assert said == [("I pressed undo in Notepad.", 1)] and s.lines[-1] == "press ctrl+z"
        finally:
            await s.close()

    asyncio.run(go())


@pytest.mark.parametrize("line, edit", [
    ('type "bread"', True), ('type "C: is full"', True), ("press ctrl+v", True), ("press ctrl+s", False),
    ('type "%USERPROFILE%\\Documents\\groceries.txt"', False), ('type "C:\\Users\\me\\a.txt"', False),
    ('type "\\\\server\\share\\a.txt"', False),
])
def test_a_path_for_a_file_dialog_is_no_edit(line, edit):
    """It goes into an Open or Save box. Counted as an edit, undo would take back an older change of the user's."""
    assert edit_line(line) is edit
