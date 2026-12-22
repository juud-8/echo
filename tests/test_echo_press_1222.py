"""Echo: a click that did nothing is pressed once through UI Automation, or was no miss at all."""

import asyncio
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.elements import ElementStore, parse_table
from freefall.live import agent as live_agent
from freefall.live.agent import LiveAgent
from freefall.live.fake import FakeLiveBackend
from freefall.live.local import LocalLiveBackend
from freefall.live.resolve import Found, Resolver, mac_roles, match_ax
from freefall.types import Frame

BOX = {"x": 100, "y": 100, "w": 60, "h": 30}


def shot(t, rect=None):
    im = Image.new("RGB", (640, 360), "white")
    if rect:
        ImageDraw.Draw(im).rectangle(rect, fill="black")
    buf = BytesIO()
    im.save(buf, "JPEG")
    return Frame(buf.getvalue(), 640, 360, t, meta={"settled": True})


def run(el, line='click @"Video"', *, after=None, press_works=True, click_works=False, gate=None, focus=None,
        press_status="(ok)", moved=None):
    """One planner click on `el`. Returns (lines sent, result, trace)."""

    async def go():
        ring, store, sent = FrameRing(), ElementStore(), []
        ring.push(shot(1.0))
        el_ = {"role": "button", "title": "Video", **BOX, **el}

        def table(name, e):
            store.receive({"table": name, "frame_seq": ring.seq, "frame": [640, 360], "elements": [{"n": 7, **e}]})

        async def ax_query():
            return [dict(el_)]

        async def live_act(lines):
            if hasattr(lines, "check") and (problem := await lines.check()):
                return [problem]
            sent.append(lines[0])
            session.last_live_brain = SimpleNamespace(timings=[SimpleNamespace(
                extra=gate or {"verdict": "allow"}, line_done_t=None, dispatched_t=None, app_response_t=None)])
            pressed = lines[0].startswith("press #")
            if pressed:
                assert lines.never_ask and parse_line(lines[0], elements=store.latest).verb == "el_press"
            works = press_works if pressed else click_works
            ring.push(shot(len(sent) + 1.0, (200, 100, 400, 200) if works else None))
            table(f"t{len(sent)}", {**el_, **(after or {})})
            if focus:
                session.state["ax_focus"] = focus
            return [f"{lines[0]} {press_status if pressed else '(ok)'}"]

        async def emit(*a, **k):
            pass

        session = SimpleNamespace(
            ring=ring, clock=SessionClock(), state={"front_program": "obs64.exe"}, capabilities={"settled"},
            cfg=SimpleNamespace(operator="owl:http://127.0.0.1:9", provider="fake:plan"), emit=emit, held=set(),
            live_turn=lambda: nullcontext(True), live_act=live_act)
        a = LiveAgent(session, LocalLiveBackend("owl"), Resolver(ax_query, None, ring.newest, ring=ring, elements=store), None)
        return sent, await a._run_lines((line,)), a.trace

    return asyncio.run(go())


def test_a_dead_click_is_pressed_once_and_counts_when_the_screen_changes():
    sent, out, trace = run({})
    assert sent == ["click 130 115", "press #7"]
    assert out["ok"] and "dead" not in out and "feedback" not in out and out["effects"][0]["effect"]["pressed"]
    assert any(t.get("after") == "dead click" for t in trace)


def test_a_press_that_does_nothing_either_stays_a_dead_click():
    sent, out, _ = run({}, press_works=False)
    assert sent == ["click 130 115", "press #7"]
    assert out["dead"] == ['click @"Video"'] and out["feedback"] == live_agent.NO_EFFECT


def test_a_refused_press_stays_a_dead_click():
    for status in ("(denied: target is button (a repeat never asks))", "(error: stale_target)"):
        sent, out, _ = run({}, press_works=False, press_status=status)
        assert len(sent) == 2 and out["ok"] and out["dead"] == ['click @"Video"'] and out["done"] == ["click 130 115 (ok)"]


def test_a_click_that_worked_costs_nothing_extra(monkeypatch):
    monkeypatch.setattr(ElementStore, "wait_for", lambda *a, **k: pytest.fail("read the table"))
    sent, out, _ = run({}, click_works=True)
    assert sent == ["click 130 115"] and "dead" not in out


