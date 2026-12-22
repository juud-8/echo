"""Echo: GUI-Owl as the whole local operator, and Live with no cloud model."""

import asyncio

import pytest

from freefall.live import make_backend, owl_agent
from freefall.live.local import LocalLiveBackend
from freefall.types import Frame, ToolSpec


def frame(w=2560, h=1440):
    from io import BytesIO

    from PIL import Image

    b = BytesIO()
    Image.new("RGB", (w, h), (200, 200, 200)).save(b, "JPEG")
    return Frame(b.getvalue(), w, h, 0.0)


def test_parse_reference_reply():
    out = 'Action: Click the File menu.\n<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [21, 14]}}\n</tool_call>'
    said, args = owl_agent.parse(out)
    assert said == "Click the File menu." and args == {"action": "left_click", "coordinate": [21, 14]}
    # Python-literal style (the reference parses with ast.literal_eval)
    said, args = owl_agent.parse("Action: Done\n<tool_call>{'name': 'computer_use', 'arguments': {'action': 'terminate', 'status': 'success'}}</tool_call>")
    assert args["status"] == "success"
    assert owl_agent.parse("I cannot help") is None


def test_actions_become_freefall_lines():
    f = frame()
    assert owl_agent.commands({"action": "left_click", "coordinate": [500, 500]}, f, None) == (["click 1280 720"], ((1280, 720),))
    assert owl_agent.commands({"action": "right_click", "coordinate": [0, 0]}, f, None)[0] == ["click 0 0 right"]
    assert owl_agent.commands({"action": "double_click", "coordinate": [1000, 1000]}, f, None)[0] == ["double 2559 1439"]
    assert owl_agent.commands({"action": "type", "text": "hello\n"}, f, None) == (['type "hello"', "press enter"], ())
    assert owl_agent.commands({"action": "key", "keys": ["Control", "z"]}, f, None)[0] == ["press ctrl+z"]
    assert owl_agent.commands({"action": "key", "keys": ["Return"]}, f, None)[0] == ["press enter"]
    assert owl_agent.commands({"action": "scroll", "pixels": -3}, f, (10, 20))[0] == ["scroll 10 20 0 300"]
    assert owl_agent.commands({"action": "left_click_drag", "coordinate": [500, 500]}, f, (1, 2))[0] == ["drag 1 2 1280 720"]
    with pytest.raises(ValueError):
        owl_agent.commands({"action": "left_click", "coordinate": [1200, 5]}, f, None)
    with pytest.raises(ValueError):
        owl_agent.commands({"action": "key", "keys": ['ctrl"; rm']}, f, None)
    with pytest.raises(ValueError):
        owl_agent.commands({"action": "left_click_drag", "coordinate": [5, 5]}, f, None)


def test_history_layout_keeps_last_screens_and_older_steps_as_text():
    c = owl_agent.Conversation("rename the file", history=2)
    reply = 'Action: Step {}\n<tool_call>{{"name": "computer_use", "arguments": {{"action": "wait", "time": 1}}}}</tool_call>'
    c.turns = [(f"img{i}", reply.format(i)) for i in range(1, 5)]
    msgs = c.messages("now")
    assert msgs[0]["role"] == "system"
    text = msgs[1]["content"][0]["text"]
    assert "Instruction: rename the file" in text and "Step 1: Step 1" in text and "Step 2: Step 2" in text
    images = [p["image_url"]["url"] for m in msgs if m["role"] == "user" for p in m["content"] if p["type"] == "image_url"]
    assert images == ["img3", "img4", "now"]


def test_local_backend_runs_operate_then_done_then_says_it():
    async def run():
        b = make_backend("local:owl", None)
        assert isinstance(b, LocalLiveBackend) and b.tts is not None and b.stt is not None
        b.tts = None  # no speech server in tests
        await b.connect("", [ToolSpec("operate", "", {}), ToolSpec("done", "", {})])
        events = b.events()
        await b.send_text("[Echo] nudge")  # ignored
        await b.send_text("open Calculator")
        ev = await anext(events)
        assert (ev.kind, ev.name, ev.args) == ("tool_call", "operate", {"goal": "open Calculator"})
        await b.send_tool_result(ev.call_id, "operate", {"ok": True, "summary": "Calculator is open"})
        ev2 = await anext(events)
        assert ev2.name == "done" and ev2.args == {"summary": "Calculator is open"}
        await b.send_tool_result(ev2.call_id, "done", {"ok": True})
        said = await anext(events)
        assert said.kind == "transcript_out" and said.text == "Calculator is open"
        assert (await anext(events)).kind == "turn_complete"
        await b.close()

    asyncio.run(run())


