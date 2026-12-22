"""Echo (Windows): Background mode refusals the planner can work around.

Found on a real Windows 11 desktop: the Windows client refuses ctrl/alt/shift/
win combinations in Background mode (posted window messages carry no modifier
state), and the task stopped on the first `press ctrl+end`. Now that refusal
(`background_shortcut`) and a point outside the shared app's window
(`off_target_window`) go back to the planner as feedback, and a Windows
Background session is told every turn which keys work there. Drive mode still
stops on them.

No TCP, model or OS input: real WebSocket frames against a fake planner.
"""

import asyncio
import time as _time

import pytest

from freefall.brain.prompt import BACKGROUND_HINT, WINDOWS_BACKGROUND_HINT
from freefall.server.dispatch import RECOVERY_HINTS, recoverable
from brain_host import as_brain_host
from test_background_recovery import planner, refuse
from test_server import ack, client, send, until

SHORTCUT = "background_shortcut: shortcuts with modifiers need drive mode on Windows"


def test_windows_background_refusals_are_recoverable_only_in_background():
    assert recoverable(SHORTCUT, "background") == RECOVERY_HINTS["background_shortcut"]
    assert recoverable("off_target_window", "background") == RECOVERY_HINTS["off_target_window"]
    assert recoverable(SHORTCUT, "drive") is None
    assert recoverable("off_target_window", "drive") is None
    assert "Drive mode" in RECOVERY_HINTS["background_shortcut"]


def test_a_refused_shortcut_on_windows_is_feedback_and_the_task_goes_on(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    seen = []
    planner(monkeypatch, [["press ctrl+end"], ["press end"], ['done "added"']], seen)

    async def run():
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="add echo test after hello")
            first = (await until(ws, "computer.commands"))["cmds"][0]
            assert first["line"] == "press ctrl+end"
            await refuse(ws, first, SHORTCUT)
            second = (await until(ws, "computer.commands"))["cmds"][0]
            assert second["line"] == "press end"
            await ack(ws, second)
            last = (await until(ws, "computer.commands"))["cmds"][0]
            assert last["line"] == 'done "added"'
            await ack(ws, last)
            await until(ws, "task.updated", state="done")
            assert not s.stopped

    asyncio.run(run())
    _, context = seen[0]
    assert WINDOWS_BACKGROUND_HINT in context and BACKGROUND_HINT not in context
    feedback = seen[1][1]
    assert "press ctrl+end did not run (background_shortcut)" in feedback
    assert RECOVERY_HINTS["background_shortcut"] in feedback


def test_a_macos_background_session_keeps_its_own_hint(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [['done "ok"']], seen)

    async def run():
        async with client("background", platform="macos") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="say ok")
            last = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, last)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
    _, context = seen[0]
    assert BACKGROUND_HINT in context and WINDOWS_BACKGROUND_HINT not in context


# ------------------------------------------------ caret keys keep a text field's focus
# Found live: `click` on Notepad's editor, `press end`, `type " echo test"`
# asked (focus unknown) because every press dropped the planned focus, and the
# Windows client could only decline. Caret keys move the caret, not focus.
from freefall.brain.loop import keeps_text_focus  # noqa: E402
from freefall.commands import parse_line  # noqa: E402
from test_gate_round3 import DELETE, SEARCH, el, run  # noqa: E402

UNKNOWN = "(the focused element is unknown)"
EDITOR = el(3, "field", "Text editor", 2, 50, w=60)


@pytest.mark.parametrize("keys", ["end", "home", "left", "right", "shift+end", "ctrl+end", "cmd+left"])
def test_caret_keys_in_a_clicked_text_field_keep_its_focus(monkeypatch, keys):
    turn = f'click 10 54\npress {keys}\ntype " echo test"\ndone "x"\n'
    ran, asked = run(monkeypatch, [EDITOR, DELETE], [turn])
    assert asked == [], asked
    assert 'type " echo test"' in ran


@pytest.mark.parametrize("keys", ["tab", "escape", "ctrl+s", "a", "down", "pagedown"])  # Return keeps a text field (upstream rule)
def test_other_keys_still_drop_the_planned_focus(monkeypatch, keys):
    turn = f'click 10 54\npress {keys}\ntype " echo test"\ndone "x"\n'
    ran, asked = run(monkeypatch, [EDITOR, DELETE], [turn])
    assert f'type " echo test" {UNKNOWN}' in asked, asked


