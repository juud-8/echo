"""Requests from the phone, and what the bridge tells a caller without its token (2026-12-21)."""

import asyncio
import json
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
pytest.importorskip("websockets")
if sys.platform != "win32":
    pytest.skip("the bridge runs on Windows", allow_module_level=True)

import bridge  # noqa: E402


class Caller:
    def __init__(self, local=False):
        self.local, self.sent = local, []

    async def send(self, msg):
        self.sent.append(msg)


@pytest.fixture
def hub(monkeypatch, tmp_path):
    h = bridge.Hub.__new__(bridge.Hub)
    h.clients, h.started = [], []
    h.task_id = h.task = None
    h.live_working = h.paused = False
    h._live_idle = None
    h.last_say = ""
    h.activity = bridge.panel.activity.Activity(tmp_path / "activity")
    h.jobs = bridge.saved_jobs.SavedJobs(h, tmp_path / "jobs", busy_with=lambda: "")
    h.projects = bridge.project_jobs.Projects(h, tmp_path / "projects")
    h.local_model = SimpleNamespace(start=lambda *a: None)

    class Brain:
        live, quiet, task_running, voice, recording = True, False, False, False, False

        async def send(self, op):
            h.started.append(op["text"])
            return True

    h.ff = Brain()
    monkeypatch.setattr(bridge, "history", lambda *a, **k: None)
    monkeypatch.setattr(h, "_quiet_hold", lambda *a: None, raising=False)
    return h


def ask(hub, caller, *requests):
    async def go():
        for tid, text in requests:
            await hub.start_task(caller, {"type": "task.start", "id": tid, "text": text})

    asyncio.run(go())


def test_two_similar_requests_from_the_phone_are_two_requests(hub):
    phone = Caller()
    ask(hub, phone, ("a", "Move photo 1 to Pictures"))
    asyncio.run(hub.on_ff_event({"ev": "transcript", "role": "agent", "text": "Done."}))  # the first one is finished
    ask(hub, phone, ("b", "Move photo 2 to Pictures"))
    assert hub.started == ["Move photo 1 to Pictures", "Move photo 2 to Pictures"]
    assert not any(m["type"] == "task.done" for m in phone.sent)  # it said "Done." and did nothing


def test_one_request_sent_twice_runs_once_and_claims_nothing(hub):
    phone = Caller()
    ask(hub, phone, ("a", "Open Notepad"), ("a", "Open Notepad"), ("b", " open  notepad"))
    assert hub.started == ["Open Notepad"]
    assert not any(m["type"] == "task.done" for m in phone.sent)


