"""The phone page: static files, and how a browser proves it has the token.

A browser can't set an Authorization header on a WebSocket, so the page offers
the subprotocols "echo.v1" and "bearer.<token>". Only "echo.v1" is sent back.
The bridge stays on 127.0.0.1: phone_link.py puts Tailscale in front of it.
"""

from __future__ import annotations

import hmac
import http
import io
from pathlib import Path

from websockets.datastructures import Headers
from websockets.http11 import Request, Response

HERE = Path(__file__).resolve().parent
PAGE = HERE / "phone"
PROTOCOL = "echo.v1"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/mic.js": ("mic.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}


def _icon() -> bytes:
    """echo.ico as a 180 px PNG on a solid square (iOS paints transparency black)."""
    from PIL import Image

    with Image.open(HERE / "echo.ico") as im:
        art = im.convert("RGBA").resize((148, 148), Image.Resampling.LANCZOS)
    out = Image.new("RGB", (180, 180), "#101418")
    out.paste(art, (16, 16), art)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def _reply(status: http.HTTPStatus, body: bytes, kind: str) -> Response:
    return Response(status.value, status.phrase, Headers([
        ("Content-Type", kind),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
        ("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; "
                                    "base-uri 'none'; form-action 'none'"),
        ("Connection", "close"),
    ]), body)


def authorized(request: Request, token: str) -> bool:
    """One credential, in the header (apps) or the subprotocol list (browsers)."""
    offered = [f"Bearer {p.strip()[7:]}" for h in request.headers.get_all("Sec-WebSocket-Protocol")
               for p in h.split(",") if p.strip().startswith("bearer.")]
    given = request.headers.get_all("Authorization") + offered
    return len(given) == 1 and hmac.compare_digest(given[0].encode(), f"Bearer {token}".encode())


def select_subprotocol(_connection, offered):
    # Clients that offer none (the Echo bar) are fine; the token is never echoed.
    return PROTOCOL if PROTOCOL in offered else None


def respond(path: str, request: Request, token: str) -> Response | None:
    """The page's own requests, or None when `path` is not one of them."""
    if path == "/pair-check":
        ok = authorized(request, token)
        return _reply(http.HTTPStatus.OK if ok else http.HTTPStatus.UNAUTHORIZED, b"", "text/plain")
    if path == "/icon.png":
        return _reply(http.HTTPStatus.OK, _icon(), "image/png")
    if path in FILES:
        name, kind = FILES[path]
        return _reply(http.HTTPStatus.OK, (PAGE / name).read_bytes(), kind)
    return None
