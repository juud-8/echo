"""Echo: the Live session is set up like Skydive's single watching model."""

from freefall.live import TOOLS
from freefall.live.agent import LIVE_PROMPT
from freefall.live.gemini import GeminiLiveBackend
from freefall.providers.gemini_live import build_setup_message


def _setup():
    b = GeminiLiveBackend(api_key="k")
    return build_setup_message("gemini-4-live", b.config, system_instruction="sys", tools=TOOLS)["setup"]


def test_search_high_detail_fast_thinking():
    s = _setup()
    assert {"googleSearch": {}} in s["tools"]
    g = s["generationConfig"]
    assert g["mediaResolution"] == "MEDIA_RESOLUTION_HIGH"
    assert g["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}


def test_acting_tools_wait_for_their_result():
    decls = {d["name"]: d for d in s["functionDeclarations"]} if (s := _setup()["tools"][0]) else {}
    assert decls["act"]["behavior"] == "BLOCKING"
    assert "find" not in decls  # Echo: act finds targets itself
    assert "check" not in decls


def test_prompt_has_no_safety_waits_and_learns_unknown_apps():
    assert "never wait" in LIVE_PROMPT
    assert "documentation" in LIVE_PROMPT
    assert "wait 300" not in LIVE_PROMPT


def test_a_finished_action_gets_its_frame_at_once():
    from types import SimpleNamespace

    from freefall.live.agent import RESULT_GAP_S, LiveAgent

    a = SimpleNamespace(frame_gap=lambda: 1.0, last_tool_t=10.0)
    assert LiveAgent.result_gap(a, last_sent_clock=9.0) == RESULT_GAP_S
    assert LiveAgent.result_gap(a, last_sent_clock=11.0) == 1.0


def _agent():
    import asyncio
    from types import SimpleNamespace

    from freefall.live.agent import LiveAgent

    sent = []

    class Backend:
        async def send_text(self, text):
            sent.append(text)

    a = LiveAgent.__new__(LiveAgent)
    a.s = SimpleNamespace(clock=SimpleNamespace(now=lambda: 100.0))
    a.backend, a.tasks, a.trace, a.closed = Backend(), set(), [], False
    a.last_voice_t, a.job_open, a.nudges, a._nudge_task = 0.0, False, 0, None
    return a, sent, asyncio


def test_quiet_before_done_gets_told_to_go_on(monkeypatch):
    import freefall.live.agent as mod

    monkeypatch.setattr(mod, "NUDGE_AFTER_S", 0)
    a, sent, asyncio = _agent()

    async def run():
        a.open_job()
        a.schedule_nudge()
        await a._nudge_task
        assert sent == [mod.NUDGE_TEXT] and a.nudges == 1

    asyncio.run(run())


def test_no_nudge_after_done_or_past_the_cap(monkeypatch):
    import freefall.live.agent as mod

    monkeypatch.setattr(mod, "NUDGE_AFTER_S", 0)
    a, sent, asyncio = _agent()

    async def run():
        a.open_job()
        a.job_open = False  # done was called
        a.schedule_nudge()
        assert a._nudge_task is None
        a.open_job()
        a.nudges = mod.MAX_NUDGES
        a.schedule_nudge()
        assert a._nudge_task is None and sent == []

    asyncio.run(run())


def test_finished_reports_end_the_request_progress_does_not():
    from freefall.live.agent import reports_done

    for t in ("I've renamed Echo Rename Test txt to Echo Renamed txt.", "The Eiffel Tower is 330 metres.",
              "Right now, 100 US dollars is worth approximately 93 euros.", "Done, the folder is created."):
        assert reports_done(t), t
    for t in ("Opening display settings.", "Let me find the Documents folder.", "I'll open File Explorer.", "",
              "I opened File Explorer.", "I clicked the file.", "It failed to find Rename.", "I haven't created it yet."):
        assert not reports_done(t), t


def test_known_folder_requests_open_the_folder_first():
    from freefall.live.agent import folder_hint

    assert 'open "Desktop"' in folder_hint("Create a new folder on my Desktop called Echo Test")
    assert 'open "Documents"' in folder_hint("In my documents folder, rename a file")
    assert folder_hint("What is 15 percent of 240?") == ""
    assert folder_hint("Play some music on YouTube") == ""
    assert 'open "Downloads"' in folder_hint("Move the PDF from my Downloads to the Desktop")


def test_done_is_refused_while_the_screen_lacks_the_result():
    import asyncio

    from freefall.live import agent as A

    a, _, _ = _agent()
    a.last_act_t, a.job_t, a.done_refusals, a.job_open = 5.0, 1.0, 0, True
    a.agent_text = ""

    async def doubt(summary):
        return 0.1

    a._screen_shows_done = doubt
    r = asyncio.run(a.tool_done("made the zip"))
    assert r["ok"] is False and a.job_open
    a.done_refusals = A.MAX_DONE_REFUSALS  # the decider can be wrong: it gives way after that
    emitted = []

    async def emit(*args, **kw):
        emitted.append(kw)

    a.s.emit = emit
    r = asyncio.run(a.tool_done("made the zip"))
    assert r["ok"] is True and not a.job_open
    # ...but it still checks, and an unconfirmed result is never reported as done.
    assert r["unverified"] is True and "could not confirm" in r["note"]
    assert emitted[-1]["text"].startswith("Not confirmed")

    async def sure(summary):
        return 0.9

    a._screen_shows_done = sure
    a.job_open, a.last_act_t, a.job_t = True, 9.0, 1.0
    assert "unverified" not in asyncio.run(a.tool_done("made the zip"))

    # A check that could not run is not success (BRIEF-13): finish, but say "not confirmed".
    async def blind(summary):
        return None

    a.decider = object()
    a._screen_shows_done = blind
    a.job_open, a.last_act_t, a.job_t, a.done_refusals = True, 12.0, 1.0, 0
    assert asyncio.run(a.tool_done("made the zip"))["unverified"] is True

    # The doubtful band (0.3-0.5) no longer passes as done.
    async def unsure(summary):
        return 0.4

    a._screen_shows_done = unsure
    a.job_open, a.last_act_t, a.job_t, a.done_refusals = True, 15.0, 1.0, 0
    assert asyncio.run(a.tool_done("made the zip"))["ok"] is False


def test_explorer_rename_never_doubles_the_extension():
    from freefall.live.agent import rename_fix

    shown = rename_fix(["press f2", 'type "Echo Renamed.txt"', "press enter"], "", False)
    assert shown == ["press f2", "press ctrl+a", 'type "Echo Renamed.txt"', "press enter"]
    assert rename_fix(['type "Echo Renamed.txt"'], "press f2", True) == ['type "Echo Renamed"']
    assert rename_fix(['type "hello.txt"'], "click 10 10", False) == ['type "hello.txt"']  # not a rename
    assert rename_fix(['type "Echo Renamed"'], "press f2", False) == ['type "Echo Renamed"']