def test_local_backend_retries_once_then_reports_failure():
    async def run():
        b = LocalLiveBackend()
        await b.connect("", [ToolSpec("operate", "", {})])
        events = b.events()
        await b.send_text("zip the folder")
        ev = await anext(events)
        await b.send_tool_result(ev.call_id, "operate", {"ok": False, "summary": "Operator step failed (ValueError)"})
        retry = await anext(events)
        assert retry.name == "operate" and "Last try stopped" in retry.args["goal"]
        await b.send_tool_result(retry.call_id, "operate", {"ok": False, "summary": "still no"})
        said = await anext(events)
        assert said.kind == "transcript_out" and "couldn't finish" in said.text
        await b.close()

    asyncio.run(run())


def test_local_backend_needs_an_operator():
    with pytest.raises(RuntimeError):
        asyncio.run(LocalLiveBackend().connect("", [ToolSpec("act", "", {})]))


def test_vad_cuts_one_utterance_after_quiet():
    from freefall.live.local import Vad
    import array, math

    def tone(ms, amp, rate=16000):
        n = rate * ms // 1000
        return array.array("h", (int(amp * math.sin(i / 5)) for i in range(n))).tobytes()

    v = Vad()
    chunks = [tone(100, 50)] * 5 + [tone(100, 6000)] * 10 + [tone(100, 50)] * 8
    outs = [o for c in chunks if (o := v.feed(c, 16000))]
    assert len(outs) == 1 and 1.2 < len(outs[0]) / 32000 < 2.0  # pre-roll + speech + quiet
    v2 = Vad()  # a click is not a request
    assert not [o for c in [tone(100, 50)] * 3 + [tone(100, 6000)] + [tone(100, 50)] * 9 if (o := v2.feed(c, 16000))]


def test_heard_speech_becomes_a_request():
    async def run():
        async def stt(pcm, rate):
            return "open the calculator"

        b = LocalLiveBackend(stt=stt)
        await b.connect("", [ToolSpec("operate", "", {})])
        events = b.events()
        await b._heard(b"\0\0" * 100, 16000)
        kinds = [(await anext(events)).kind for _ in range(4)]
        assert kinds == ["activity", "transcript_in", "activity", "tool_call"]
        await b.close()

    asyncio.run(run())


def test_plan_parse_takes_lines_until_done():
    from freefall.live import owl_plan

    out = 'Sure:\n```\nopen "Calculator"\ntype "240*15%"\npress enter\ndone "It shows 36"\nclick @"x"\n```'
    lines, end, said = owl_plan.parse(out)
    assert lines == ['open "Calculator"', 'type "240*15%"', "press enter"] and end == "done" and said == "It shows 36"
    lines, end, _ = owl_plan.parse("1. open \"Edge\"\n2. press ctrl+l\nI think that's it")
    assert lines == ['open "Edge"', "press ctrl+l"] and end is None
    assert owl_plan.parse('fail "no such file"')[1:] == ("fail", "no such file")


def test_plan_names_skip_unnamed_elements():
    from freefall.live import owl_plan

    names = owl_plan.names_from([{"role": "button", "title": "Save"}, {"role": "pane"}, {"role": "button", "title": "Save"}])
    assert names == ["button 'Save' x2"]


def test_plan_parse_cleans_comments_results_and_semicolons():
    from freefall.live import owl_plan

    lines, end, _ = owl_plan.parse('click @"New Tab"  # Open a new tab\nclick @"a"  -> ok\nclick @"x; y"; press f2; type "a # b"')
    assert lines == ['click @"New Tab"', 'click @"a"', 'click @"x; y"', "press f2", 'type "a # b"'] and end is None


def test_plan_parse_splits_commands_run_together():
    from freefall.live import owl_plan

    lines, _, _ = owl_plan.parse('click @"Echo Zip Test"  press shift+f10  click @"Compress to"  type "a  press b"')
    assert lines == ['click @"Echo Zip Test"', "press shift+f10", 'click @"Compress to"', 'type "a  press b"']


