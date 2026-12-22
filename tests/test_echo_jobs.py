"""Saved jobs: what counts as one, when it runs, and what happens when it cannot (2026-12-22)."""

import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from freefall import jobs
from freefall.activity import Activity

ALL, WORK = jobs.ALL, jobs.WORK


@pytest.mark.parametrize("said, what, days, at", [
    ("Every weekday at 8, open my mail and calendar.", "open my mail and calendar.", WORK, "08:00"),
    ("every weekday at eight thirty open my mail", "open my mail", WORK, "08:30"),
    ("Echo, every day at 5 close my browser", "close my browser", ALL, "17:00"),
    ("every day at 5 am, close my browser", "close my browser", ALL, "05:00"),
    ("every day at 05:00 close my browser", "close my browser", ALL, "05:00"),
    ("every evening at 8 back up my documents", "back up my documents", ALL, "20:00"),
    ("Every Monday and Thursday at 9 a.m.: open the budget sheet", "open the budget sheet", (0, 3), "09:00"),
    ("Every Sat, Sun, and Mon at 10:00 open the news", "open the news", (0, 5, 6), "10:00"),
    ("At 8 every weekday, open Outlook", "open Outlook", WORK, "08:00"),
    ("daily at noon, play some music", "play some music", ALL, "12:00"),
    ("On Mondays at half past nine open Teams", "open Teams", (0,), "09:30"),
    ("every friday at quarter to six, empty the recycle bin", "empty the recycle bin", (4,), "17:45"),
    ("Every weekday at 8 o'clock in the evening, open Netflix", "open Netflix", WORK, "20:00"),
    ("Please, every weekday at 12, tell me what's on my calendar", "tell me what's on my calendar", WORK, "12:00"),
    ("Open my mail and calendar at 8am every weekday", "Open my mail and calendar", WORK, "08:00"),
    ("open my mail every weekday at 8.", "open my mail", WORK, "08:00"),
    ("every night at 12 turn off the music", "turn off the music", ALL, "00:00"),
    ("every weekday open my mail", "open my mail", WORK, ""),
])
def test_requests_to_save(said, what, days, at):
    assert jobs.parse(said) == (what, days, at)


@pytest.mark.parametrize("said", [
    "Every Monday at 10 I have a standup, put it in my calendar",
    "Add a meeting every Monday at 10", "Send Dana an email that we meet every Tuesday at 3",
    "every time I open Chrome, mute the sound", "open every file at 8", "click every button at 9", "Every day is a good day",
    "every day at 25, open mail", "every weekday at 8.", "On Monday at 8, open my mail", "open my mail", "",
    "write 'every day at 8, open the door' in Notepad", "every weekday send the report", "select every other row at 8",
])
def test_ordinary_requests_stay_ordinary(said, tmp_path):
    assert jobs.parse(said) is None and jobs.take(said, tmp_path) is None


def test_saving_says_what_was_understood(tmp_path):
    monday = datetime(2026, 12, 21, 12, 0).timestamp()
    said = jobs.take("Every weekday at 5, open my mail and calendar.", tmp_path, now=monday)
    assert said == f"Saved. Every weekday at {jobs.clock('17:00')}: Open my mail and calendar. First time today."
    assert [(j.text, j.days, j.at, j.on) for j in jobs.every(tmp_path)] == [("Open my mail and calendar", WORK, "17:00", True)]
    assert "already" in jobs.take("every weekday at 5 open my mail and calendar", tmp_path)
    assert "What time" in (said := jobs.take("every day open my mail", tmp_path)).replace("At what", "What") and "every day at 8, open my mail" in said
    assert "one time" in jobs.take("every day at 8 and 5, open my mail", tmp_path)
    assert "won't save" in jobs.take("every day at 8, log in with the password hunter22", tmp_path)
    assert len(jobs.every(tmp_path)) == 1 and "hunter22" not in "".join(p.read_text() for p in tmp_path.iterdir())