def test_the_same_request_a_little_later_runs_again(hub, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(bridge.time, "monotonic", lambda: now[0])
    ask(hub, Caller(), ("a", "next slide"))
    now[0] += bridge.DOUBLE_TAP_S + 0.1
    ask(hub, Caller(), ("b", "next slide"))
    assert hub.started == ["next slide"] * 2


def test_asking_twice_on_the_pc_always_means_it(hub):
    ask(hub, Caller(local=True), ("a", "next slide"), ("b", "next slide"))
    assert hub.started == ["next slide"] * 2


def replies(hub, phone, *events):
    async def go():
        async def broadcast(msg):
            await phone.send(msg)

        hub.broadcast = broadcast
        for ev in events:
            await hub.on_ff_event(ev)

    asyncio.run(go())
    return [(m["ok"], m["summary"]) for m in phone.sent if m["type"] == "task.done"]


def test_the_phone_hears_that_a_request_failed(hub):
    """Every request in Live ended as ok, also one that did not work (found by tests/desktop)."""
    phone = Caller()
    ask(hub, phone, ("a", "Tidy up my notes"))
    hub.live_working = True
    said = "Claude declined this request, so I stopped."
    assert replies(hub, phone, {"ev": "transcript", "role": "agent", "text": said, "ok": False}) == [(False, said)]


def test_the_phone_hears_the_answer_once(hub):
    phone = Caller()
    ask(hub, phone, ("a", "What is 12 times 34?"))
    hub.live_working = True
    assert replies(hub, phone, {"ev": "transcript", "role": "agent", "text": "408", "ok": True}) == [(True, "408")]


def test_health_does_not_name_the_pc(hub):
    hub.token = "t"
    reply = hub.process_request(None, SimpleNamespace(path="/health", headers={}))
    body = json.loads(reply.body)
    assert body["ok"] is True and body["version"] == bridge.VERSION
    assert socket.gethostname().lower() not in reply.body.decode().lower()


# ---------------------------------------------------------------- the activity list (2026-12-22)

def panel_of(hub, caller, *messages):
    async def go():
        for m in messages:
            assert await bridge.panel.handle(hub, caller, m["type"], m)

    asyncio.run(go())
    return next(m for m in reversed(caller.sent) if m["type"] == "panel")


def hears(hub, *events):
    async def go():
        for ev in events:
            await hub.on_ff_event(ev)

    asyncio.run(go())


def test_a_request_shows_up_with_how_it_went_and_where_it_came_from(hub):
    phone = Caller()
    hub.clients.append(phone)
    ask(hub, phone, ("a", "Open my calendar"))
    hears(hub, {"ev": "transcript", "role": "user", "text": "Open my calendar"},  # the brain says it back
          {"ev": "transcript", "role": "agent", "text": "Your calendar is open."})
    assert {"type": "panel.changed", "tab": "activity"} in phone.sent
    ask(hub, Caller(local=True), ("b", "Open the garage"))
    hears(hub, {"ev": "transcript", "role": "agent", "text": "I can't open the garage.", "ok": False})
    rows = panel_of(hub, phone, {"type": "panel.get", "tab": "activity"})["rows"]
    assert [(r["text"], r["sub"], r["tone"]) for r in rows] == [
        ("Open the garage", "I can't open the garage.", "bad"), ("Open my calendar", "Your calendar is open.", "ok")]
    assert "from your phone" in rows[1]["about"] and "from your phone" not in rows[0]["about"]


def test_talk_that_is_not_for_echo_is_not_kept(hub):
    hears(hub, {"ev": "transcript", "role": "user", "text": "She told me about her surgery"},
          {"ev": "transcript", "role": "user", "text": "and then we had lunch"},
          {"ev": "transcript", "role": "agent", "text": bridge.NOT_FOR_ME})
    assert hub.activity.open is None and hub.activity.rows() == [] and not hub.activity.path.exists()


def test_a_stopped_request_says_so(hub):
    ask(hub, Caller(), ("a", "Rename all my files"))
    hears(hub, {"ev": "stopped"})
    assert [(r["ok"], r["result"]) for r in hub.activity.rows()] == [(False, "Stopped.")]


def test_the_limit_and_the_clear_button_work_from_the_panel(hub):
    me = Caller()
    hub.clients.append(me)
    ask(hub, Caller(), ("a", "Open Notepad"))
    hears(hub, {"ev": "transcript", "role": "agent", "text": "Done."})
    shown = panel_of(hub, me, {"type": "panel.get", "tab": "activity"})
    assert [c["label"] for c in shown["chips"]["options"] if c["on"]] == ["Off"]
    one = next(c for c in shown["chips"]["options"] if c["label"] == "$1")
    shown = panel_of(hub, me, one["send"], {"type": "panel.get"})
    assert [c["label"] for c in shown["chips"]["options"] if c["on"]] == ["$1"] and "of $1.00" in shown["head"]
    assert bridge.panel.spending.limit(hub.activity.folder) == 1.0
    shown = panel_of(hub, me, shown["buttons"][0]["send"], {"type": "panel.get"})
    assert shown["rows"] == [] and shown["empty"] and not shown["buttons"]
    assert bridge.panel.spending.limit(hub.activity.folder) == 1.0  # clearing the list does not lift the limit


@pytest.mark.parametrize("usd", [-1, "5", None, True, float("nan"), 10**6])
def test_a_senseless_limit_is_refused(hub, usd):
    me = Caller()
    asyncio.run(bridge.panel.handle(hub, me, "limit.set", {"type": "limit.set", "usd": usd}))
    assert me.sent[0]["type"] == "error" and bridge.panel.spending.limit(hub.activity.folder) is None


def test_over_the_limit_the_panel_says_that_echo_is_paused(hub):
    spending, d = bridge.panel.spending, hub.activity.folder
    spending.set_limit(0.5, d)
    spending._file(d, bridge.time.time()).write_text(json.dumps({"t": bridge.time.time(), "model": "x", "usd": 0.51}) + "\n")
    shown = panel_of(hub, Caller(), {"type": "panel.get"})
    assert shown["alert"] and shown["head"].startswith("Paused") and "$0.51" in shown["head"]


def test_the_installer_takes_every_file_the_bridge_needs():
    root = Path(bridge.__file__).parent
    copied = (root.parent / "installer" / "build_installer.ps1").read_text(encoding="utf-8-sig")
    ours = {p.stem for p in root.glob("*.py") if not p.stem.startswith("test_")}
    imported = {line.split()[1] for p in root.glob("*.py") if not p.stem.startswith("test_")
                for line in p.read_text(encoding="utf-8").splitlines() if line.strip().startswith(("import ", "from "))} & ours
    assert {f"{m}.py" for m in imported} <= {w.strip('",)( ') for w in copied.split()}


# ---------------------------------------------------------------- saved jobs (2026-12-22)

def test_a_typed_schedule_is_saved_not_done(hub):
    for caller, said in ((Caller(), "Every weekday at 8, open my mail"), (Caller(local=True), "every day at 9 open the news")):
        ask(hub, caller, ("a", said))
        done = next(m for m in caller.sent if m["type"] == "task.done")
        assert done["ok"] and done["summary"].startswith("Saved.")
        assert any(m["type"] == "note" for m in caller.sent) == caller.local  # the bar shows no summaries
    assert hub.started == [] and len(bridge.saved_jobs.jobs.every(hub.jobs.folder)) == 2
    rows = panel_of(hub, caller, {"type": "panel.get", "tab": "jobs"})["rows"]
    assert [r["text"] for r in rows] == ["Open my mail", "Open the news"]
    assert [r["text"] for r in panel_of(hub, caller, {"type": "panel.get"})["rows"]] == ["every day at 9 open the news", "Every weekday at 8, open my mail"]


def test_a_saved_job_goes_the_way_of_a_typed_request_and_keeps_its_result(hub):
    phone = Caller()
    hub.clients.append(phone)
    ask(hub, phone, ("a", "Every weekday at 8, open my mail"))
    run = panel_of(hub, phone, {"type": "panel.get", "tab": "jobs"})["rows"][0]["buttons"][0]
    assert run["label"] == "Run now"
    asyncio.run(bridge.panel.handle(hub, phone, run["send"]["type"], run["send"]))
    assert hub.started == ["Open my mail"]
    hears(hub, {"ev": "transcript", "role": "user", "text": "Open my mail"}, {"ev": "transcript", "role": "agent", "text": "Outlook is open."})
    [row] = panel_of(hub, phone, {"type": "panel.get", "tab": "jobs"})["rows"]
    assert row["tone"] == "ok" and row["about"].endswith("Outlook is open.")
    assert "saved job" in panel_of(hub, phone, {"type": "panel.get"})["rows"][0]["about"]


def test_an_answer_during_a_request_is_not_a_new_request(hub):
    ask(hub, Caller(), ("a", "Sort my downloads"))
    hub.live_working = True
    hears(hub, {"ev": "transcript", "role": "user", "text": "yes, by date"})
    hub.live_working = False
    hears(hub, {"ev": "transcript", "role": "agent", "text": "Done."})
    assert [(r["text"], r["ok"]) for r in hub.activity.rows()] == [("Sort my downloads", True)]


# ---------------------------------------------------------------- the phone remote: questions and undo (2026-12-22)

def test_a_phone_that_comes_back_still_sees_the_question(hub, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(bridge.time, "monotonic", lambda: now[0])
    hears(hub, {"ev": "confirm", "confirm_id": "c1", "summary": "Send the mail?", "countdown_s": 30.0})
    now[0] += 12
    assert hub.open_question() == {"type": "confirm.request", "id": None, "confirm_id": "c1", "summary": "Send the mail?", "countdown_s": 18}
    hears(hub, {"ev": "confirm.resolved", "confirm_id": "c0", "approved": True})
    assert hub.open_question()  # another one was answered
    hears(hub, {"ev": "confirm.resolved", "confirm_id": "c1", "approved": False})
    assert hub.open_question() is None
    hears(hub, {"ev": "confirm", "confirm_id": "c2", "summary": "Send the mail?", "countdown_s": 30.0})
    now[0] += 31
    assert hub.open_question() is None
    hears(hub, {"ev": "transcript", "role": "agent", "text": "Which file?", "choices": ["a.txt", "b.txt"]})
    assert hub.open_question()["choices"] == ["a.txt", "b.txt"]
    ask(hub, Caller(), ("x", "a.txt"))
    assert hub.open_question() is None


def test_the_phone_sees_the_button_a_question_is_about(hub, monkeypatch):
    kept, bar, phone = [], Caller(local=True), Caller()
    monkeypatch.setattr(bridge, "history", lambda kind, **k: kept.append(k))
    hub.clients = [bar, phone]
    hears(hub, {"ev": "confirm", "confirm_id": "c1", "summary": 'click 173 167 (button "Send")', "countdown_s": 60.0,
                "picture": "/9j/4AAQ", "at": [0.5, 0.5]})
    question = {"type": "confirm.request", "id": None, "confirm_id": "c1", "summary": 'click 173 167 (button "Send")', "countdown_s": 60}
    assert phone.sent == [question | {"picture": "/9j/4AAQ", "at": [0.5, 0.5]}] and bar.sent == [question]
    assert hub.open_question()["picture"]  # also for a phone that comes back
    assert "/9j/" not in str(kept) and kept[0]["summary"]  # what was on the screen is not written to the log


def test_stop_closes_the_question(hub, monkeypatch):
    hears(hub, {"ev": "confirm", "confirm_id": "c1", "summary": "Send the mail?"})
    assert hub.open_question()
    hears(hub, {"ev": "stopped"})
    assert hub.open_question() is None


def edited(hub, n=1):
    ask(hub, Caller(), ("a", "Write bread"))
    hears(hub, {"ev": "transcript", "role": "agent", "text": "Done.", "undo": n})


def undo(hub, monkeypatch, idle=1e9):
    """The button, with Live off: what the phone heard and what the brain was told."""
    phone, told = Caller(), []
    hub.ff.live = False

    async def start_typed(tid, text, op=None):
        told.append(op)
        return True

    hub.start_typed = start_typed
    monkeypatch.setattr(bridge.saved_jobs, "idle_s", lambda: idle)
    asyncio.run(hub.undo_closed(phone, 1))
    return [m["text"] for m in phone.sent if m["type"] == "note"], told


def test_undo_works_after_the_request_is_over(hub, monkeypatch):
    edited(hub, 2)
    assert hub.status()["undo"] == 2
    assert undo(hub, monkeypatch) == ([], [{"op": "live.undo", "steps": 1}])
    hears(hub, {"ev": "transcript", "role": "agent", "text": "I pressed undo in Notepad.", "undo": 1})
    assert hub.status()["undo"] == 1
    assert [(r["text"], r["result"]) for r in hub.activity.rows()][0] == ("Undo", "I pressed undo in Notepad.")


def test_undo_does_not_touch_what_somebody_typed_since(hub, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(bridge.time, "monotonic", lambda: now[0])
    edited(hub)
    now[0] += 60
    said, told = undo(hub, monkeypatch, idle=5)
    assert "used the PC" in said[0] and not told
    assert undo(hub, monkeypatch, idle=61) == ([], [{"op": "live.undo", "steps": 1}])


def test_undo_says_when_there_is_nothing(hub, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(bridge.time, "monotonic", lambda: now[0])
    assert "nothing" in undo(hub, monkeypatch)[0][0]
    hub.ff.live = True
    edited(hub)
    now[0] += 601
    assert hub.status()["undo"] == 0 and "nothing" in undo(hub, monkeypatch)[0][0]
