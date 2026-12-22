"""Echo: scrolling moves the page (2026-12-21: 5 pixels, over the browser tab)."""

import asyncio
from types import SimpleNamespace

from freefall.live import agent, owl_plan
from freefall.live.resolve import Found

FRAME = SimpleNamespace(width=1280, height=720, seq=1, meta={})
PAGE = {"role": "document", "title": "Flights", "x": 0, "y": 100, "w": 1280, "h": 600}


def scrolled(line, found=None, cands=()):
    a = object.__new__(agent.LiveAgent)
    a.s = SimpleNamespace(ring=SimpleNamespace(newest=lambda: FRAME), state={})
    a.resolver = SimpleNamespace(last_cands=list(cands))
    a.refs, a.ref_targets, a._ref_serial, a.job_id = {}, {}, 0, 0

    async def find(target, **kw):
        return found

    a._find = find
    out = asyncio.run(a._scroll_line(line))
    ref = out.split("@")[1].split()[0]
    return (a.refs[ref].x, a.refs[ref].y), out.split()[2:]


def test_small_amounts_are_wheel_notches():
    assert scrolled("scroll down 10", cands=[PAGE]) == ((640, 400), ["0", "1200"])
    assert scrolled("scroll up")[1] == ["0", "-600"]
    assert scrolled('scroll @"x" 0 5', cands=[PAGE])[1] == ["0", "600"]
    assert scrolled('scroll @"x" 0 400', cands=[PAGE])[1] == ["0", "400"]


def test_a_tab_name_scrolls_the_page_and_an_item_its_own_list():
    tab = Found(300, 20, "tab 'Flights'", "ax", 0)
    row = Found(90, 300, "link 'Rovaniemi'", "ax", 0)
    assert scrolled('scroll @"Flights" 0 5', tab, [PAGE])[0] == (640, 400)
    assert scrolled('scroll @"Rovaniemi" down 10', row, [PAGE])[0] == (90, 300)


def test_names_tell_field_text_and_switches():
    names = owl_plan.names_from([
        {"role": "field", "title": "File name", "value": "a.txt"}, {"role": "field", "title": "Search", "value": ""},
        {"role": "checkbox", "title": "Dark mode", "value": "off"}, {"role": "button", "title": "Edit"},
        {"role": "button", "title": "Edit"}, {"role": "tab", "title": "B", "value": "not selected"}])
    assert names == ["field 'File name' = \"a.txt\"", "field 'Search' (empty)", "checkbox 'Dark mode' (off)", "button 'Edit' x2", "tab 'B'"]


def test_typing_that_went_elsewhere_is_told():
    f = {"role": "field", "title": "To", "value": "bob"}
    say = lambda lines, value, focus="To": agent.landing_note(lines, None, None, [{**f, "value": value}], {"title": focus})
    assert say(['type "hello there"'], "hello there") == ""
    assert 'holds "bob"' in say(['type "hello there"'], "bob")
    assert say(['type "hello there"', "press enter"], "") == ""
    assert say(['type "hello there"'], "bob", "Body") == ""
    assert say(['type "{{password}}"'], "bob") == ""
    line = r'type "one\ntwo"'  # \n in a line is a new line on screen, not the letter n
    assert say([line], "one two") == ""


def test_the_frame_it_was_typed_on_proves_nothing(monkeypatch):
    monkeypatch.setattr(agent, "visible_change", lambda a, b: False)
    f1, f2 = (SimpleNamespace(width=9, height=9, seq=n) for n in (1, 2))
    assert agent.landing_note(['type "hello"'], f1, f1, []) == ""
    assert "NOTHING changed" in agent.landing_note(['type "hello"'], f1, f2, [])


def test_many_notches_are_still_notches():
    assert scrolled("scroll down 40", cands=[PAGE])[1] == ["0", "3600"]
    assert scrolled("scroll down 400", cands=[PAGE])[1] == ["0", "400"]


def test_a_plain_scroll_uses_what_is_on_screen_now():
    old, new = {**PAGE, "x": 0, "w": 400}, {**PAGE, "x": 800, "w": 400}
    a = object.__new__(agent.LiveAgent)

    async def query():
        return [new]

    a.resolver = SimpleNamespace(last_cands=[old], ax_query=query, _take_prefetched=lambda: None)
    assert asyncio.run(a._scroll_cands(False)) == [new]
    assert asyncio.run(a._scroll_cands(True)) == [old]  # just looked up
    a.resolver._take_prefetched = lambda: ([PAGE], None)
    assert asyncio.run(a._scroll_cands(False)) == [PAGE]
