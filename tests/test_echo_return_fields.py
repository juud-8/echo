"""Echo: Return in a one-line Windows box only asks when it can send."""

from freefall.safety.gate import return_may_send


def test_flight_search_boxes_do_not_ask():
    for name in ("Where to?", "To", "From", "Departure date", "Check-in", "City"):
        assert not return_may_send({"role": "combobox", "title": name})
        assert not return_may_send({"role": "field", "title": name})


def test_message_password_and_payment_boxes_still_ask():
    for name in ("Type a message", "Ask Copilot", "Name", "Add a comment", "Password", "Card number", "Email"):
        assert return_may_send({"role": "field", "title": name})


def test_text_areas_still_ask():
    assert return_may_send({"role": "document", "title": "Notes"})


def test_mac_text_fields_unchanged():
    assert return_may_send({"role": "AXTextField", "title": "Search"})


def test_lines_after_an_open_wait_until_the_screen_is_clean():
    """2026-12-21: Notepad opened on an error box and the planned typing went into it."""
    import asyncio

    from freefall.live import agent as agent_mod
    from freefall.live.agent import LiveAgent
    from freefall.capture.ring import FrameRing

    ran = []

    async def run():
        a = LiveAgent.__new__(LiveAgent)

        class _S:
            capabilities = ("settled",)
            platform = "windows"
            state = {}

            def __init__(self):
                self.ring = FrameRing()

        a.s = _S()
        a.steer_notes = []

        async def nothing(*_a, **_k):
            return None

        async def not_clean(*_a, **_k):
            return False

        async def run_lines(chunk, *_a, **_k):
            ran.append(list(chunk))
            return {"ok": True, "done": [f"{c} (ok)" for c in chunk]}

        a.wait_voice = nothing
        a._settle_between_chunks = nothing
        a._opened_cleanly = not_clean
        a._run_lines = run_lines
        return await a._run_plan_lines(['open "Notepad"', 'type "1"', "press enter"])

    out = asyncio.run(run())
    assert ran == [['open "Notepad"']]
    assert out["replan"] is True and out["replan_note"] == agent_mod.OPEN_NOT_CLEAN


def test_update_requests_go_to_echo_itself():
    from freefall.live.local import classify_self_control
    from freefall.live.owl_plan import UPDATE_MARK, parse

    # Unmistakable: straight to Echo's updater.
    for t in ("update yourself", "Update Echo", "Is there an update for Echo?", "Can you update Echo please",
              "actualízate"):
        assert classify_self_control(t) == "update_echo", t
    # Could mean something else: the planner decides from the screen and the conversation.
    for t in ("update", "check for updates", "any updates?", "update it for me", "update Spotify",
              "open Notepad and update the list"):
        assert classify_self_control(t) is None, t
    assert parse("echo.update") == ([], "done", UPDATE_MARK)


def test_show_me_where_is_never_an_instant_open():
    from freefall.live.local import _SHOW_ME

    for t in ("Show me where to change the display scale", "Where is the Wi-Fi setting?", "how do I turn on night light",
              "muéstrame dónde está el brillo"):
        assert _SHOW_ME.search(t), t
    for t in ("Open the display settings", "open Spotify", "scroll down"):
        assert not _SHOW_ME.search(t), t