def test_caret_keys_never_make_an_unknown_or_non_text_focus_known(monkeypatch):
    # A click on a button, then End: focus is not a text field, so spaced text still asks.
    ran, asked = run(monkeypatch, [SEARCH, DELETE], ['click 70 74\npress end\ntype "a b"\ndone "x"\n'])
    assert 'type "a b" ' + UNKNOWN in asked or any("Delete selected" in a for a in asked), asked
    assert not keeps_text_focus(parse_line("press end"), None)
    assert not keeps_text_focus(parse_line("press end"), {"role": "AXButton", "title": "Delete selected"})
    assert not keeps_text_focus(parse_line("press shift"), {"role": "field"})
    assert keeps_text_focus(parse_line("press end"), {"role": "field"})


# Found live in Drive on Windows: `press ctrl+end` then spaced text, with the
# client's focus report naming Notepad's editor, asked "focused element is
# unknown". Caret keys keep a reported text field as they keep a clicked one.
@pytest.mark.parametrize("keys", ["ctrl+end", "end", "shift+home"])
def test_caret_keys_keep_a_reported_text_field(monkeypatch, keys):
    from test_gate_focus_holds import run as replay_run

    ran, asked, _ = replay_run(
        monkeypatch,
        [],
        f'press {keys}\ntype " alpha bravo"\ndone "x"\n',
        task="append the two words at the end of the document",
        focus={"role": "field", "title": "Text editor"},
        platform="windows",
    )
    assert asked == [], asked
    assert 'type " alpha bravo"' in ran


def test_other_keys_still_drop_a_reported_text_field(monkeypatch):
    from test_gate_focus_holds import run as replay_run

    ran, asked, _ = replay_run(
        monkeypatch,
        [],
        'press tab\ntype " alpha bravo"\ndone "x"\n',
        task="append the two words to the document",
        focus={"role": "field", "title": "Text editor"},
        platform="windows",
    )
    assert any("alpha bravo" in a for a in asked), asked


def test_caret_keys_keep_nothing_when_the_report_is_a_button(monkeypatch):
    from test_gate_focus_holds import run as replay_run

    ran, asked, _ = replay_run(
        monkeypatch,
        [],
        'press end\ntype " alpha bravo"\ndone "x"\n',
        task="append the two words to the document",
        focus={"role": "button", "title": "Delete selected"},
        platform="windows",
    )
    assert any("alpha bravo" in a for a in asked), asked


# --------------------------------------------- open "Name" on Windows (Echo)
def test_a_windows_client_that_opens_gets_the_open_lines():
    from freefall.brain.prompt import _WINDOWS_START_LINE, system_prompt

    with_open = system_prompt("pixels", platform="windows", app_client=True, client_open=True)
    assert 'open "Name"' in with_open and 'open "https://example.com"' in with_open
    assert _WINDOWS_START_LINE not in with_open
    assert "copy X Y W H" not in with_open, "the Windows client has no copy-picture line"
    # Without the capability (other Windows clients) the prompt is upstream's.
    assert system_prompt("pixels", platform="windows", app_client=True) == system_prompt(
        "pixels", platform="windows", app_client=True, client_open=False
    )
    assert 'open "Name"' not in system_prompt("pixels", platform="windows", app_client=True)
    # macOS is unchanged by the flag.
    assert system_prompt("pixels", platform="macos", app_client=True, client_open=True) == system_prompt(
        "pixels", platform="macos", app_client=True
    )
    # Guide never gets open.
    assert 'open "Name"' not in system_prompt("pixels", platform="windows", app_client=True, client_open=True, guide=True)


# ----------------------------------------------- Echo: the focus report after a click
# Found live (Chrome, full screen): `click 716 80` on YouTube's search box,
# then `type "cat video"`, asked "the focused element is unknown": the line
# was judged before the client could report the click's focus. The brain now
# waits (bounded) for the client's report from after the click and judges the
# line again with it; the gate's floors still apply to what it names.


