"""Projects in the bridge: one at a time, over restarts, with a yes or no and a stage on the screen (2026-12-23)."""

import asyncio
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
pytest.importorskip("websockets")
if sys.platform != "win32":
    pytest.skip("the bridge runs on Windows", allow_module_level=True)

import panel  # noqa: E402
import project_jobs  # noqa: E402
import quiet_jobs  # noqa: E402
import saved_jobs  # noqa: E402
from freefall import projects  # noqa: E402
from test_echo_quiet_jobs import Hub  # noqa: E402

GUIDE = "a guide to home batteries, 1,500 words"
SHOW = projects.Stage("Open guide.docx in Word and save it as a PDF", where="screen")


class Caller:
    def __init__(self, local=True):
        self.local, self.sent = local, []

    async def send(self, msg):
        self.sent.append(msg)


class World:
    """The bridge's part with a stand-in for the program that does the work."""

    def __init__(self, folder):
        self.folder, self.hub, self.ran = folder / "projects", Hub(folder), []
        self.ends, self.gate = [("done", "All there.")], None
        self.hub.jobs = saved_jobs.SavedJobs(self.hub, folder / "jobs", lambda: "", time.time, None, folder / "tools")
        self.open()

    def open(self):
        self.p = self.hub.projects = project_jobs.Projects(self.hub, self.folder, self.work)

    async def work(self, pid, run_id, ask, doing):
        self.ran.append(pid)
        await doing("Stage 1 of 2: Write it")
        if self.gate:
            return await self.gate(ask)
        return self.ends.pop(0) if len(self.ends) > 1 else self.ends[0]

    def add(self, state="waiting", **more):
        p = projects.Project(GUIDE, name=more.pop("name", "Home batteries"), state=state, **more)
        projects.save(p, self.folder)
        return p

    def get(self, p):
        return projects.load(p.id, self.folder)

    def say(self, text):
        return projects.take(text, self.folder)

    async def tick(self):
        await self.p.tick()
        for _ in range(10):
            await asyncio.sleep(0)

    def row(self, local=True):
        return self.p.tab(local)["rows"][0]


def scene(tmp_path, play):
    async def go():
        w = World(tmp_path)
        await play(w)
        return w

    return asyncio.run(go())


def buttons(row):
    return [b["label"] for b in row["buttons"]]


def test_one_that_was_asked_for_runs_and_says_how_it_went(tmp_path):
    async def play(w):
        assert w.say(f"Start a project: {GUIDE}").startswith("Started.")
        await w.tick()
        [p] = projects.every(w.folder)
        assert w.ran == [p.id] and (p.text, p.state, p.said, p.restarts) == (GUIDE, "done", "All there.", 0)
        [row] = w.hub.activity.rows()
        assert (row["text"], row["by"], row["ok"]) == (GUIDE, "project", True)
        assert "is ready: All there. It is in Documents, Echo Projects." in w.hub.notes()[-1]
        await w.tick()
        assert len(w.ran) == 1 and "Save" not in json.dumps(panel.activity_tab(w.hub.activity))

    scene(tmp_path, play)


def test_one_at_a_time_in_the_order_they_came(tmp_path):
    async def play(w):
        w.gate, go = (lambda ask: go.wait()), asyncio.Event()
        first, second = w.add(made=1.0, name="First"), w.add(made=2.0, name="Second")
        await w.tick()
        await w.tick()
        assert w.ran == [first.id] and buttons(w.row()) == ["Stop", "Open folder", "Remove"]
        w.gate = None
        go.set()
        w.p.task.cancel()  # its gate gives no answer
        for _ in range(5):
            await asyncio.sleep(0)
        w.p.task = None
        w.p.running = ""
        p = w.get(first)
        p.state = "stopped"
        projects.save(p, w.folder)
        await w.tick()
        assert w.ran == [first.id, second.id]

    scene(tmp_path, play)


