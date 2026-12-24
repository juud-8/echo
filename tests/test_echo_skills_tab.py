"""The Skills tab: what Echo learned, on the PC and on the phone, to run, plan and forget (2026-12-22)."""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))

import bridge  # noqa: E402
import panel  # noqa: E402
import saved_jobs  # noqa: E402
import skills  # noqa: E402
from freefall import jobs, learned  # noqa: E402


class Caller:
    def __init__(self, local=True):
        self.local, self.got = local, []

    async def send(self, msg):
        self.got.append(msg)

    def notes(self):
        return [m["text"] for m in self.got if m["type"] == "note"]


@pytest.fixture
def hub(tmp_path):
    changed = []

    async def panel_changed(tab):
        changed.append(tab)

    h = SimpleNamespace(watching="", changed=changed, panel_changed=panel_changed, jobs=SimpleNamespace(folder=tmp_path / "jobs"))
    h.skills = skills.Skills(h, tmp_path)
    h.skills.store._write_personal([
        {"intent": "make a folder called {p1}", "app": "explorer", "params": ["p1"], "steps": ["a", "b"], "verified_runs": 3},
        {"intent": "start my day", "app": "olk", "params": [], "steps": ["a"], "taught": True},
        {"intent": "log hours", "app": "excel", "params": ["p1", "p2"], "labels": ["client", "hours"], "steps": ["a", "b", "c"], "taught": True},
    ])
    return h


def do(hub, kind, c=None, **msg):
    c = c or Caller()
    assert asyncio.run(hub.skills.handle(c, kind, {"type": kind, **msg})) is True
    return c


def row(hub, text, local=True):
    return next(r for r in hub.skills.tab(local)["rows"] if text in r["text"])


def test_what_the_tab_shows(hub):
    tab = hub.skills.tab()
    assert [r["text"] for r in tab["rows"]] == ["Start my day", "Log hours", "Make a folder called …"]  # what the user showed is first
    assert row(hub, "Start")["sub"] == "Outlook · 1 step · you showed me"
    assert row(hub, "Make")["sub"] == "File Explorer · 2 steps · worked 3 times"
    assert [b["label"] for b in row(hub, "Start")["buttons"]] == ["Run", "Schedule", "Forget"]
    # One with gaps cannot be started by a tap: it says how to ask for it.
    assert [b["label"] for b in row(hub, "Log")["buttons"]] == ["Forget"] and row(hub, "Log")["about"] == "Say: log hours: client, hours"
    assert "watch me" in tab["note"] and "4 built in" in tab["note"]


def test_run_sends_what_the_user_would_have_typed(hub):
    assert row(hub, "Start")["buttons"][0]["send"] == {"type": "task.start", "text": "start my day"}


def test_schedule_asks_when_and_saves_it(hub):
    which = row(hub, "Start")["buttons"][1]["send"]["id"]
    do(hub, "skill.when", id=which)
    tab = hub.skills.tab()
    assert "start my day" in tab["head"] and len(tab["chips"]["options"]) == len(skills.TIMES) + 2
    assert "chips" not in hub.skills.tab(False)  # asked on the PC: not on the phone
    c = Caller()
    send = tab["chips"]["options"][1]["send"]
    do(hub, send["type"], c, **{k: v for k, v in send.items() if k != "type"})
    [job] = jobs.every(hub.jobs.folder)
    assert (job.text, job.days, job.at) == ("Start my day", jobs.WORK, "08:00") and "First time" in c.notes()[0]
    assert "chips" not in hub.skills.tab() and hub.changed[-2:] == ["jobs", "skills"]


def test_schedule_without_a_time_and_cancel(hub):
    which = row(hub, "Start")["buttons"][1]["send"]["id"]
    do(hub, "skill.when", id=which)
    do(hub, "skill.when", id="")
    assert "chips" not in hub.skills.tab() and jobs.every(hub.jobs.folder) == []
    c = do(hub, "skill.schedule", id=which, at=-1)
    assert jobs.every(hub.jobs.folder)[0].at == "" and "Saved jobs" in c.notes()[0]
    assert "already" in do(hub, "skill.schedule", id=which, at=-1).notes()[0]


def test_forget_takes_one_away(hub):
    which = row(hub, "Log")["buttons"][0]["send"]["id"]
    do(hub, "skill.forget", id=which)
    assert [w["intent"] for w in hub.skills.store.read_personal()] == ["make a folder called {p1}", "start my day"]
    assert do(hub, "skill.forget", id=which).notes() == ["That skill is gone."]