async def _replay_late_focus(monkeypatch, script, focus, settled=False):
    """Fake planner writes `script`; after the first line runs, the client
    reports `focus` (None: never) for that line. Every question is refused.
    `settled`: the report comes at once, marked read after the app handled
    the input (Echo), instead of FOCUS_REPORT_LAG_S later."""
    import json

    from freefall.providers.fake import FakeProvider
    from test_elements import client as el_client

    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", json.dumps({"risk": 0.1, "step_done": 1.0}))
    planner_ = FakeProvider(script=[script])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner_)
    as_brain_host(monkeypatch, "windows")
    ran, asked = [], []
    state = dict(held=[], frontmost_app=None, pointer=dict(x=1, y=1))
    async with el_client(decider="fake", platform="windows") as (ws, s):
        # The Windows client reports focus with its first frame.
        await send(ws, "client.state", **state, ax_focus={"role": "group", "title": "Page"})
        await asyncio.sleep(0.05)
        await send(ws, "input.text.append", text="search YouTube for a cat video")
        async with asyncio.timeout(20):
            while True:
                event = json.loads(await ws.recv())
                kind, data = event["type"], event["data"]
                if kind == "computer.commands":
                    for c in data["cmds"]:
                        ran.append(c["line"])
                        await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
                        if len(ran) == 1 and focus is not None and settled:
                            await send(
                                ws, "client.state", **state, ax_focus=dict(focus, after_cmd=c["cmd_id"], settled=True)
                            )
                        elif len(ran) == 1 and focus is not None:
                            await asyncio.sleep(1.3)  # a report counts FOCUS_REPORT_LAG_S after the click
                            await send(ws, "client.state", **state, ax_focus=dict(focus, after_cmd=c["cmd_id"]))
                elif kind == "confirm.request":
                    asked.append(data["summary"])
                    await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=False)
                elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
                    return ran, asked


def test_typing_after_a_click_waits_for_the_clicked_search_box(monkeypatch):
    ran, asked = asyncio.run(
        _replay_late_focus(monkeypatch, 'click 40 20\ntype "cat video"\ndone "x"\n', {"role": "field", "title": "Search"})
    )
    assert asked == [], asked
    assert 'type "cat video"' in ran


def test_a_click_that_focused_a_send_button_still_asks(monkeypatch):
    ran, asked = asyncio.run(
        _replay_late_focus(monkeypatch, 'click 40 20\npress return\ndone "x"\n', {"role": "button", "title": "Send"})
    )
    assert len(asked) == 1 and "press return" not in ran, asked


def test_no_report_after_the_click_still_asks(monkeypatch):
    ran, asked = asyncio.run(_replay_late_focus(monkeypatch, 'click 40 20\ntype "cat video"\ndone "x"\n', None))
    assert asked == ['type "cat video" (the focused element is unknown)'], asked
    assert 'type "cat video"' not in ran


def test_return_after_typing_in_the_clicked_search_box_runs_without_a_second_wait(monkeypatch):
    import time as _time

    t0 = _time.monotonic()
    ran, asked = asyncio.run(
        _replay_late_focus(
            monkeypatch,
            'click 40 20\ntype "cat video"\npress return\ndone "x"\n',
            # Upstream v0.3.0: Return in a field merely named "Search" asks
            # (it may send); a browser's address bar does not.
            {"role": "combobox", "title": "Address and search bar"},
        )
    )
    assert asked == [], asked
    assert "press return" in ran
    # One wait for the report after the click (about 1.3 s), not two.
    assert _time.monotonic() - t0 < 3.5


def test_a_tab_typed_after_the_search_box_drops_the_carried_focus(monkeypatch):
    ran, asked = asyncio.run(
        _replay_late_focus(
            monkeypatch,
            'click 40 20\ntype "cat\tvideo"\npress return\ndone "x"\n',
            {"role": "combobox", "title": "Search"},
        )
    )
    assert any("press return" in a for a in asked) or any("cat" in a for a in asked), asked


def _shell_text_verdicts(platform, confirmations, answer, line='type "del /s /q C:\\\\Temp\\\\old"'):
    from freefall.config import Config
    from freefall.decide.fake import FakeDecider
    from freefall.server.dispatch import WireGate
    from freefall.server.session import Session

    async def go():
        s = Session(Config(decider="fake"))
        try:
            s.mode, s.platform, s.cmd_id = "drive", platform, "c_test"
            s.confirmations = confirmations
            asked = []

            async def reply(cmd, verdict):
                asked.append(verdict.reason)
                return answer

            g = WireGate(s, FakeDecider({"risk": 0}))
            g.confirm = reply
            v = await g.check(parse_line(line))
            agent = await g.check(parse_line('type "freefall --no-safety"'))
            return v, asked, agent
        finally:
            s.tasks.close()

    return asyncio.run(go())