def test_when_echo_closes_it_goes_on_after_the_next_start(tmp_path):
    async def play(w):
        w.gate = lambda ask: asyncio.Event().wait()
        p = w.add()
        for n in range(1, 5):
            await w.tick()
            assert (w.get(p).state, len(w.ran)) == (("working", n) if n < 5 else ("stopped", 4))
            w.p.task.cancel()  # as asyncio does when the bridge ends
            await asyncio.gather(w.p.task, return_exceptions=True)
            assert w.get(p).state == "working"
            w.open()  # a new Echo
        await w.tick()  # the first start and three more: it may be what breaks Echo
        assert len(w.ran) == 4 and w.get(p).state == "stopped" and "cut off" in w.get(p).said
        w.gate = None
        await w.p.handle(Caller(), "project.go", {"id": p.id})
        await w.tick()
        assert w.get(p).state == "done"

    scene(tmp_path, play)


@pytest.mark.parametrize("how", ["button", "words", "Esc twice"])
def test_stop_and_go_on(tmp_path, how):
    async def play(w):
        w.gate = lambda ask: asyncio.Event().wait()
        p = w.add()
        await w.tick()
        if how == "button":
            assert await w.p.handle(Caller(), "project.stop", {"id": p.id})
        elif how == "words":
            assert "Stopping" in w.say("stop my project")
        else:
            assert w.p.stop() is True
        await w.tick()
        await w.tick()
        assert w.get(p).state == "stopped" and w.p.stop() is False and len(w.ran) == 1
        w.gate = None
        assert "Going on" in w.say("go on with my project")
        await w.tick()
        assert w.get(p).state == "done" and len(w.ran) == 2

    scene(tmp_path, play)


@pytest.mark.parametrize("yes", [True, False, None])
def test_its_question_goes_to_the_phone_and_the_panel(tmp_path, yes):
    got = []

    async def play(w):
        async def gate(ask):
            got.append(await ask("Read secret.txt?", 0.05 if yes is None else 60))
            return "done", "ok"

        w.gate = gate
        p = w.add()
        await w.tick()
        [card] = w.hub.phones
        assert card["id"] == f"project-{p.id}" and "Read secret.txt? (For your project “Home batteries”.)" == card["summary"]
        assert "Open Projects in my menu" in w.hub.notes()[-1] and w.row()["sub"] == "Read secret.txt?"  # the bar cuts "about" to one line
        assert buttons(w.row())[:2] == ["Allow", "Don't allow"]
        if yes is not None:
            c = Caller(local=False)
            send = w.row()["buttons"][0 if yes else 1]["send"]
            assert await panel.handle(w.hub, c, send["type"], send) and c.sent == []
            assert await panel.handle(w.hub, c, send["type"], send) and c.sent[-1]["text"] == "That question is closed."
        await asyncio.sleep(0.1)
        assert got == [yes] and w.hub.phones[-1]["type"] == "confirm.resolved" and w.hub.phones[-1]["approved"] is (yes is True)

    scene(tmp_path, play)


def test_a_stage_on_the_screen_waits_for_a_tap_that_shows_all_of_it(tmp_path):
    async def play(w):
        w.ends = [("screen", SHOW.do), ("done", "All there.")]
        p = w.add(stages=[projects.Stage("Write it", done=True), projects.Stage(**vars(SHOW))])
        await w.tick()
        await w.tick()
        assert w.hub.started == [] and w.get(p).state == "screen"  # never by itself
        assert SHOW.do in w.row()["sub"] and SHOW.do in w.row(local=False)["sub"] and buttons(w.row())[0] == "Do it now"
        c = Caller()
        w.hub.busy = True
        await w.p.handle(c, "project.screen", {"id": p.id})
        assert w.hub.started == [] and "still working" in c.sent[-1]["text"]
        w.hub.busy = False
        await w.p.handle(c, "project.screen", {"id": p.id})
        assert w.hub.started == [SHOW.do]
        await w.tick()
        assert len(w.ran) == 1  # not at the same time
        w.p.finished(False, "I couldn't find the file.")
        assert w.get(p).state == "screen" and "Last try: I couldn't find the file." in w.row()["sub"]
        w.hub.busy = False
        await w.p.handle(c, "project.screen", {"id": p.id})
        w.p.finished(True, "Saved the PDF.")
        await w.tick()
        assert w.get(p).state == "done" and w.get(p).stages[1].done and w.get(p).stages[1].result == "Saved the PDF."
        w.p.finished(True, "something else")  # a request that has nothing to do with it

    scene(tmp_path, play)


