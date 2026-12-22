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
def hub(monkeypatch):
    h = bridge.Hub.__new__(bridge.Hub)
    h.clients, h.started = [], []
    h.task_id = h.task = None
    h.live_working = h.paused = False
    h._live_idle = None
    h.last_say = ""
    h.local_model = SimpleNamespace(start=lambda *a: None)

    class Brain:
        live, quiet, task_running = True, False, False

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