@pytest.mark.parametrize("msg", [{"id": 3}, {"id": "../x"}, {}, {"id": "", "at": 1}])
def test_nonsense_from_a_client_changes_nothing(hub, msg):
    before = hub.skills.store.path.read_bytes()
    for kind in ("skill.schedule", "skill.forget", "skill.when"):
        do(hub, kind, **msg)
    assert hub.skills.store.path.read_bytes() == before and jobs.every(hub.jobs.folder) == []


def test_a_skill_with_gaps_is_never_planned(hub):
    which = row(hub, "Log")["buttons"][0]["send"]["id"]
    do(hub, "skill.schedule", id=which, at=0)
    do(hub, "skill.when", id=which)
    assert jobs.every(hub.jobs.folder) == [] and "chips" not in hub.skills.tab()


def test_an_empty_or_broken_file(tmp_path):
    h = SimpleNamespace(watching="")
    assert skills.Skills(h, tmp_path).tab()["rows"] == []
    (tmp_path / "workflows.json").write_text("{", encoding="utf-8")
    assert skills.Skills(h, tmp_path).tab()["rows"] == []


def test_the_bridge_holds_the_session_while_the_user_shows_something(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))

    async def go():
        h = bridge.Hub("k" * 32)
        sent = []

        async def send(op):
            sent.append(op)
            return True

        h.ff = SimpleNamespace(quiet=True, live=True, send=send)
        await h.on_ff_event({"ev": "watch", "on": True, "task": "make an invoice"})
        first = panel.message(h, "skills")
        h._quiet_hold(0.01)
        await asyncio.sleep(0.1)
        held = list(sent)
        await h.on_ff_event({"ev": "watch", "on": False})
        await asyncio.sleep(2.2)
        return first, held, sent, panel.message(h, "skills")

    first, held, sent, last = asyncio.run(go())
    assert first["rows"][0]["text"] == "Watching you: make an invoice" and [b["label"] for b in first["rows"][0]["buttons"]] == ["Done", "Cancel"]
    assert held == [] and sent == [{"op": "live", "on": False}] and last["rows"] == []
    assert [t["label"] for t in last["tabs"]] == ["Activity", "Saved jobs", "Projects", "Skills", "Tools", "Modes", "Memory", "Agents"]


def test_a_job_the_user_showed_uses_the_screen(tmp_path):
    store = learned.Learned(tmp_path)
    text = "Tidy my downloads folder"  # by its words this would go to the background
    store._write_personal([{"intent": text, "taught": True, "params": [], "steps": ["x"], "pattern": r"(?i)^tidy\ my\ downloads\ folder(?P<rest>)$"}])
    j = saved_jobs.SavedJobs.__new__(saved_jobs.SavedJobs)
    j.hub = SimpleNamespace(skills=SimpleNamespace(store=store), key_missing=lambda: False)
    j._tools = lambda: []
    assert j._quiet(jobs.Job(text)) is False
    j.hub.skills = None
    assert j._quiet(jobs.Job(text)) is True


def test_what_waits_for_an_answer_is_on_top(tmp_path):
    folder = tmp_path / "jobs"
    for at in ("08:00", "09:00"):
        jobs.add(f"Job at {at}", jobs.ALL, at, folder)
    late = next(x for x in jobs.every(folder) if x.at == "09:00")
    j = saved_jobs.SavedJobs.__new__(saved_jobs.SavedJobs)
    j.folder, j.now, j.waiting, j.quiet, j.doing, j.running = folder, lambda: 1.8e9, {}, {}, {}, None
    j.asks = {late.id: ({"confirm_id": "c1"}, 0.0, None, "Move 3 files?")}
    rows = j.tab()["rows"]
    assert rows[0]["sub"] == "Move 3 files?" and rows[0]["about"].startswith("Every day at 9:00") and [b["label"] for b in rows[0]["buttons"]][:2] == ["Allow", "Don't allow"]


def test_the_installer_ships_every_module_the_bridge_needs():
    root = Path(__file__).resolve().parents[1]
    listed = (root / "installer" / "build_installer.ps1").read_text(encoding="utf-8")
    for name in ("skills.py", "quiet_jobs.py", "saved_jobs.py", "panel.py"):
        assert f'"{name}"' in listed
    assert json.loads((root / "src/freefall/live/workflow_library.json").read_text(encoding="utf-8"))["workflows"]