def test_plan_parse_drops_words_after_a_target():
    from freefall.live import owl_plan

    lines, _, _ = owl_plan.parse('click @"Echo Zip Test" in the Documents folder\nclick @"a" right\nscroll @"list" 0 5')
    assert lines == ['click @"Echo Zip Test"', 'click @"a" right', 'scroll @"list" 0 5']


def test_plan_cloud_step_and_loop_guards():
    import asyncio

    from freefall.live import owl_plan
    from freefall.types import Frame

    class Fake:
        async def stream(self, messages, images=(), max_tokens=0):
            assert messages[0].role == "system" and "Request: zip it" in messages[1].content and images
            for part in ('click @"a"\nclick @"a"\n', 'press f2\ndone "ok"'):
                yield part

    frame = Frame(jpeg=b"", width=10, height=10, t=0.0)
    lines, end, said, _ = asyncio.run(owl_plan.next_cloud(owl_plan.Planner("zip it"), Fake(), frame, []))
    assert lines == ['click @"a"', "press f2"] and end == "done" and said == "ok"
    assert owl_plan.parse("wait")[:2] == ([], None)


def test_instant_command_runs_through_act_without_the_planner():
    # BRIEF-13: "scroll down" on the glasses must not wait for a cloud plan.
    from types import SimpleNamespace

    from freefall.capture.ring import FrameRing

    async def run():
        b = LocalLiveBackend()
        ring = FrameRing()
        ring.push(frame())
        b.host = SimpleNamespace(s=SimpleNamespace(ring=ring, state={"front_program": "msedge"}))
        await b.connect("", [ToolSpec("operate", "", {}), ToolSpec("act", "", {})])
        events = b.events()
        await b.send_text("press escape")
        ev = await anext(events)
        assert ev.name == "act" and ev.args["lines"] == ["press escape"]
        await b.send_tool_result(ev.call_id, "act", {"ok": True})
        assert (await anext(events)).text == "Done."
        assert (await anext(events)).kind == "turn_complete"
        await b.send_text("open Spotify")
        ev = await anext(events)
        assert ev.name == "act"
        await b.send_tool_result(ev.call_id, "act", {"ok": False, "error": "no such app"})
        ev = await anext(events)  # not what it seemed: the planner takes over
        assert ev.name == "operate" and ev.args == {"goal": "open Spotify"}
        await b.send_text("press escape")
        ev = await anext(events)
        await b.send_tool_result(ev.call_id, "act", {"ok": False, "error": "stopped by the user"})
        assert b._q.empty()  # stopped: no new work
        await b.send_text("scroll down")
        scroll = await anext(events)
        assert scroll.name == "act" and scroll.args["lines"] == ["scroll 1280 720 0 360"]
        assert scroll.args["lines"].source is ring.newest()
        await b.send_text("zip the folder")  # not instant
        assert (await anext(events)).name == "operate"
        await b.close()

    asyncio.run(run())


def test_early_transcript_is_used_and_dropped_when_speech_resumes():
    import array
    import math

    def tone(ms, amp, rate=16000):
        n = rate * ms // 1000
        return array.array("h", (int(amp * math.sin(i / 5)) for i in range(n))).tobytes()

    async def run(resume):
        calls = []

        async def stt(pcm, rate):
            calls.append(len(pcm))
            return "early" if len(calls) == 1 else "full"

        b = LocalLiveBackend(stt=stt)
        heard = []

        async def understand(text):
            heard.append(text)

        b.understand = understand
        chunks = [tone(100, 50)] * 5 + [tone(100, 6000)] * 6 + [tone(100, 50)] * 3
        if resume:
            chunks += [tone(100, 6000)] * 3
        chunks += [tone(100, 50)] * 8
        for c in chunks:
            await b.send_audio(c, 16000)
            await asyncio.sleep(0)
        for _ in range(20):
            await asyncio.sleep(0)
        return heard, calls

    heard, calls = asyncio.run(run(False))
    assert heard == ["early"] and len(calls) == 1
    heard, calls = asyncio.run(run(True))
    assert heard == ["full"]