def test_a_change_waits_for_the_work_that_runs(tmp_path):
    async def play(w):
        go = asyncio.Event()

        async def gate(ask):
            await go.wait()
            return "done", "All there."

        w.gate = gate
        p = w.add(stages=[projects.Stage("Write it")])
        await w.tick()
        assert "as soon as" in w.say("In my batteries project, make the introduction shorter")
        await w.tick()
        assert w.get(p).change == "" and w.get(p).stages
        go.set()
        await w.tick()
        await w.tick()
        now = w.get(p)
        assert now.change == "make the introduction shorter" and now.stages == [] and len(w.ran) == 2

    scene(tmp_path, play)


def test_without_a_key_it_says_so_once_and_waits(tmp_path):
    async def play(w):
        w.hub.no_key = True
        w.add()
        for _ in range(3):
            await w.tick()
        assert w.ran == [] and len(w.hub.notes()) == 1 and "API key" in w.hub.notes()[0]
        w.hub.no_key = False
        await w.tick()
        assert len(w.ran) == 1

    scene(tmp_path, play)


def test_a_message_nobody_can_read_and_a_crash_do_not_stop_the_rest(tmp_path):
    async def play(w):
        (w.folder / "inbox").mkdir(parents=True)
        (w.folder / "inbox" / "1.json").write_text("{", encoding="utf-8")
        (w.folder / "inbox" / "2.json").write_text('{"do": "stop", "id": "../../x"}', encoding="utf-8")
        w.gate = lambda ask: 1 / 0
        p = w.add()
        await w.tick()
        assert w.get(p).state == "failed" and "could not run" in w.get(p).said and list((w.folder / "inbox").glob("*")) == []
        w.gate = None
        other = w.add(name="Other")
        await w.tick()
        assert w.get(other).state == "done"

    scene(tmp_path, play)


