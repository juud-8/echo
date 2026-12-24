"""Echo: "show me how to ...": it points at one control at a time and the user does it."""
import asyncio
from types import SimpleNamespace

import pytest

from freefall.capture.ring import FrameRing
from freefall.live import coach
from freefall.live.agent import LiveAgent
from freefall.live.resolve import Resolver
from freefall.server.session import Session
from freefall.types import Frame

NEW = {"role": "button", "title": "New", "x": 100, "y": 40, "w": 60, "h": 24, "enabled": True}
FOLDER = {"role": "menuitem", "title": "Folder", "x": 110, "y": 80, "w": 120, "h": 24, "enabled": True}


class Cloud:
    name = "scripted"

    def __init__(self, *lines):
        self.lines, self.seen = list(lines), []

    async def stream(self, msgs, images=(), max_tokens=0, thinking=None):
        self.seen.append((msgs[-1].content, len(images)))
        line = self.lines.pop(0)
        if isinstance(line, Exception):
            raise line
        yield line


class Screen:
    """The session as the coach sees it. `user` holds what the user does after each drawing."""

    def __init__(self, user=(), caps=("user.watch", "draw")):
        self.cfg = SimpleNamespace(resume_after_idle_s=0.0, early_start="off", stt_early="off", data_dir="")
        self.clock = SimpleNamespace(now=lambda: 1.0)
        self.ring = FrameRing()
        self.ring.push(Frame(b"\xff\xd8\xff\xd9", 1280, 720, 1.0))
        self.state = {"front_program": "explorer", "front_title": "Documents"}
        self.capabilities, self.user_watch, self.status = set(caps), None, ""
        self.user, self.sent, self.watched = list(user), [], []

    async def emit(self, kind, **data):
        self.sent.append((kind, data))
        if kind == "ink.draw" and data["shape"] == "note" and self.user:
            for did in self.user.pop(0):
                if "after" in did:  # seconds
                    asyncio.get_running_loop().call_later(did["after"], self.user_watch, {k: v for k, v in did.items() if k != "after"})
                else:
                    self.user_watch(did)

    async def label(self, label, detail=None):
        self.sent.append(("label", {"label": label, "detail": detail}))

    async def watch_user(self, to, task=""):
        self.user_watch = to
        self.watched.append(to is not None)

    def notes(self):
        return [d["params"] for k, d in self.sent if k == "ink.draw" and d["shape"] == "note"]


def click(title, role="button", **more):
    return [{"did": "click", "role": role, "title": title, **more}]


def teach(screen, cloud, goal="show me how to make a folder", names=(NEW, FOLDER)):
    async def go():
        async def table():
            return list(names)  # as it is now

        agent = LiveAgent(screen, SimpleNamespace(max_fps=1.0), resolver=Resolver(table, None, screen.ring.newest), decider=None)
        agent._plan_cloud_provider = lambda: cloud
        agent._planner_key_missing = lambda c: False

        async def never(*a, **k):
            raise AssertionError("the coach must never act")

        agent._run_plan_lines = agent._run_lines = never
        return await coach.run(agent, goal, [], lambda text, ok=False, final=False: {"ok": ok, "summary": text, "final": final})

    return asyncio.run(asyncio.wait_for(go(), 30))


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(coach, "QUIET_ELSE_S", 0.05)
    monkeypatch.setattr(coach, "QUIET_S", {"typed": 0.1})


@pytest.mark.parametrize("goal,yes", [
    ("Show me how to make a folder", True), ("hey, show me how do I export this", True), ("walk me through the setup", True),
    ("guide me through changing the font", True), ("teach me to use styles in Word", True), ("muéstrame cómo guardar", True),
    ("show me the steps to add a printer", True),
    ("show me where the export button is", False), ("show me how much this costs", False), ("show me my downloads", False),
    ("make a folder", False), ("how do I export this?", False), ("open Spotify\nshow me how to", False),
])
def test_only_a_request_to_be_taught_is_taught(goal, yes):
    assert coach.wants(goal) is yes


def test_it_points_waits_for_the_user_and_goes_on():
    s = Screen(user=[click("New"), click("Folder", "menuitem"), [{"did": "typed", "role": "field", "title": "Name"}, {"did": "keys", "keys": "enter"}]])
    c = Cloud('show @"New" "Click New"', 'show @"Folder" "Choose Folder"', 'say "Type a name and press Enter"', 'done "You made a folder."')
    out = teach(s, c)
    assert out == {"ok": True, "summary": "You made a folder.", "final": False, "answered": True}
    first, second, third = s.notes()
    assert first["text"] == "1. Click New" and first["box"] == [100, 40, 60, 24]
    assert second["text"] == "2. Choose Folder" and third["text"] == "3. Type a name and press Enter" and "box" not in third
    # Each look knows what the user did, and comes with a picture.
    assert all(n == 1 for _, n in c.seen)
    assert 'the user clicked the button "New"' in c.seen[1][0]
    assert 'typed something in the field "Name", then pressed enter' in c.seen[3][0]
    # Nothing but drawings and labels went out, and at the end the note is gone and nobody is watched.
    assert {k for k, _ in s.sent} == {"ink.draw", "label", "computer.label.updated"}
    assert [d["shape"] for k, d in s.sent if k == "ink.draw"][-1] == "note_hide"
    assert s.watched == [True, False] and s.user_watch is None


