"""Echo: "watch me ..." once, and Echo does it again by the names of what was clicked."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from freefall import learned
from freefall.commands import Command, parse_line
from freefall.live import lesson
from freefall.live.agent import LiveAgent
from freefall.live.lesson import learn
from freefall.live.local import LocalLiveBackend
from freefall.live.workflows import WorkflowStore, _validate_step_template


def click(title, role="button", program="excel", **more):
    return {"did": "click", "role": role, "title": title, "program": program, **more}


def typed(title="", role="field", program="excel", **more):
    return {"did": "typed", "role": role, "title": title, "program": program, **more}


def keys(k, program="excel"):
    return {"did": "keys", "keys": k, "program": program}


def test_clicks_shortcuts_and_typing_become_named_steps():
    got = learn("make an invoice", [
        keys("win", "chrome"), typed("Search", program="searchhost"), keys("enter", "searchhost"),
        click("New"), click("Customer", "field"), typed("Customer"), keys("backspace"), typed("Customer"),
        keys("tab"), typed("Amount"), keys("ctrl+s"),
    ])
    assert not got.why and got.app == "excel"
    assert got.steps == ['open "Excel"', 'click @"New"', 'click @"Customer"', 'type "{p1}"', "press tab", 'type "{p2}"', "press ctrl+s"]
    assert got.labels == ["customer", "amount"]


def test_every_step_is_one_the_replay_accepts():
    got = learn("tidy reports", [
        click("Reports", "row", "explorer"), click("Reports", "row", "explorer", double=True),
        click("old.txt", "row", "explorer", right=True), click("Delete", "menuitem", "explorer"),
        keys("win+e", "explorer"),
    ])
    assert got.steps == ['open "File Explorer"', 'double @"Reports"', 'click @"{p1}" right', 'click @"Delete"', "press win+e"]
    assert got.labels == ["file or folder"]
    for s in got.steps:
        assert _validate_step_template(s)
        assert "@" in s or isinstance(parse_line(s), Command)


def test_switching_apps_is_an_open_however_it_was_done():
    got = learn("copy the total", [
        click("B12", "cell"), keys("ctrl+c"), click("Notepad - 1 running window", program="taskbar"),
        typed("Text editor", "document", "notepad"), keys("alt+tab", "notepad"), click("Close"),
    ])
    assert [s for s in got.steps if s.startswith("open")] == ['open "Excel"', 'open "Notepad"', 'open "Excel"']
    # An app opened as the last thing counts too.
    assert learn("start the music", [keys("win", "excel"), click("Spotify", program="startmenuexperiencehost")], "spotify").steps == ['open "Spotify"']


def test_lines_of_text_are_one_gap_and_enter_elsewhere_is_a_step():
    note = learn("write a note", [click("Text editor", "document", "notepad"), typed("Text editor", "document", "notepad"),
                                  keys("enter", "notepad"), typed("Text editor", "document", "notepad"), keys("ctrl+s", "notepad")])
    assert note.steps == ['open "Notepad"', 'type "{p1}"', "press ctrl+s"] and note.labels == ["text"]
    search = learn("look for a song", [click("Search", "field", "spotify"), typed("Search", program="spotify"), keys("enter", "spotify")])
    assert search.steps[-2:] == ['type "{p1}"', "press enter"]


@pytest.mark.parametrize("title,role,program,kept", [
    ("Settings", "row", "code", True),
    ("invoice-0412.pdf", "row", "explorer", False),
    ("Row 7: 1,250.00", "cell", "excel", False),
    ("Maria Gomez", "row", "whatsapp", False),  # people are never kept
    ("Send", "button", "whatsapp", True),
])
def test_names_that_are_somebodys_become_gaps(title, role, program, kept):
    got = learn("do my thing", [click(title, role, program)])
    assert not got.why and (title in " ".join(got.steps)) is kept and bool(got.labels) is not kept


def test_a_name_in_the_tasks_own_name_stays():
    assert learn("message Maria Gomez", [click("Maria Gomez", "row", "whatsapp")]).steps[-1] == 'click @"Maria Gomez"'


@pytest.mark.parametrize("did,why", [
    ([click("Sign in"), typed(secure=True)], "password"),
    ([click("")], "no name"),
    ([click('Say "hi"')], "no name"),
    ([click("A long story about what happened on 4 July", "text")], "no name"),
    ([click("ann@example.com", "button")], "private"),
    ([keys("?")], "shortcut"),
    ([click("Wi-Fi", program="shellhost")], "Settings app"),
    ([click("Report.xlsx", "row", "desktop", double=True)], "desktop"),
    ([click("New", program="")], "which app"),
    ([], "didn't see"),
    ([click("Next")] * 17, "18 steps"),
    ([typed(f"Field {c}") for c in "ABCDE"], "5 things"),
])
def test_what_it_could_not_do_again_is_not_kept(did, why):
    got = learn("do my thing", did)
    assert why in got.why and not got.steps


# --- the whole conversation ------------------------------------------------------

class Session:
    def __init__(self, caps=("user.watch", "draw")):
        self.capabilities, self.user_watch, self.lesson = set(caps), None, None
        self.ring = SimpleNamespace(newest=lambda: None)
        self.state, self.sent = {"front_program": "excel.exe"}, []

    async def emit(self, kind, **data):
        self.sent.append((kind, data))

    async def watch_user(self, to, task=""):
        self.user_watch = to
        self.sent.append(("user.watch", {"on": to is not None, "task": task}))


def talk(tmp_path, *said, session=None):
    """What Echo answers, one after the other. A dict in `said` is something the user does."""
    s = session or Session()
    host = SimpleNamespace(s=s, workflows=WorkflowStore(SimpleNamespace(data_dir=tmp_path), win_lang="en-US"), speak=False)

    async def go():
        b = LocalLiveBackend.__new__(LocalLiveBackend)
        b.host, b._busy, b._goal, b._tries, b.tts, b.interpreter, b._question, b._phase = host, False, "", 0, None, None, "", {}
        b._q, b._ids = asyncio.Queue(), iter(range(99))
        out = []
        for x in said:
            if isinstance(x, dict):
                if s.user_watch is not None:
                    s.user_watch(x)
                continue
            await b._start(x)
            while not b._q.empty():
                ev = b._q.get_nowait()
                if ev.kind == "transcript_out":
                    out.append(ev.text)
                elif ev.kind == "tool_call":
                    out.append((ev.name, ev.args))
        await lesson.drop(s)
        return out

    return asyncio.run(go()), s, host.workflows


def test_show_it_once_and_it_is_done_that_way(tmp_path):
    out, s, store = talk(tmp_path, "Watch me make an invoice.", click("New"), typed("Customer"), keys("ctrl+s"), "Done watching",
                         "make an invoice", "Make an invoice for Acme", "open Notepad")
    assert out[0].startswith("I'm watching") and "4 steps" in out[1] and "make an invoice: customer" in out[1]
    assert "make an invoice: customer" in out[2]  # it asks for what is missing instead of guessing
    assert out[3] == ("operate", {"goal": "Make an invoice for Acme"})
    hit = store.match("Make an invoice for Acme")
    assert hit.lines == ['open "Excel"', 'click @"New"', 'type "Acme"', "press ctrl+s"]
    assert store.match("make an invoice: Acme").lines == hit.lines
    assert [d["on"] for k, d in s.sent if k == "user.watch"] == [True, False]
    assert s.sent[-2][1]["shape"] == "note_hide"


def test_nothing_that_was_typed_is_in_the_file(tmp_path):
    _, _, store = talk(tmp_path, "watch me pay a bill", click("New"), {**typed("Name"), "text": "hunter2", "keys": "hunter2"}, "done")
    text = store.path.read_text(encoding="utf-8")
    assert "hunter2" not in text and json.loads(text)["workflows"][0]["steps"][-1] == 'type "{p1}"'


@pytest.mark.parametrize("word", ["stop watching", "cancel watching", "never mind", "forget it", "don't save it"])
def test_it_can_be_dropped(tmp_path, word):
    out, s, store = talk(tmp_path, "watch me make an invoice", click("New"), word)
    assert "Nothing is saved" in out[-1] and s.lesson is None and s.user_watch is None and store.read_personal() == []


def test_other_requests_wait_while_it_watches(tmp_path):
    out, _, _ = talk(tmp_path, "watch me make an invoice", "open Spotify")
    assert "done watching" in out[-1] and not any(isinstance(x, tuple) for x in out)


def test_names_it_cannot_use(tmp_path):
    for said, word in (("watch me", "called"), ("watch me type my password", "name"), ("watch me what is this?", "name"),
                       ("watch me " + "x" * 90, "short name")):
        out, s, _ = talk(tmp_path, said)
        assert word in out[0] and s.lesson is None
    out, s, _ = talk(tmp_path, "watch me make an invoice", session=Session(caps=("draw",)))
    assert "can't watch" in out[0] and s.user_watch is None


def test_it_stops_watching_by_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(lesson, "LASTS_S", 0.05)

    async def go():
        s, said = Session(), []

        async def say(t):
            said.append(t)

        agent = SimpleNamespace(s=s, workflows=WorkflowStore(SimpleNamespace(data_dir=tmp_path)))
        await lesson.take(agent, "watch me make an invoice", say)
        await asyncio.sleep(0.2)
        return s, said

    s, said = asyncio.run(go())
    assert s.lesson is None and s.user_watch is None and "ten minutes" in said[0]


# --- which window a task belongs to -------------------------------------------------

def at(d, title):
    return {**d, "place": learned.place(title)}


def test_steps_for_whatever_is_there_belong_to_the_document_they_were_shown_in():
    page = dict(role="field", program="notepad")  # Windows calls Notepad's page a field named Text editor
    got = learn("add to the list", [at(keys("ctrl+end", "notepad"), "groceries.txt - Notepad"),
                                    at(typed("Text editor", **page), "*groceries.txt - Notepad"), at(keys("ctrl+s", "notepad"), "*groceries.txt - Notepad")])
    assert got.places == [{"app": "notepad", "in": learned.place("groceries.txt - Notepad")}] and got.labels == ["text"]
    new = learn("write a note", [at(keys("ctrl+n", "notepad"), "groceries.txt - Notepad"), at(typed("Text editor", **page), "Untitled - Notepad")])
    assert new.places == [{"app": "notepad", "in": ""}]  # its own new page, wherever it starts
    form = learn("new invoice", [at(click("New invoice", program="books"), "Invoice 7 - Books"),
                                 at(click("Client", "field", "books"), "Invoice 8 - Books"), at(typed("Client", program="books"), "Invoice 8 - Books")])
    assert form.places == [{"app": "books", "in": ""}]  # by names only


def test_a_document_is_known_again_and_its_name_is_not_kept():
    assert learned.place("*groceries.txt - Notepad") == learned.place("groceries.txt - Notepad") != learned.place("plan.txt - Notepad")
    assert learned.place("(3) Inbox - Mail") == learned.place("Inbox - Mail") and learned.place("") == ""
    assert "groceries" not in learned.place("groceries.txt")


class Desk:
    """Windows as the replay sees it: what is in front, and which programs have a window."""

    def __init__(self, front, **titles):
        self.front, self.titles, self.ran, self.capabilities = front, titles, [], {"window.front"}
        self.s = self
        self.ring = SimpleNamespace(seq=1, wait_for=self._frame)

    async def _frame(self, *a, **k):
        return None

    async def bring_forward(self, name):
        self.ran.append(f"front {name}")
        if name.lower() in self.titles:
            self.front = name.lower()

    def _app(self):
        return self.front

    def _front_title(self):
        return self.titles.get(self.front, "")

    async def _run_plan_lines(self, lines, *, prepare_next=None):
        self.ran += lines
        if lines[0].startswith("open "):
            self.front = lines[0].split('"')[1].lower()
            self.titles.setdefault(self.front, "Untitled - Notepad")
        return {"ok": True, "done": list(lines)}


@pytest.mark.parametrize("front, titles, ran, ok", [
    ("notepad", {"notepad": "groceries.txt - Notepad"}, ["press enter"], True),  # already there: no second window
    ("excel", {"excel": "Book1 - Excel", "notepad": "groceries.txt - Notepad"}, ["front Notepad", "press enter"], True),
    ("notepad", {"notepad": "diary.txt - Notepad"}, [], False),  # another document: nothing is typed in it
    ("excel", {"excel": "Book1 - Excel"}, ["front Notepad", 'open "Notepad"'], False),  # it was closed: the new page is not it
])
def test_a_shown_task_goes_to_its_own_window(front, titles, ran, ok):
    desk = Desk(front, **titles)
    out = asyncio.run(LiveAgent._run_shown(desk, ['open "Notepad"', "press enter"], places=[{"app": "notepad", "in": learned.place("groceries.txt - Notepad")}]))
    assert desk.ran == ran and out["ok"] is ok and (ok or out["elsewhere"] and "another document" in out["error"])


# --- the file ---------------------------------------------------------------------

def kept(tmp_path):
    return WorkflowStore(SimpleNamespace(data_dir=tmp_path), win_lang="en-US")


def test_a_taught_task_only_answers_to_its_own_name(tmp_path):
    st = kept(tmp_path)
    st.save_taught("start my day", "outlook", ['open "Outlook"'], [])
    assert st.match("Start my day!").lines == ['open "Outlook"'] and st.match("please start my day")
    for other in ("start my day and mail Bob", "start my day with Bob", "don't start my day", "start my days"):
        assert st.match(other) is None, other


def test_commas_split_the_gaps_and_too_few_is_said(tmp_path):
    st = kept(tmp_path)
    st.save_taught("log hours", "excel", ['open "Excel"', 'type "{p1}"', "press tab", 'type "{p2}"'], ["client", "hours"])
    assert st.match("log hours: Acme, 3.5").params == {"p1": "Acme", "p2": "3.5"}
    assert st.match("log hours: Acme") is None and "client, hours" in lesson.missing(st, "log hours: Acme")
    assert lesson.missing(st, "log hours: Acme, 3") is None and lesson.missing(st, "log in") is None
    assert st.match("log hours: Acme, ann@example.com") is None  # private: never replayed from a file


def test_showing_it_again_replaces_it_and_what_works_by_itself_does_not(tmp_path):
    st = kept(tmp_path)
    st.save_taught("start my day", "outlook", ['open "Outlook"'], [])
    st.save_taught("Start my day", "excel", ['open "Excel"'], [])
    assert [w["steps"] for w in st.read_personal()] == [['open "Excel"']]
    from freefall.live.skills import Recipe

    r = Recipe(0)
    r.steps, r.raw_lines = {"notepad": ['open "Notepad"']}, ['open "Notepad"']
    assert st.save_trace("start my day", r, verified=True) is False
    assert st.match("start my day").lines == ['open "Excel"']


def test_a_full_file_drops_the_oldest_it_learned_by_itself(tmp_path):
    st = kept(tmp_path)
    old = [{"intent": f"t{i}", "app": "a", "taught": i == 69} for i in range(70)]
    st._write_personal(old)
    left = [w["intent"] for w in st.read_personal()]
    assert len(left) == learned.MOST and "t69" in left and "t63" not in left and "t0" in left


def test_forget_removes_one_and_keeps_the_rest(tmp_path):
    st = kept(tmp_path)
    for t in ("one thing", "another thing"):
        st.save_taught(t, "excel", ['open "Excel"'], [])
    side = learned.Learned(tmp_path)  # what the panel uses
    which = next(learned.key(w) for w in side.read_personal() if w["intent"] == "one thing")
    assert side.forget(which) is True and side.forget(which) is False
    assert [w["intent"] for w in st.read_personal()] == ["another thing"]