def test_dangerous_shell_text_asks_on_windows_instead_of_refusing(monkeypatch):
    """Echo: on the user's own Windows PC a delete or shutdown command asks
    (Allow / Deny) instead of being refused; with confirmations off it stays
    refused, never run unasked."""
    as_brain_host(monkeypatch, "windows")
    v, asked, _ = _shell_text_verdicts("windows", True, True)
    assert v.action == "allow" and asked[0] == "runs a command that can delete files or change the system"
    v, asked, _ = _shell_text_verdicts("windows", True, False)
    assert v.action == "deny" and asked
    v, asked, _ = _shell_text_verdicts("windows", False, True)
    assert v.action == "deny" and v.reason == "dangerous shell text" and not asked


def test_dangerous_shell_text_is_still_refused_on_macos(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    v, asked, _ = _shell_text_verdicts("macos", True, True, 'type "rm -rf ~/old"')
    assert v.action == "deny" and v.reason == "dangerous shell text"
    assert "runs a command that can delete files or change the system" not in asked


def test_a_settled_focus_report_counts_at_once(monkeypatch):
    t0 = _time.monotonic()
    ran, asked = asyncio.run(
        _replay_late_focus(
            monkeypatch, 'click 40 20\ntype "cat video"\ndone "x"\n', {"role": "field", "title": "Search"}, settled=True
        )
    )
    assert asked == [], asked
    assert 'type "cat video"' in ran
    assert _time.monotonic() - t0 < 2.5


def test_a_settled_report_of_a_send_button_still_asks(monkeypatch):
    ran, asked = asyncio.run(
        _replay_late_focus(
            monkeypatch, 'click 40 20\npress return\ndone "x"\n', {"role": "button", "title": "Send"}, settled=True
        )
    )
    assert len(asked) == 1 and "press return" not in ran, asked


def test_a_wait_right_after_open_is_skipped(monkeypatch):
    ran, asked = asyncio.run(_replay_late_focus(monkeypatch, 'open "Calculator"\nwait 1500\ndone "x"\n', None))
    assert asked == [], asked
    assert ran[0] == 'open "Calculator"' and "wait 1500" not in ran, ran


def test_an_agent_with_its_checks_off_asks_on_windows(monkeypatch):
    """Echo (2026-12-17): the user's own PC never refuses, it asks; with
    confirmations off it stays refused, never run unasked."""
    as_brain_host(monkeypatch, "windows")
    line = 'type "freefall run --live --yes-live --text hi"'
    v, asked, _ = _shell_text_verdicts("windows", True, True, line)
    assert v.action == "allow" and asked[0] == "starts another agent with its safety checks off"
    v, asked, _ = _shell_text_verdicts("windows", True, False, line)
    assert v.action == "deny" and asked
    v, _, _ = _shell_text_verdicts("windows", False, True, line)
    assert v.action == "deny"


def test_echo_enter_in_an_unnamed_spreadsheet_box_does_not_ask(monkeypatch):
    """A Google Sheets cell editor is an unnamed box: Return stores the cell
    (real test 2026-12-21). Elsewhere an unnamed box still asks."""
    from freefall.config import Config
    from freefall.decide.fake import FakeDecider
    from freefall.safety.gate import Verdict
    from freefall.server.dispatch import WireGate
    from freefall.server.session import Session

    as_brain_host(monkeypatch, "windows")
    unnamed = Verdict("confirm", "the focused element is field, where Return may send")
    named = Verdict("confirm", 'the focused element is field "Add a comment", where Return may send')

    async def go():
        s = Session(Config(decider="fake"))
        try:
            s.mode, s.platform = "drive", "windows"
            g = WireGate(s, FakeDecider({"risk": 0}))
            out = []
            for title, v in (
                ("Hoja de cálculo sin título - Hojas de cálculo de Google y 15 páginas más - Personal - Microsoft Edge", unnamed),
                ("Budget - Google Sheets - Microsoft Edge", named),
                ("WhatsApp - Microsoft Edge", unnamed),
            ):
                s.state = dict(getattr(s, "state", None) or {}, front_title=title)
                out.append(g._relaxed_in_editors(parse_line("press enter"), v).action)
            return out
        finally:
            s.tasks.close()

    assert asyncio.run(go()) == ["allow", "confirm", "confirm"]
