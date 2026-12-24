"""Echo: windows by name on every screen (live/winctl.py), and the requests that need no planner.

A made-up desktop only: no test here lists, moves or closes a real window.
"""

import asyncio
import dataclasses
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from freefall import instant
from freefall.early_start import adaptive_end_ms
from freefall.live import owl_plan, winctl
from freefall.live.local import LocalLiveBackend
from freefall.live.pending import InstantPlan
from freefall.live.winctl import Win
from freefall.types import ToolSpec

SCREENS = [0, -1920]  # the main one, and one to its left


def desk_windows():
    return [
        Win(1, "WordPress - Google Chrome", "Google Chrome", "chrome", screen=2, front=True),
        Win(2, "Untitled - Notepad", "Notepad", "notepad", screen=2),
        Win(3, "todo.txt - Notepad", "Notepad", "notepad", screen=1),
        Win(4, "How to use Notepad - Google Chrome", "Google Chrome", "chrome", screen=2),
        Win(5, "* 00_Pawn_proofs - BambuStudio", "Bambu Studio", "bambu-studio", screen=2, minimized=True),
        Win(6, "3d Prints - File Explorer", "File Explorer", "explorer", screen=2),
        Win(7, "Admin: build", "Terminal", "windowsterminal", screen=1),
    ]


class Desk:
    def __init__(self, wins=None, stubborn=(), lefts=SCREENS):
        self.wins, self.stubborn, self.lefts, self.did = list(desk_windows() if wins is None else wins), set(stubborn), lefts, []

    def windows(self):
        return list(self.wins)

    def screens(self):
        return list(self.lefts)

    def alive(self, h):
        return any(w.hwnd == h for w in self.wins)

    def asking(self, h):
        return h in self.stubborn and ("close", h) in self.did

    def close(self, h):
        self.did.append(("close", h))
        if h not in self.stubborn:
            self.wins = [w for w in self.wins if w.hwnd != h]
        return True

    def _set(self, op, h, **kw):
        self.did.append((op, h))
        self.wins = [dataclasses.replace(w, **kw) if w.hwnd == h else w for w in self.wins]
        return True

    def focus(self, h):
        self.wins = [dataclasses.replace(w, front=False) for w in self.wins]
        return self._set("focus", h, front=True, minimized=False)

    def minimize(self, h):
        return self._set("minimize", h, minimized=True)

    def maximize(self, h):
        return self._set("maximize", h)

    def restore(self, h):
        return self._set("restore", h, minimized=False)

    def move(self, h, to):
        return self._set("move", h, screen=to)


def said(text, wins=None, lefts=SCREENS):
    return winctl.match(text, desk_windows() if wins is None else wins, lefts)


def closed_by(text):
    """The windows a spoken close request would close."""
    plan = said(text)
    assert plan is not None and len(plan.lines) == 1, (text, plan)
    return sorted(w.hwnd for w in winctl.pick(winctl.parse_line(plan.lines[0]), desk_windows()))


@pytest.mark.parametrize("text, hwnds", [
    # The user's own requests of 2026-12-23, all of which failed.
    ("Close the notepad windows", [2, 3]),
    ("Close the notepad windows on the second screen.", [2]),
    ("go to second screen and close the text editors", [2]),
    ("Echo, close Notepad", [2, 3]),
    ("Can you close all the Notepad windows for me?".rstrip("?"), [2, 3]),
    ("close notepad on my main monitor", [3]),
    ("close notepad on the left screen", [2]),
    ("close bamboo studio", [5]),
    ("close notepad and bambu studio", [2, 3, 5]),
    ("close this window", [1]),
    ("close the 3d prints folder", [6]),
    ("close the todo window", [3]),
    ("close everything except chrome", [2, 3, 5, 6, 7]),
])
def test_close_finds_the_windows_that_were_meant(text, hwnds):
    assert closed_by(text) == hwnds