def test_remove_forgets_it_and_leaves_the_files(tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_PROJECTS_OUT", str(tmp_path / "out"))

    async def play(w):
        p = w.add("done")
        projects.place(p).mkdir(parents=True)
        (projects.place(p) / "guide.md").write_text("x")
        [remove] = [b for b in w.row()["buttons"] if b["label"] == "Remove"]
        assert remove["sure"]
        await w.p.handle(Caller(), "project.remove", {"id": p.id})
        assert projects.every(w.folder) == [] and (projects.place(p) / "guide.md").exists()
        assert "Open folder" not in json.dumps(w.p.tab(local=False))

    scene(tmp_path, play)


def test_a_typed_one_never_reaches_the_brain(tmp_path, monkeypatch):
    import bridge
    from test_echo_bridge_requests import ask

    h = bridge.Hub.__new__(bridge.Hub)
    h.clients, h.task_id, h.task, h.live_working, h.paused = [], None, None, False, False
    h.activity = panel.activity.Activity(tmp_path / "activity")
    h.jobs = saved_jobs.SavedJobs(h, tmp_path / "jobs", busy_with=lambda: "")
    h.projects = project_jobs.Projects(h, tmp_path / "projects")
    h.ff = None
    monkeypatch.setattr(bridge, "history", lambda *a, **k: None)
    c = Caller()
    ask(h, c, ("1", f"Start a project: {GUIDE}"))
    [message] = (tmp_path / "projects" / "inbox").glob("*.json")
    projects.save(projects.Project(json.loads(message.read_text(encoding="utf-8"))["text"]), tmp_path / "projects")
    ask(h, c, ("2", "How is my project going?"))
    done = [m for m in c.sent if m["type"] == "task.done"]
    assert [m["ok"] for m in done] == [True, True] and done[0]["summary"].startswith("Started.") and "starts in a moment" in done[1]["summary"]


# --- the real program, with a model server of our own on this PC ----------------------

class Model(BaseHTTPRequestHandler):
    replies: list = []
    asked: list = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).asked.append(body)
        text = type(self).replies.pop(0) if type(self).replies else 'fail "nothing left to say"'
        if text == "HANG":
            time.sleep(8)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            for part in ({"choices": [{"index": 0, "delta": {"content": text}}]}, {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}):
                self.wfile.write(f"data: {json.dumps(part)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            pass  # the program was stopped

    def log_message(self, *a):
        pass


@pytest.fixture
def real(tmp_path, monkeypatch):
    if not quiet_jobs.BRAIN_PY.is_file():
        pytest.skip("needs the installed Freefall's Python")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    import os

    base = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA") if k in os.environ}
    base |= {"USERPROFILE": str(tmp_path), "ECHO_PLAN_MODEL": "llamacpp:test", "FREEFALL_LLAMACPP_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
             "ECHO_PROJECTS_OUT": str(tmp_path / "out")}
    monkeypatch.setenv("ECHO_PROJECTS_OUT", str(tmp_path / "out"))
    monkeypatch.setattr(quiet_jobs, "user_env", lambda: dict(base))
    monkeypatch.setattr(quiet_jobs, "FOLDERS", {k: str(tmp_path / k) for k in quiet_jobs.FOLDERS} | {"ECHO_PROJECTS_DIR": str(tmp_path / "projects")})
    Model.replies, Model.asked = [], []
    yield SimpleNamespace(folder=tmp_path)
    server.shutdown()


PLAN = json.dumps({"name": "Home batteries", "assumptions": [], "stages": [
    {"do": "Write guide.md", "checks": [{"check": "words", "file": "guide.md", "min": 20}]},
    {"do": "Write prices.csv", "checks": [{"check": "rows", "file": "prices.csv", "min": 2}]}]})
GUIDE_MD = 'work.write "guide.md" <<<\n' + "power " * 25 + "\n>>>"
PRICES = 'work.write "prices.csv" <<<\nName,Price\nA,1\nB,2\n>>>'


def test_the_real_program_from_the_words_to_the_files_with_a_stop_in_the_middle(real):
    async def until(what, seconds=40):
        end = time.monotonic() + seconds
        while not what():
            assert time.monotonic() < end, "it took too long"
            await asyncio.sleep(0.05)

    async def play(w):
        w.p.worker = quiet_jobs.project
        Model.replies = [PLAN, GUIDE_MD, 'done "wrote it"', "HANG"]
        assert w.say(f"Start a project: {GUIDE}").startswith("Started.")
        await w.p.tick()
        await until(lambda: len(Model.asked) == 4 or w.p.task is None)
        [p] = projects.every(w.folder)
        assert p.at == 1 and p.state == "working", p.said
        w.p.stop()
        await until(lambda: w.p.task is None)
        p = w.get(p)
        assert p.state == "stopped" and [s.done for s in p.stages] == [True, False]
        Model.replies = [PRICES, 'done "made it"', 'done "A guide and a price table."']
        w.say("go on with my project")
        await w.p.tick()
        await until(lambda: w.p.task is None)
        p = w.get(p)
        assert (p.state, p.said) == ("done", "A guide and a price table."), p.said
        assert sorted(f.name for f in projects.place(p).iterdir()) == ["guide.md", "prices.csv"]
        assert len(Model.asked) == 7  # nothing twice
        assert not any("thinking" in a for a in Model.asked)

    scene(real.folder, play)