def test_days_keep_their_capitals(tmp_path):
    said = jobs.take("every monday and thursday at 9 open the budget sheet", tmp_path)
    assert said.startswith(f"Saved. Every Monday and Thursday at {jobs.clock('09:00')}: Open the budget sheet.")


def test_without_a_place_to_keep_them_nothing_changes(monkeypatch):
    monkeypatch.delenv("ECHO_JOBS_DIR", raising=False)
    assert jobs.take("every weekday at 8, open my mail") is None


def test_a_broken_file_is_left_alone(tmp_path):
    jobs.take("every weekday at 8, open my mail", tmp_path)
    (tmp_path / "abcd.json").write_text("{not json")
    (tmp_path / "abce.json").write_text(json.dumps({"id": "abce", "text": "x y", "days": ["soon"], "at": "08:00"}))
    (tmp_path / "abcf.json").write_text(json.dumps({"id": "../../x", "text": "x y"}))
    assert len(jobs.every(tmp_path)) == 1 and (tmp_path / "abcd.json").exists()
    assert jobs.remove("../abcd", tmp_path) is False


def at(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi).timestamp()


def test_due_and_next():
    job = jobs.Job("Open my mail", WORK, "08:00", seen=at(2026, 12, 18, 9))  # a Friday, after 8
    assert jobs.due(job, at(2026, 12, 21, 7, 59)) == []
    assert jobs.due(job, at(2026, 12, 21, 8)) == [at(2026, 12, 21, 8)]
    assert jobs.due(job, at(2026, 12, 23, 12)) == [at(2026, 12, d, 8) for d in (21, 22, 23)]
    assert jobs.next_run(job, at(2026, 12, 18, 9)) == at(2026, 12, 21, 8)
    assert len(jobs.due(job, at(2027, 12, 1, 12))) <= 10  # a PC that was off for a year
    job.on = False
    assert jobs.due(job, at(2026, 12, 23, 12)) == [] and jobs.next_run(job, at(2026, 12, 21, 7)) is None


def test_every_day_of_a_year_has_one_run():
    """The days the clock changes too, wherever this PC is."""
    job = jobs.Job("x y", ALL, "02:30")
    t, runs = at(2026, 1, 1, 0), []
    for _ in range(365):
        job.seen = t
        t = jobs.next_run(job, t)
        runs.append(datetime.fromtimestamp(t).date())
    assert runs == [datetime(2026, 1, 1).date() + timedelta(days=i) for i in range(365)]


# ------------------------------------------------------------------ the brain: a spoken one
def test_a_spoken_schedule_is_saved_and_not_carried_out(tmp_path, monkeypatch):
    from freefall.live import local

    monkeypatch.setenv("ECHO_JOBS_DIR", str(tmp_path))
    session = local.LocalLiveBackend.__new__(local.LocalLiveBackend)
    said, called = [], []

    async def say(text, **_):
        said.append(text)

    async def call(name, args):
        called.append(name)

    session._say, session._call = say, call
    session._instant_lines = lambda goal: ["open Outlook"]
    asyncio.run(session._start("Every weekday at eight, open my mail and calendar."))
    assert said and said[0].startswith("Saved.") and not called
    asyncio.run(session._start("Open my mail and calendar"))
    assert called == ["act"] and len(said) == 1


# ------------------------------------------------------------------ the bridge: running them
if sys.platform != "win32":
    pytest.skip("the bridge runs on Windows", allow_module_level=True)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
pytest.importorskip("websockets")

import saved_jobs  # noqa: E402

EIGHT = at(2026, 12, 21, 8)  # a Monday


class Hub:
    def __init__(self, folder):
        self.busy = self.live_working = self.paused = False
        self.activity, self.sent, self.started, self.clients = Activity(folder / "activity"), [], [], {1}
        self.ff = SimpleNamespace(ready=asyncio.Event())
        self.ff.ready.set()
        self.answer = None

    async def broadcast(self, msg):
        self.sent.append(msg)

    async def panel_changed(self, tab):
        pass

    async def start_task(self, c, msg):
        if self.answer:
            await c.send(self.answer)
            return
        self.started.append(msg["text"])
        self.busy = True

    def notes(self):
        return [m["text"] for m in self.sent if m["type"] == "note"]