def test_a_browser_is_never_closed_for_the_page_it_shows():
    assert 4 not in closed_by("close notepad")
    only_chrome = [w for w in desk_windows() if w.exe == "chrome"]
    assert said("close notepad", only_chrome) == winctl.Plan(say="No Notepad window is open.")


@pytest.mark.parametrize("text", [
    "close the deal", "close the tab", "close one of them", "close it", "switch to dark mode", "go to gmail", "hide the taskbar",
    "exit full screen", "close the door", "how do I close Notepad?", "close notepad then open chrome", "minimize everything",
    "close everything except the invoice", "move the file to the second screen", "Open Notepad", "",
    "close the file", "close the pawn", "close the page", "go to settings", "close the settings", "go to photos",
])
def test_anything_unclear_is_left_to_the_planner(text):
    assert said(text) is None


@pytest.mark.parametrize("text, line", [
    ("switch to chrome", 'window.focus "chrome"'),
    ("bring up Bambu Studio", 'window.focus "bambu studio"'),
    ("go to chrome", 'window.focus "chrome"'),
    ("minimize chrome", 'window.minimize "chrome"'),
    ("maximise notepad", 'window.maximize "notepad"'),
    ("move this to the other screen", "window.move this to 1"),
    ("move notepad to the second screen", 'window.move "notepad" to 2 one'),
    ("switch to calculator", 'open "Calculator"'),  # not running: start it
])
def test_show_size_and_move(text, line):
    assert said(text).lines == (line,)


def test_settings_are_a_window_only_while_that_window_is_open():
    wins = [*desk_windows(), Win(8, "Settings", "Settings", "systemsettings", screen=1)]
    assert said("close the settings", wins).lines == ('window.close "settings"',)


def test_what_is_not_there_is_said_plainly():
    assert said("close calculator").say == "No Calculator window is open."
    assert said("close the text editors on the third screen").say == "I only see 2 screens."
    assert said("close bambu studio on the main screen").say == (
        "There is no Bambu Studio window on your main screen. I see Bambu Studio on your second screen.")


def test_close_reports_what_happened_and_never_answers_a_save_question(monkeypatch):
    monkeypatch.setattr(winctl, "CLOSE_WAIT_S", 0.2)
    desk = Desk(stubborn={3})
    cmd = winctl.parse_line('window.close "Notepad"')
    ok, msg = winctl.run(cmd, winctl.pick(cmd, desk.windows()), desk)
    assert not ok and msg == "Closed Notepad. Notepad is asking something first, probably whether to save. That is yours to answer."
    assert desk.did == [("close", 2), ("close", 3), ("focus", 3)]  # shown to the user, nothing pressed
    desk = Desk()
    assert winctl.run(cmd, winctl.pick(cmd, desk.windows()), desk) == (True, "Closed 2 Notepad windows.")


def test_the_reply_uses_the_name_the_user_used(monkeypatch):
    monkeypatch.setattr(winctl, "CLOSE_WAIT_S", 0.2)
    desk = Desk()
    for line, reply in (('window.close "3d prints folder"', "Closed 3d Prints."), ('window.focus "wordpress"', "WordPress is in front."),
                        ('window.minimize "bamboo studio"', "Minimized Bambu Studio."), ('window.close "text editors"', "Closed 2 Notepad windows.")):
        cmd = winctl.parse_line(line)
        assert winctl.run(cmd, winctl.pick(cmd, desk.windows()), desk) == (True, reply)


def asks(line, words):
    cmd = winctl.parse_line(line)
    return winctl.why_ask(cmd, winctl.pick(cmd, desk_windows()), words)


