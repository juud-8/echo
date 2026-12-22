"""Fixes from the 2026-12-21 review of failed real tasks."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from freefall.live import omnistream
from freefall.live.agent import CLICKER_DOWN, NO_DIALOG, LiveAgent, line_ran
from freefall.live.resolve import SwoopGrounder

from test_echo_omnistream import frame


def test_file_and_plan_lines_count_as_run():
    assert line_ran('file.mkdir "Documents\\x"  -> created')
    assert line_ran("ticked 2. save it") and line_ran("click 1 2 (ok)")
    assert not line_ran("click 1 2 (denied: risk 1.00)") and not line_ran("")


def test_a_dead_click_server_is_not_a_missing_target():
    def refuse(request):
        raise httpx.ConnectError("refused")

    g = SwoopGrounder("minicpm:http://127.0.0.1:1/v1", transport=httpx.MockTransport(refuse))
    assert asyncio.run(g.locate("OK", frame(1))) is None
    assert g.down
    assert "click finder" in CLICKER_DOWN


def _saver(window_after):
    """An agent that pressed ctrl+s in window 7; `window_after` is in front now."""
    f = SimpleNamespace(seq=2, meta={"window": window_after, "settled": True}, changed=True)
    before = SimpleNamespace(seq=1, meta={"window": 7, "settled": True}, changed=False)

    async def wait_for(test, timeout=0):
        return f

    ring = SimpleNamespace(seq=2, newest=lambda: f, latest=lambda n: [before, f], wait_for=wait_for)
    a = object.__new__(LiveAgent)
    a.s = SimpleNamespace(ring=ring, capabilities=("settled",),
                          state={"front_title": "answer.txt - Notepad", "ax_focus": {"role": "document"}})
    return a


def test_no_save_dialog_means_the_path_is_not_typed():
    a = _saver(7)
    assert asyncio.run(a._settle_between_chunks("press ctrl+s", ["press alt+n", 'type "C:\\x"'], 1)) == NO_DIALOG
    b = _saver(9)
    b.s.state = {"front_title": "Save as", "ax_focus": {"role": "field"}}
    assert asyncio.run(b._settle_between_chunks("press ctrl+s", ["press alt+n", 'type "C:\\x"'], 1)) is None


def test_a_stream_check_is_bounded_and_never_answers_about_an_old_frame():
    async def slow(request):
        await asyncio.sleep(5)

    s = omnistream.OmniStream("http://x", transport=httpx.MockTransport(slow))
    with pytest.raises(TimeoutError):
        asyncio.run(s.check(frame(1), "saved", timeout=0.2))
    assert s.frames == [] and s.n == 0  # the cancelled frame is gone

    s = omnistream.OmniStream("http://x", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(ValueError):
        asyncio.run(s.check(frame(1), "saved", timeout=1))
