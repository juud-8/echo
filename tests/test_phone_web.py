"""The phone page: what is served without the key, and how a browser signs in."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

if sys.platform != "win32":
    pytest.skip("the bridge is Windows only", allow_module_level=True)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))

import bridge  # noqa: E402
import phone_link  # noqa: E402
import phone_web  # noqa: E402
from websockets.asyncio.client import connect  # noqa: E402
from websockets.asyncio.server import serve  # noqa: E402
from websockets.exceptions import InvalidStatus  # noqa: E402

TOKEN = "k" * 32


def run(check):
    async def go():
        hub = bridge.Hub(TOKEN)
        hub.activity = bridge.panel.activity.Activity(Path(tempfile.mkdtemp()))
        hub.jobs.folder = Path(tempfile.mkdtemp())
        hub.ff = Mock(live=False, voice=False, recording=False, task_running=False, send=AsyncMock(return_value=True))
        async with serve(hub.handler, "127.0.0.1", 0, process_request=hub.process_request,
                         select_subprotocol=phone_web.select_subprotocol) as server:
            await check(hub, "127.0.0.1:%d" % server.sockets[0].getsockname()[1])

    asyncio.run(go())


def get(url, **headers):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, b""


def test_page_files_are_public_and_never_hold_the_key():
    async def check(_hub, at):
        for path in ("/", "/app.js", "/mic.js", "/app.css", "/icon.png"):
            status, headers, body = await asyncio.to_thread(get, f"http://{at}{path}")
            assert status == 200 and body and TOKEN.encode() not in body, path
            assert "default-src 'self'" in headers["Content-Security-Policy"]
        for path in ("/token.txt", "/../token.txt", "/bridge.py", "/phone/index.html"):
            assert (await asyncio.to_thread(get, f"http://{at}{path}"))[0] == 404, path

    run(check)


def test_pair_check():
    async def check(_hub, at):
        url = f"http://{at}/pair-check"
        assert (await asyncio.to_thread(get, url))[0] == 401
        assert (await asyncio.to_thread(lambda: get(url, Authorization="Bearer nope")))[0] == 401
        assert (await asyncio.to_thread(lambda: get(url, Authorization=f"Bearer {TOKEN}")))[0] == 200

    run(check)


def test_browser_signs_in_by_subprotocol_and_the_key_is_not_echoed():
    async def check(_hub, at):
        async with connect(f"ws://{at}/v1", subprotocols=["echo.v1", f"bearer.{TOKEN}"]) as ws:
            assert ws.subprotocol == "echo.v1"
            assert TOKEN not in str(ws.response.headers)
            await ws.send(json.dumps({"type": "hello"}))
            assert json.loads(await ws.recv())["type"] == "hello"

    run(check)


@pytest.mark.parametrize("offer", [None, ["echo.v1"], ["echo.v1", "bearer.wrong"], ["echo.v1", "bearer."],
                                   ["echo.v1", f"bearer.{TOKEN}", "bearer.wrong"]])
def test_wrong_or_missing_key_is_refused(offer):
    async def check(_hub, at):
        with pytest.raises(InvalidStatus) as e:
            async with connect(f"ws://{at}/v1", subprotocols=offer):
                pass
        assert e.value.response.status_code == 401

    run(check)


def test_header_clients_still_connect_and_phones_get_no_local_powers():
    async def check(hub, at):
        async with connect(f"ws://{at}/v1", additional_headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
            assert ws.subprotocol is None
            hub.quit = Mock()
            await ws.send(json.dumps({"type": "app.quit"}))
            assert json.loads(await ws.recv())["type"] == "error"
            hub.quit.assert_not_called()

    run(check)


def test_qr_shape_and_size_limit():
    grid = phone_link.qr("https://desktop.tailnet.ts.net:8443/#key=" + TOKEN)
    assert len(grid) == len(grid[0]) == 33  # version 4
    with pytest.raises(ValueError):
        phone_link.qr("x" * 107)


def test_an_existing_serve_entry_is_noticed():
    host, port = "pc.ts.net", phone_link.HTTPS_PORT

    def config(handlers):
        return {"TCP": {str(port): {"HTTPS": True}}, "Web": {f"{host}:{port}": {"Handlers": handlers}}}

    assert phone_link.current_target({}, host) is None
    assert phone_link.current_target({"TCP": {"443": {"HTTPS": True}}}, host) is None
    assert phone_link.current_target(config({"/": {"Proxy": phone_link.TARGET}}), host) == phone_link.TARGET
    assert phone_link.current_target(config({"/": {"Path": "C:/x"}}), host) == "something else"