def test_closing_asks_unless_the_users_own_words_name_it():
    assert asks('window.close "Notepad"', "close the notepad windows") == ""
    assert asks('window.close "Notepad"', "close the text editors") == ""
    assert asks('window.close "Bambu Studio"', "close bamboo studio") == ""
    assert asks("window.close this", "close this window") == ""
    # The planner's own idea, or another window than the one named.
    assert asks('window.close "Notepad"', "write a poem in word").startswith("Close 2 Notepad windows?")
    assert asks('window.close "Bambu Studio"', "close notepad") == "Close Bambu Studio?"
    assert "2 Google Chrome windows" in asks("window.close all", "close all windows")
    assert "terminal" in asks('window.close "Terminal"', "close the terminal")
    assert asks('window.minimize "Notepad"', "anything") == ""


def test_the_planner_gets_titles_only_for_requests_about_windows():
    about = winctl.brief(desk_windows(), "close the notepad windows")
    assert 'Notepad: "todo.txt - Notepad" (screen 1)' in about and "window.move" in about
    other = winctl.brief(desk_windows(), "write a poem")
    assert "todo.txt" not in other and "Pawn" not in other and "Bambu Studio (screen 2, minimized)" in other


def test_planner_grammar_and_prompt():
    lines, end, _ = owl_plan.parse('window.close "Notepad" on 2\nwindow.focus "Chrome"  press enter\ndone "Closed."')
    assert lines == ['window.close "Notepad" on 2', 'window.focus "Chrome"', "press enter"] and end == "done"
    assert "window.close" not in owl_plan.system_for("close notepad")
    assert "window.close" in owl_plan.system_for("close notepad", True)


def test_open_shows_the_running_app_but_a_fresh_notepad_stays_fresh():
    wins = desk_windows()
    assert winctl.already_open("Bambu Studio", wins).hwnd == 5
    assert winctl.already_open("Google Chrome", wins, "open a new chrome window") is None
    assert winctl.already_open("Notepad", wins) is None  # the open one may hold the user's text
    assert winctl.already_open("Notepad", wins, before=frozenset({1, 3})).hwnd == 2  # this task opened it
    assert winctl.already_open("Bambu Studio", wins, "open Bambu Studio and make a new project").hwnd == 5
    assert winctl.opened_app('open "https://x.com"') == winctl.opened_app('open "Documents\\\\Trip"') == ""


def test_only_echo_itself_may_touch_windows(monkeypatch):
    s = SimpleNamespace(mode="drive", target_app=None)
    monkeypatch.setattr(winctl.sys, "platform", "win32")
    monkeypatch.delenv(winctl.ENABLED, raising=False)
    monkeypatch.delenv("ECHO_READ_ONLY", raising=False)
    assert not winctl.available(s)
    monkeypatch.setenv(winctl.ENABLED, "1")
    assert winctl.available(s)
    assert not winctl.available(SimpleNamespace(mode="dry-run", target_app=None))
    assert not winctl.available(SimpleNamespace(mode="drive", target_app="notepad"))
    monkeypatch.setenv("ECHO_READ_ONLY", "1")
    assert not winctl.available(s)


# ---------------------------------------------------------------- through Echo


@pytest.fixture
def desk(monkeypatch):
    d = Desk()
    monkeypatch.setattr(winctl, "desktop", lambda: d)
    monkeypatch.setattr(winctl, "available", lambda s: True)
    monkeypatch.setattr(winctl, "CLOSE_WAIT_S", 0.2)
    return d


def ask_echo(text):
    """What the local loop does with a request: its events until it calls a tool or finishes."""
    from tests.test_live_local import frame

    async def run():
        b = LocalLiveBackend()
        b.host = SimpleNamespace(s=SimpleNamespace(ring=SimpleNamespace(newest=frame), state={}, target_app=None), resolver=None)
        b.tts = None
        await b.connect("", [ToolSpec("operate", "", {})])
        events = b.events()
        await b._start(text)
        ev = await anext(events)
        await b.close()
        return ev

    return asyncio.run(run())


