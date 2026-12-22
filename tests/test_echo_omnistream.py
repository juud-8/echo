import asyncio
import json
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from freefall.live import omnistream, swoop


def jpeg(color):
    b = BytesIO()
    Image.new("RGB", (320, 180), color).save(b, "JPEG")
    return b.getvalue()


def frame(seq, color=(0, 0, 0)):
    return SimpleNamespace(seq=seq, jpeg=jpeg(color), width=320, height=180)


def fake_server(answer="yes", fail=False):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if fail:
            return httpx.Response(500)
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}}]})

    return calls, httpx.MockTransport(handler)


def images(body):
    return [p for p in body["messages"][1]["content"] if p.get("type") == "image_url"]


def test_each_feed_repeats_the_frames_so_far_plus_the_new_one_on_the_stream_slot():
    calls, transport = fake_server()
    s = omnistream.OmniStream("http://x", transport=transport)

    async def go():
        assert await s.feed(frame(1, (0, 0, 0)))
        assert await s.feed(frame(2, (255, 255, 255)))
        assert not await s.feed(frame(2, (255, 255, 255)))  # same frame
        assert not await s.feed(frame(3, (255, 255, 255)))  # new frame, same screen

    asyncio.run(go())
    assert [len(images(b)) for b in calls] == [1, 2]
    assert calls[1]["messages"][1]["content"][2]["text"] == "Frame 2:"
    assert images(calls[1])[0] == images(calls[0])[0]  # the prefix the server already has
    assert all(b["id_slot"] == omnistream.STREAM_SLOT and b["cache_prompt"] for b in calls)
    assert all(b["lora"] == [{"id": 0, "scale": 0.0}] for b in calls)  # the click LoRA stays off
    assert calls[0]["messages"][0]["content"] == calls[1]["messages"][0]["content"]


def test_a_long_stream_is_cut_back_to_the_newest_frames():
    calls, transport = fake_server()
    s = omnistream.OmniStream("http://x", transport=transport)

    async def go():
        for i in range(omnistream.MAX_FRAMES + 1):
            await s.feed(frame(i, (i * 20, i * 20, i * 20)))

    asyncio.run(go())
    assert len(images(calls[-1])) == omnistream.KEEP_FRAMES


def test_stream_check_feeds_the_after_frame_then_reads_yes_or_no():
    calls, transport = fake_server("Yes.")
    s = omnistream.OmniStream("http://x", transport=transport)
    assert asyncio.run(s.check(frame(7), "Notepad opened")) == "yes"
    assert "Notepad opened" in calls[-1]["messages"][1]["content"][-1]["text"]
    assert len(images(calls[-1])) == 1


def test_stream_check_rejects_an_answer_that_is_not_yes_or_no():
    _, transport = fake_server("The screen shows Notepad.")
    s = omnistream.OmniStream("http://x", transport=transport)
    with pytest.raises(ValueError):
        asyncio.run(s.check(frame(1), "Notepad opened"))


def test_a_failed_feed_leaves_the_stream_as_it_was():
    _, transport = fake_server(fail=True)
    s = omnistream.OmniStream("http://x", transport=transport)
    assert not asyncio.run(s.feed(frame(1)))
    assert s.frames == [] and s.last_seq is None


def test_stream_url_and_click_slots(monkeypatch):
    monkeypatch.delenv("ECHO_STREAM_URL", raising=False)
    assert omnistream.url() == ""
    assert "id_slot" not in swoop.minicpm_request([], "p", None, 5)
    monkeypatch.setenv("ECHO_STREAM_URL", "http://127.0.0.1:8081/v1/")
    assert omnistream.url() == "http://127.0.0.1:8081"
    # The prewarm and the click share slot 0; zoom crops and checks never evict it.
    full = Image.new("RGB", (64, 36))
    assert {swoop.minicpm_body(full, t)["id_slot"] for t in ("", "OK", "Save")} == {0}
    assert swoop.minicpm_body(full, "OK", detail=True)["id_slot"] == 1
    assert swoop.minicpm_request([], "p", None, 5)["id_slot"] == 1


def test_done_is_refused_once_when_the_stream_sees_a_dialog_left_open():
    from freefall.live.agent import LiveAgent  # noqa: F401  (import check)
    from freefall.live import agent as agent_mod

    class Stream:
        def __init__(self, answer):
            self.answer, self.asked = answer, 0

        async def check(self, after, description, timeout=3.0):
            self.asked += 1
            return self.answer

    class Fake:
        _dialog_left_open = agent_mod.LiveAgent._dialog_left_open

    for answer, request, expect in [("yes", "save it as answer.txt", True), ("no", "save it as answer.txt", False),
                                    ("yes", "open the display settings", False)]:
        f = Fake()
        f.stream = Stream(answer)
        f.job_t = 1.0
        f.request_text = request
        f.trace = []
        f.s = SimpleNamespace(ring=SimpleNamespace(newest=lambda: None), clock=SimpleNamespace(now=lambda: 0.0))
        assert asyncio.run(f._dialog_left_open()) is expect
        assert asyncio.run(f._dialog_left_open()) is False  # once per job