class World:
    def __init__(self, folder):
        self.hub, self.t, self.why, self.folder = Hub(folder), EIGHT - 3600, "", folder / "jobs"
        self.restart()

    def restart(self):
        self.s = saved_jobs.SavedJobs(self.hub, self.folder, lambda: self.why, lambda: self.t)

    def go(self, t):
        self.t = t
        asyncio.run(self.s.tick())

    def end(self, ok=True, result="Done."):
        self.hub.busy = False
        self.s.finished(ok, result)

    def add(self, text="Open my mail", days=WORK, at="08:00"):
        job, problem = jobs.add(text, days, at, self.folder)
        assert not problem
        job.seen = self.t
        jobs.save(job, self.folder)
        return job

    def job(self):
        return jobs.every(self.folder)[0]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_it_runs_once_at_its_time(world):
    world.add()
    world.go(EIGHT - 5)
    assert world.hub.started == []
    world.go(EIGHT + 3)
    assert world.hub.started == ["Open my mail"] and "Move the mouse to stop me" in world.hub.notes()[0]
    world.end(result="Outlook is open.")
    world.go(EIGHT + 10)
    world.restart()
    world.go(EIGHT + 60)
    assert world.hub.started == ["Open my mail"]
    assert (world.job().ok, world.job().result) == (True, "Outlook is open.")
    world.go(EIGHT + 86400 + 1)
    assert len(world.hub.started) == 2


def test_it_does_not_take_the_mouse_while_the_pc_is_in_use(world):
    world.add()
    world.why = "you were using the PC"
    for s in range(0, 600, 5):
        world.go(EIGHT + s)
    assert world.hub.started == [] and len(world.hub.notes()) == 1 and "leave the mouse and keyboard alone" in world.hub.notes()[0]
    row = world.s.tab()["rows"][0]
    assert row["sub"] == f"Every weekday at {jobs.clock('08:00')} · next tomorrow"
    assert row["tone"] == "wait" and [b["label"] for b in row["buttons"]] == ["Start now", "Skip", "Remove"]
    world.why = ""
    world.go(EIGHT + 605)
    assert world.hub.started == ["Open my mail"]


def test_a_run_that_never_got_its_turn_is_missed_and_not_made_up_for(world):
    world.add()
    world.why = "you were using the PC"
    world.go(EIGHT)
    world.go(EIGHT + saved_jobs.LATE + 1)
    world.why = ""
    world.go(EIGHT + saved_jobs.LATE + 6)
    world.go(EIGHT + 7200)
    assert world.hub.started == []
    assert [n for n in world.hub.notes() if n.startswith("I missed")] == [
        f"I missed “Open my mail” at {jobs.clock('08:00')}: you were using the PC. You can run it now in Saved jobs."]
    [row] = world.hub.activity.rows()
    assert row["ok"] is False and "Missed today" in row["result"] and row["by"] == "schedule"
    assert world.s.tab()["rows"][0]["tone"] == "bad"


def test_a_pc_that_was_off_reports_it_when_somebody_is_there(world):
    world.add()
    world.hub.clients = set()
    world.restart()
    world.go(at(2026, 12, 23, 11))  # Wednesday
    assert world.hub.started == [] and world.hub.notes() == []
    world.hub.clients = {1}
    world.go(at(2026, 12, 23, 11) + 5)
    world.go(at(2026, 12, 23, 11) + 10)
    assert len(world.hub.notes()) == 1 and saved_jobs.OFF in world.hub.notes()[0]
    [row] = world.hub.activity.rows()
    assert "3 runs in all" in row["result"]
    world.go(at(2026, 12, 24, 8) + 1)
    assert world.hub.started == ["Open my mail"]  # and the next one runs as planned