@pytest.mark.parametrize("text, lines", [
    ("Close the notepad windows on the second screen", ['window.close "notepad" on 2']),
    ("Hey Echo, open Bambu Studio", ['window.focus "Bambu Studio"']),
    ("Echo, open Notepad", ["open \"Notepad\""]),
    ("open calculator and paint", ['open "Calculator"', 'open "Paint"']),
])
def test_simple_requests_need_no_planner(desk, text, lines):
    ev = ask_echo(text)
    assert (ev.kind, ev.name) == ("tool_call", "act") and ev.args["lines"] == lines


def test_nothing_to_close_is_answered_at_once(desk):
    ev = ask_echo("close the calculator")
    assert (ev.kind, ev.text) == ("transcript_out", "No Calculator window is open.")


def test_the_reply_says_what_happened():
    async def run(result):
        b = LocalLiveBackend()
        b.tts = None
        await b.connect("", [ToolSpec("operate", "", {})])
        b._goal, b._busy = "close notepad", True
        cid = await b._call("act", {"lines": []})
        events = b.events()
        await anext(events)
        await b.send_tool_result(cid, "act", result)
        ev = await anext(events)
        await b.close()
        return ev.text, ev.ok

    assert asyncio.run(run({"ok": True, "say": "Closed 2 Notepad windows."})) == ("Closed 2 Notepad windows.", True)
    # An app that asks about saving is the user's: no planner goes after it.
    assert asyncio.run(run({"ok": True, "replan": True, "say": "Notepad is asking something first."}))[1] is False


def agent_for(words, answer=True):
    from tests.test_live_plan_recovery import _make_agent

    async def live_act(lines):
        return [f"{ln} (ok)" for ln in lines]

    agent, session, _ = _make_agent(live_act)
    session.ask_outside = AsyncMock(return_value=answer)
    session.label = AsyncMock()
    agent.request_text = words
    return agent, session


def test_echo_closes_what_was_asked_without_a_question(desk):
    agent, session = agent_for("close the notepad windows")
    out = asyncio.run(agent._act(InstantPlan(['window.close "Notepad"'])))
    assert out["ok"] and out["say"] == "Closed 2 Notepad windows." and session.ask_outside.await_count == 0
    assert not any(w.exe == "notepad" for w in desk.wins)


def test_a_no_leaves_every_window_open(desk):
    agent, session = agent_for("close all windows", answer=False)
    out = asyncio.run(agent._act(InstantPlan(["window.close all"])))
    assert out["say"] == "You said no, so I left it as it is." and desk.did == [] and session.ask_outside.await_count == 1


def test_a_second_open_shows_the_window_that_is_there(desk):
    agent, session = agent_for("open bambu studio and slice the pawn")
    out = asyncio.run(agent._run_plan_lines(['open "Bambu Studio"']))
    assert out["ok"] and desk.did == [("focus", 5)] and session.live_act.await_count == 0


def test_a_new_window_on_the_other_screen_comes_to_the_one_echo_sees(desk):
    agent, _ = agent_for("open the calculator and add 2 and 2")
    planner = owl_plan.Planner("open the calculator and add 2 and 2", [])
    agent._windows_before = None
    asyncio.run(agent._see_windows(planner))
    assert desk.did == []  # the user's own windows stay where they are
    desk.wins = [Win(9, "Calculator", "Calculator", "calculatorapp", screen=2, front=True),
                 *(dataclasses.replace(w, front=False) for w in desk.wins)]
    asyncio.run(agent._see_windows(planner))
    assert desk.did == [("move", 9)] and "Calculator" in planner.windows_context


# ---------------------------------------------------------------- typing into what Echo opened


def typing_agent(request, after):
    """A new request with another app in front; an open or click brings `after` to the front."""
    from tests.test_live_key_guard import agent_with

    agent, session, sent = agent_with("chrome")
    session.after = after
    agent.request_text, agent.user_t = request, time.monotonic()
    return agent, session, sent


