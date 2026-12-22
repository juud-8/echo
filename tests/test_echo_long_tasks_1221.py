"""Echo, 2026-12-21: long tasks remember what they did, and text never follows a dead click."""
import asyncio
from types import SimpleNamespace

from freefall.live import agent, owl_plan
from freefall.live.agent import LiveAgent, dead_click_note, types_next
from freefall.live.owl_plan import Planner


def text_of(p):
    return p.messages("", [])[1]["content"][1]["text"]


def test_old_steps_stay_in_view_as_short_lines():
    p = Planner("compare five laptops")
    for i in range(1, 11):
        p.note([f'open "https://shop.example/{i}"'], "ok " + "x" * 300)
    t = text_of(p)
    assert '1. open "https://shop.example/1" -> ok' in t and "10. ran 1 command(s)" in t
    assert t.count("x" * 200) == 4  # only the last four in full


def test_repeats_and_no_progress_are_pointed_out():
    p = Planner("fix the script")
    p.plan = [{"text": "read", "done": False}]
    assert "again and again" not in text_of(p)
    for _ in range(4):
        p.note(['click @"shop.py"'], "ok")
        p.note(['click @"test_shop.py"'], "ok")
    t = text_of(p)
    assert 'click @"shop.py"] x4' in t and "8 steps without a new note" in t
    p.facts.append("the bug is in total()")
    assert "without a new note" not in text_of(p)


def test_waiting_and_scrolling_are_not_repeats():
    p = Planner("read the page")
    for _ in range(5):
        p.note(["wait"], "ok")
        p.note(["press pagedown"], "ok")
    assert "again and again" not in text_of(p)


def test_types_next():
    assert types_next(['type "a"']) and types_next(["press ctrl+a", 'type "a"'])
    assert not types_next([]) and not types_next(["press f2", 'type "a"']) and not types_next(["press ctrl+x"])


def test_only_a_known_non_text_focus_stops_typing():
    def why(focus):
        return LiveAgent._no_text_focus(SimpleNamespace(s=SimpleNamespace(state={"ax_focus": focus})))

    assert "button" in why({"role": "button"})
    assert not why({"role": "field"}) and not why({"role": "document"}) and not why(None)


def test_the_dead_line_is_named():
    assert 'click @"New file"' in dead_click_note(['click @"New file"']) and dead_click_note(None) == ""
    assert "No visible change" in agent.NO_EFFECT


def _ready(name, state):
    import asyncio

    return asyncio.run(LiveAgent._ready_for_text(SimpleNamespace(s=SimpleNamespace(state=state)), name, 0))


def test_windows_own_word_that_an_app_is_ready():
    calc = {"front_program": "calculatorapp", "front_title": "Calculator", "ax_focus": {"role": "text"}}
    assert _ready("Calculator", calc)
    assert not _ready("Calculator", {**calc, "ax_focus": {"role": "button"}})  # a popup's OK button
    assert not _ready("Notepad", calc) and not _ready("https://example.com", calc)
    assert not _ready("Claude", {"front_program": "claude", "front_title": "Claude", "ax_focus": {"role": "field"}})


def test_read_ahead_waits_while_a_check_runs():
    from freefall.live import screen_stream

    with screen_stream.checks_first():
        assert screen_stream._checks_waiting == 1
    assert screen_stream._checks_waiting == 0


def test_a_save_window_that_is_already_open_counts_as_open():
    """Ctrl+S with the Save window already in front opened nothing new, and Echo closed the good one."""
    from test_echo_review_1221 import _saver

    a = _saver(7)  # the same window before and after
    a.s.state = {"front_title": "Save as", "ax_focus": {"role": "field"}}
    assert asyncio.run(a._settle_between_chunks("press ctrl+s", ["press alt+n", 'type "x.txt"'], 1)) is None


def test_a_file_step_between_ctrl_s_and_the_name_still_waits_for_the_window():
    a = object.__new__(LiveAgent)
    order = []

    async def settle(last, nxt, seq):
        order.append(("settle", last, nxt[0]))

    async def file_line(ln):
        order.append(("file", ln))
        return True, "made"

    async def run_lines(lines, *a_, **k):
        order.append(("keys", *lines))
        return {"ok": True, "done": list(lines)}

    async def nothing(*a_, **k):
        return None

    a._settle_between_chunks, a._exec_file_line, a._run_lines, a.wait_voice = settle, file_line, run_lines, nothing
    a.steer_notes = []
    a.s = SimpleNamespace(ring=SimpleNamespace(seq=1, newest=lambda: None), state={})
    asyncio.run(a._run_plan_lines(["press ctrl+s", 'file.mkdir "Documents\\x"', "press alt+n", 'type "y"']))
    assert order.index(("settle", "press ctrl+s", "press alt+n")) < order.index(("keys", "press alt+n", 'type "y"'))


def test_click_again_after_escape_is_kept_but_a_loop_is_not():
    again = 'click @"Resize"\nclick @"Pixels"\npress escape\nclick @"Resize"\nclick @"Pixels"'
    assert owl_plan.parse(again)[0] == again.split("\n")
    assert owl_plan.parse('click @"A"\nclick @"B"\nclick @"A"\nclick @"B"')[0] == ['click @"A"', 'click @"B"']