@pytest.mark.parametrize("el, kw", [
    ({"title": "Send"}, {}),  # the gate's own words
    ({"title": "Video", "id": "deleteButton"}, {}),
    ({"title": "Video", "dialog": "Delete Report 12?"}, {}),
    ({"title": "Add to cart video"}, {}),  # twice in the cart
    ({"title": "Añadir video"}, {}),
    ({}, {"gate": {"verdict": "allow", "reason": "target is button (confirmed by user)"}}),
    ({}, {"gate": {"verdict": "allow", "reason": "risk 0.80 >= 0.7 (confirmations off)"}}),
    ({}, {"gate": {"risk": 0.0}}),  # no verdict known
    ({}, {"focus": {"role": "button", "title": "Video"}}),  # the click arrived
    ({"role": "checkbox"}, {}),
    ({"role": "field"}, {}),
    ({"value": "on"}, {}),  # a switch drawn as a button
    ({"role": "tab", "value": "selected"}, {}),
    ({}, {"after": {"enabled": False}}),
    ({}, {"after": {"title": "Videos off"}}),
    ({}, {"after": {"x": 160}}),
    ({}, {"line": 'click @"Video" right'}),
    ({}, {"line": 'click @"Video" x2'}),
])
def test_no_second_press(el, kw):
    if "line" not in kw and "title" in el:
        kw = {**kw, "line": f'click @"{el["title"]}"'}
    sent, out, _ = run(el, **kw)
    assert len(sent) == 1 and sent[0].startswith("click") and out["dead"]


def test_links_menu_items_and_tabs_are_pressed_too():
    for el in ({"role": "link"}, {"role": "menuitem"}, {"role": "tab", "value": "not selected"}):
        assert run(el)[0] == ["click 130 115", "press #7"]


def test_a_switch_that_flipped_is_no_dead_click():
    for el, new in (({"role": "checkbox", "value": "off"}, "on"), ({"value": "on"}, "off"),
                    ({"role": "tab", "value": "not selected"}, "selected")):
        sent, out, _ = run(el, after={"value": new})
        assert sent == ["click 130 115"] and "dead" not in out and "feedback" not in out
        assert out["effects"][0]["effect"]["state"] == new


def test_a_visual_target_is_never_pressed():
    a = object.__new__(LiveAgent)
    a.s = SimpleNamespace(ring=SimpleNamespace(newest=lambda: shot(1.0)))
    a.resolver = SimpleNamespace(elements=ElementStore())
    dead = {"changed": False}
    hit = Found(5, 5, "Video", "grounder:owl", 0)
    assert asyncio.run(a._second_look(None, "click 5 5", hit, {"verdict": "allow"}, dead)) is dead


def test_the_gate_never_asks_for_a_repeat(monkeypatch):
    from brain_host import as_brain_host
    from freefall.config import Config
    from freefall.decide.fake import FakeDecider
    from freefall.server.dispatch import WireGate
    from freefall.server.session import Session

    as_brain_host(monkeypatch, "windows")
    table = parse_table({"table": "t1", "frame_seq": 1, "frame": [640, 360], "elements": [
        {"n": 1, "role": "button", "title": "Send", **BOX}, {"n": 2, "role": "button", "title": "Video", **BOX}]})

    async def go(confirmations):
        s, asked = Session(Config(decider="fake")), []
        try:
            s.mode, s.platform, s.cmd_id, s.confirmations = "drive", "windows", "c_test", confirmations

            async def yes(cmd, verdict):
                asked.append(verdict.reason)
                return True

            g = WireGate(s, FakeDecider({"risk": 0}))
            g.confirm, g.never_ask = yes, True
            return [(await g.check(parse_line(f"press #{n}", elements=table))).action for n in (1, 2)], asked
        finally:
            s.tasks.close()

    for confirmations in (True, False):
        assert asyncio.run(go(confirmations)) == (["deny", "allow"], [])


def test_the_press_goes_over_the_real_wire():
    """Session.live_act, the gate and the acknowledging client, with a real PressLine."""
    from freefall.live.pending import PressLine, foreground
    from test_server import ack, client, send, until

    async def go():
        async with client("background", target_app="FixtureApp") as (ws, s):
            await send(ws, "ax.elements", table="t1", frame_seq=17, frame=[128, 96],
                       elements=[{"n": 3, "role": "button", "title": "Video", "x": 10, "y": 10, "w": 40, "h": 20}])
            async with asyncio.timeout(3):
                while s.elements.latest is None:
                    await asyncio.sleep(0.01)
            a = LiveAgent(s, FakeLiveBackend(), Resolver(None, None, s.ring.newest, elements=s.elements, ring=s.ring), None)
            f, front, el = s.ring.newest(), foreground(s), s.elements.latest
            hit = Found(30, 20, "", "ax", 0, source=f, job_id=a.job_id, foreground=front)
            line = lambda t: PressLine("press #3", a, a.job_id, front, f, [(hit, 30, 20)], t)
            stale = await s.live_act(line(object()))
            job = asyncio.create_task(s.live_act(line(el)))
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, cmd)
            return stale, cmd, await job

    stale, cmd, out = asyncio.run(go())
    assert stale == ["Live element table changed"]
    assert cmd["line"] == "press #3" and cmd["element"] == {"table": "t1", "n": 3}
    assert out == ["press #3 (ok)"]


def test_a_state_is_no_name():
    cands = mac_roles([{"role": "checkbox", "title": "Dark mode", "value": "off", **BOX},
                       {"role": "tab", "title": "Inbox", "value": "not selected", **BOX}])
    assert match_ax("Office", cands) is None and match_ax("Notes", cands) is None
    assert match_ax("Dark mode", cands)[0]["title"] == "Dark mode"