def test_a_little_late_after_a_restart_still_runs(world):
    world.add()
    world.restart()
    world.go(EIGHT + 5 * 60)
    assert world.hub.started == ["Open my mail"]


def test_two_at_the_same_time_take_turns(world):
    world.add("Open my mail")
    world.add("Open my calendar")
    world.go(EIGHT)
    world.go(EIGHT + 5)
    assert len(world.hub.started) == 1
    world.end()
    world.go(EIGHT + 10)
    assert sorted(world.hub.started) == ["Open my calendar", "Open my mail"]


def test_one_that_cannot_start_says_why(world):
    world.add()
    world.hub.answer = {"type": "task.done", "id": "x", "ok": False, "summary": "I need an Anthropic API key to do that."}
    world.go(EIGHT)
    assert world.job().ok is False and "API key" in world.job().result and "API key" in world.hub.notes()[-1]
    assert world.hub.activity.rows()[0]["ok"] is False
    world.go(EIGHT + 5)
    assert len(world.hub.activity.rows()) == 1  # said once


def press(world, label, row=0):
    b = next(b for b in world.s.tab()["rows"][row]["buttons"] if b["label"] == label)
    me = SimpleNamespace(sent=[])

    async def send(m):
        me.sent.append(m)

    me.send = send
    assert asyncio.run(world.s.handle(me, b["send"]["type"], b["send"]))
    return me.sent


def test_the_buttons(world):
    world.add()
    press(world, "Pause")
    world.go(EIGHT)
    assert world.hub.started == [] and "paused" in world.s.tab()["rows"][0]["sub"]
    world.t = EIGHT + 60
    press(world, "Turn on")
    world.go(EIGHT + 65)
    assert world.hub.started == [] and world.hub.activity.rows() == []  # what was due while paused is not a missed run
    press(world, "Run now")
    assert world.hub.started == ["Open my mail"] and [b["label"] for b in world.s.tab()["rows"][0]["buttons"]] == ["Pause", "Remove"]
    world.end()
    world.why = "you were using the PC"
    world.go(EIGHT + 86400)
    press(world, "Skip")
    world.go(EIGHT + 86400 + 7200)
    assert len(world.hub.started) == 1 and world.hub.activity.rows() == []
    remove = next(b for b in world.s.tab()["rows"][0]["buttons"] if b["label"] == "Remove")
    assert remove["sure"]
    press(world, "Remove")
    assert world.s.tab()["rows"] == [] and world.s.tab()["empty"]


def test_start_now_does_not_run_it_a_second_time(world):
    world.add()
    world.why = "you were using the PC"
    world.go(EIGHT)
    press(world, "Start now")
    world.end()
    world.why = ""
    world.go(EIGHT + 5)
    assert world.hub.started == ["Open my mail"]


def test_a_finished_request_can_be_saved_for_a_tap(world):
    world.hub.activity.begin("Open my mail and calendar", "phone")
    row = world.hub.activity.end(True, "Done.")
    me = SimpleNamespace(sent=[])

    async def send(m):
        me.sent.append(m)

    me.send = send
    asyncio.run(world.s.handle(me, "job.save", {"t": row["t"]}))
    assert "Saved" in me.sent[0]["text"] and world.job().at == "" and world.s.tab()["rows"][0]["sub"] == "When you tap Run now"
    world.go(EIGHT + 9 * 86400)
    assert world.hub.started == []
    world.hub.activity.begin("Log in with the password hunter22", "pc")
    row = world.hub.activity.end(True, "Done.")
    asyncio.run(world.s.handle(me, "job.save", {"t": row["t"]}))
    assert "can't save" in me.sent[-1]["text"] and len(jobs.every(world.folder)) == 1


def test_in_use_answers_on_this_pc():
    assert saved_jobs.in_use() in ("", "you were using the PC", "the PC was locked", "something was on the full screen")