def test_a_step_to_type_waits_for_the_typing_after_the_click():
    """2026-12-22: it looked again 0.6 s after the click into the field, before anybody could type."""
    typed = {"did": "typed", "role": "field", "title": "Your name", "after": 0.4}
    s = Screen(user=[[*click("Your name", "field"), typed], click("New")])
    c = Cloud('show @"New" "Type your name here"', 'show @"New" "Click New"', 'done "Done."')
    assert teach(s, c)["ok"] and len(c.seen) == 3
    assert 'clicked the field "Your name", then typed something in the field "Your name"' in c.seen[1][0]


@pytest.mark.parametrize("step,types", [
    ("Type your name here", True), ("Click the Your name field and type your name", True), ("In the box, enter your city", True),
    ("Escribe tu nombre", True), ("Click Four to enter the second digit of 34", False), ("Click Write", False), ("Press Enter", False),
])
def test_only_a_step_that_says_to_type_waits_for_typing(step, types):
    assert bool(coach._TYPING.search(step)) is types


def test_a_step_it_took_back_is_not_shown():
    """2026-12-22, Claude: the same button again, "Wait, I need to correct myself: ...", then the right one."""
    wrong, right = 'show @"One" "Click Multiply by"', 'show @"Multiply by" "Click Multiply by"'
    assert coach.parse(f"{wrong}\n\nWait, I need to correct myself: One is done.\n\n{right}") == ("show", "Multiply by", "Click Multiply by")
    # Two steps in one answer: the first one first.
    assert coach.parse(f"{wrong}\n{right}")[1] == "One" and coach.parse(f"{wrong}\n\n{right}")[1] == "One"
    # Words after the only step change nothing.
    assert coach.parse(f"{right}\nThat gives the sign.")[1] == "Multiply by"


def test_done_with_something_left_to_do_is_one_more_step():
    """2026-12-22, Claude: done "A new folder was created; type Trip and press Enter to name it."."""
    s = Screen(user=[click("New"), [{"did": "typed", "role": "field", "title": "Name"}, {"did": "keys", "keys": "enter"}]])
    c = Cloud('show @"New" "Click New"', 'done "A folder was made; type Trip and press Enter to name it."', 'say "Type Trip, then press Enter"', 'done "The folder is called Trip."')
    assert teach(s, c)["summary"] == "The folder is called Trip."
    assert "done means that nothing is left" in c.seen[2][0]
    # It is asked once: a planner that insists is believed.
    s = Screen(user=[click("New")])
    c = Cloud('show @"New" "Click New"', *['done "Made. Press Enter to close it."'] * 2)
    assert teach(s, c)["ok"] and len(c.seen) == 3


@pytest.mark.parametrize("text,left", [
    ("A new folder was created; type Trip and press Enter to name it.", True), ("Now click Save.", True), ("Press Enter to finish.", True),
    ("The folder Trip is created here, and its name is set.", False), ("Calculator shows 408, which is 12 times 34.", False),
    ("Your draft is saved; the button now says Saved.", False), ("You made a folder. Next time, Ctrl+Shift+N does the same.", False),
])
def test_what_counts_as_something_left_to_do(text, left):
    assert bool(coach._LEFT.search(text)) is left


def test_what_was_typed_is_not_in_what_is_new():
    names = [{**NEW, "role": "field", "title": "Your name", "value": ""}]
    s = Screen(user=[[{"did": "typed", "role": "field", "title": "Your name"}]])
    c = Cloud('show @"Your name" "Type your name"', 'done "Done."')
    show = s.emit

    async def emit(kind, **data):
        await show(kind, **data)
        if kind == "ink.draw" and data["shape"] == "note":
            names[0] = {**names[0], "value": "Ana"}

    s.emit = emit
    teach(s, c, names=names)
    assert "Ana" not in c.seen[1][0][c.seen[1][0].index("So far"):]


def test_it_says_what_is_new_on_the_screen():
    """2026-12-22: after "Click New" the menu was open, and Claude asked for the same click again, which closed it."""
    names = [NEW]
    s = Screen(user=[click("New"), click("Folder", "menuitem")])
    c = Cloud('show @"New" "Click New"', 'show @"Folder" "Choose Folder"', 'done "Done."')
    show = s.emit

    async def emit(kind, **data):
        await show(kind, **data)
        if kind == "ink.draw" and data["shape"] == "note" and len(names) == 1:
            names.append(FOLDER)

    s.emit = emit
    assert teach(s, c, names=names)["ok"]
    assert "New on the screen since that step: menuitem 'Folder'" in c.seen[1][0]
    assert "New on the screen" not in c.seen[0][0] and "New on the screen" not in c.seen[2][0]