@pytest.mark.parametrize("first", ['open "Calculator"', 'click @"Display"'])
def test_the_first_keys_after_an_open_or_a_click_are_not_refused(first):
    # 2026-12-23: the first key of every request took back what the open or click before it had allowed.
    agent, _, sent = typing_agent("Show me the result in the app", "calculatorapp")
    assert asyncio.run(agent.tool_act([first]))["ok"]
    assert asyncio.run(agent.tool_act(['type "12*34"', "press enter"]))["ok"]
    assert sent == [first, 'type "12*34"', "press enter"]


def test_typing_that_nobody_asked_for_is_still_refused():
    agent, _, sent = typing_agent("Show me the result in the app", None)
    out = asyncio.run(agent.tool_act(['type "Show me"']))
    assert not out["ok"] and "no input box" in out["error"] and sent == []
    # The click of an earlier request allows nothing in the next one.
    agent, _, sent = typing_agent("Click the display", "calculatorapp")
    agent.backend.send_text = AsyncMock()
    agent.s.emit = AsyncMock()

    async def run():
        await agent.tool_act(['click @"Display"'])
        await agent._typed_request("Tell me a joke")
        agent.request_text = "Tell me a joke"
        return await agent.tool_act(['type "a joke"'])

    out = asyncio.run(run())
    assert not out["ok"] and "no input box" in out["error"] and sent == ['click @"Display"']


@pytest.mark.parametrize("op, typed", [("focus", True), ("maximize", True), ("minimize", False)])
def test_a_window_echo_shows_may_be_typed_into_like_one_it_opens(desk, op, typed):
    agent, session, sent = typing_agent("Show me the result in the app", None)

    async def run():
        assert (await agent._run_plan_lines([f'window.{op} "Bambu Studio"']))["ok"]
        session.state["front_program"], session.state_t = "bambu-studio", time.monotonic()
        return await agent.tool_act(['type "12"', "press enter"])

    assert asyncio.run(run())["ok"] is typed and bool(sent) is typed


@pytest.mark.parametrize("text", ["work out 12 times 34", "what is 7 plus 5", "12 divided by 4", "compute 15 * 24"])
def test_sums_are_requests_to_type(text):
    from freefall import typing_intent

    assert typing_intent.user_wants_typing(text)


# ---------------------------------------------------------------- opening, and speech


@pytest.mark.parametrize("text, opens", [
    ("open up notepad", "notepad"), ("start notepad", "Notepad"), ("run notepad", "Notepad"), ("open a notepad", "Notepad"),
    ("go to notepad", "Notepad"), ("Open the Bambu Studio program", "Bambu Studio"), ("open bamboo studio", "Bambu Studio"),
    ("open another notepad", "Notepad"), ("go to github", "https://github.com"), ("open notepad", "notepad"),
])
def test_open_phrases(text, opens):
    assert instant.match(text, platform="windows").text == opens


@pytest.mark.parametrize("text", ["Open up.", "start the timer", "run the tests", "open a new chrome window", "run it"])
def test_phrases_that_open_nothing_by_themselves(text):
    assert instant.match(text, platform="windows") is None


def test_a_shortcut_still_knows_the_app_it_is_for():
    # The app in front must survive the look for an app's name in "open a new tab".
    assert instant.match("open a new tab", platform="windows", app="Google Chrome").kind == "press"
    assert instant.match("open a new tab", platform="windows", app="Notepad") is None
    assert instant.match("go to settings", platform="windows", app="Google Chrome") is None
    assert instant.match("open settings", platform="windows").kind == "open"


def test_open_up_waits_for_the_name():
    assert adaptive_end_ms("Open up.", voiced_ms=800) == 850  # was 360: the app's name was cut off
    assert adaptive_end_ms("Open Notepad.", voiced_ms=800) == 360


def test_a_follow_up_knows_what_came_before():
    from freefall.live.agent import before_this

    assert '"close notepad"' in before_this(("close notepad", "Done.", 100.0), 130.0)
    assert before_this(("close notepad", "Done.", 100.0), 400.0) == before_this(None, 1.0) == ""