def test_the_step_shows_in_the_app_too():
    s = Screen(user=[click("New")])
    teach(s, Cloud('show @"New" "Click New"', 'done "Done."'))
    assert ("computer.label.updated", {"label": "Waiting for you", "detail": "Step 1: Click New"}) in s.sent
    # "Working" would hide the cursor the user has to click with.
    assert not [d for k, d in s.sent if k in ("label", "computer.label.updated") and "Working" in d.values()]


def test_the_same_step_keeps_its_number_when_the_user_did_something_else():
    s = Screen(user=[click("View"), click("New")])
    teach(s, Cloud('show @"New" "Click New"', 'show @"New" "Click New"', 'done "Done."'))
    assert [n["text"] for n in s.notes()] == ["1. Click New", "1. Click New"]


def test_a_control_that_is_not_there_is_never_pointed_at():
    s = Screen(user=[[{"did": "keys", "keys": "ctrl+shift+n"}]])
    c = Cloud('show @"Zebra crossing" "Click it"', 'say "Press Ctrl+Shift+N"', 'done "Done."')
    assert teach(s, c)["ok"]
    assert "Zebra crossing" in c.seen[1][0] and [n["text"] for n in s.notes()] == ["1. Press Ctrl+Shift+N"]


def test_it_never_asks_for_a_password():
    s = Screen(user=[[{"did": "typed", "role": "field", "secure": True}]])
    c = Cloud('say "Type your password here"', 'done "You are in."')
    teach(s, c)
    assert s.notes()[0]["text"] == "1. Fill this in yourself, then go on."
    assert "typed something in a password field" in c.seen[1][0]


def test_nobody_there_ends_it(monkeypatch):
    monkeypatch.setattr(coach, "IDLE_S", 0.3)
    s = Screen()
    out = teach(s, Cloud('show @"New" "Click New"'))
    assert out["ok"] and "stop here" in out["summary"] and s.watched[-1] is False


def test_questions_refusals_and_nonsense():
    assert teach(Screen(), Cloud('ask "Which folder?"'))["summary"] == "Needs you: Which folder?"
    out = teach(Screen(), Cloud('fail "This app has no export."'))
    assert not out["ok"] and out["final"] and out["summary"] == "This app has no export."
    out = teach(Screen(), Cloud("hm", "well", 'click @"New"'))
    assert not out["ok"] and out["final"]


def test_a_lesson_has_a_ceiling(monkeypatch):
    monkeypatch.setattr(coach, "LOOKS", 4)
    s = Screen(user=[click("New")] * 9)
    c = Cloud(*['show @"New" "Click New"'] * 9)
    assert not teach(s, c)["ok"] and len(c.seen) == 4


def test_stop_clears_the_screen():
    async def go():
        s = Screen()

        async def table():
            return [NEW]

        agent = LiveAgent(s, SimpleNamespace(max_fps=1.0), resolver=Resolver(table, None, s.ring.newest), decider=None)
        agent._plan_cloud_provider = lambda: Cloud('show @"New" "Click New"')
        agent._planner_key_missing = lambda c: False
        job = asyncio.create_task(coach.run(agent, "show me how to", [], lambda *a: {}))
        while not s.notes():
            await asyncio.sleep(0.01)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert s.sent[-1] == ("ink.draw", {"shape": "note_hide", "params": {"id": "coach"}}) and s.watched == [True, False]

    asyncio.run(go())


def test_an_older_driver_keeps_the_single_note():
    agent = SimpleNamespace(s=Screen(caps=("draw",)), resolver=object())
    assert not coach.can(agent)
    agent.s = Screen()
    assert coach.can(agent)
    agent.s.user_watch = print  # it is watching a task already
    assert not coach.can(agent)


@pytest.mark.parametrize("box", [(100, 40, 60, 24), (1180, 40, 60, 24), (0, 0, 1280, 30), (0, 690, 1280, 30), (0, 0, 1280, 720)])
def test_the_note_is_beside_the_control(box):
    x, y, ax, ay = coach.place(box, (1280, 720))
    assert 0 <= x < 1280 and 0 <= y < 720 and 0 <= ax < 1280 and 0 <= ay < 720
    if box[2:] != (1280, 720):
        assert not (box[0] <= x <= box[0] + box[2] and box[1] <= y <= box[1] + box[3])


def test_the_session_passes_on_only_what_it_knows():
    got = []
    s = SimpleNamespace(state={}, user_watch=got.append)
    Session.user_did(s, {"did": "typed", "role": "field", "title": "Card number", "secure": True, "text": "4111", "vk": 52})
    Session.user_did(s, {"did": "click", "title": "Save\nas", "role": "button", "right": "yes", "program": "notepad"})
    assert got == [{"did": "typed", "secure": True, "role": "field"},
                   {"did": "click", "title": "Save as", "role": "button", "program": "notepad"}]
    with pytest.raises(ValueError):
        Session.user_did(s, {"did": "screenshot"})
    s.user_watch = None
    Session.user_did(s, {"did": "click"})  # nobody watches: nothing happens
    assert len(got) == 2
