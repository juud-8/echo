"""Echo: the screen as a live stream into the local MiniCPM-o 4.5.

One copy of the model (base MiniCPM-o + Echo's click LoRA, applied only to
click requests) serves both: llama-server keeps a slot for the stream whose
prompt is the frames seen so far, so each new frame is the only thing it has
to process (prompt-prefix reuse, `cache_prompt`), and a question about the
screen is a few text tokens on top of frames it has already read. Measured
2026-12-21 on an RX 7800 XT with 1024 px frames: ~0.6 s per new frame in the
background, ~0.45-0.55 s to a short answer about the screen, against ~1.3 s
with the screenshot sent alongside the question. Same 10.3 GB of VRAM as the
click model alone: the stream is just a third slot on it.

The prompt only ever grows by one frame at the end; past MAX_FRAMES it is cut
back to the newest KEEP_FRAMES (one slower step, then cheap again).
Frames that look the same as the last one fed are skipped.
"""
from __future__ import annotations

import asyncio
import os
import time
from io import BytesIO

import httpx
from PIL import Image, ImageChops

from . import swoop

STREAM_SLOT = 2           # clicks and checks use slots 0 and 1 (swoop.minicpm_request)
MAX_FRAMES = 12
KEEP_FRAMES = 4
WIDTH = 1024              # 208 tokens a frame (0.6 s) instead of 473 (1.3 s); same answers in tests
FEED_INTERVAL_S = 1.0
SYSTEM = ("You watch the user's Windows screen as a live stream of numbered frames, oldest first. Older frames "
          "are only history: the screen may have changed since. Questions are about the newest frame unless they say otherwise.")


def url() -> str:
    """ECHO_STREAM_URL: the local llama-server's base, e.g. http://127.0.0.1:8081 (set by Echo's bridge)."""
    return os.environ.get("ECHO_STREAM_URL", "").strip().rstrip("/").removesuffix("/v1")


def _thumb(jpeg: bytes) -> Image.Image:
    with Image.open(BytesIO(jpeg)) as im:
        return im.convert("L").resize((64, 36))


def frame_part(frame) -> dict:
    with Image.open(BytesIO(frame.jpeg)) as im:
        im = im.convert("RGB")
        if im.width > WIDTH:
            im = im.resize((WIDTH, round(im.height * WIDTH / im.width)), Image.LANCZOS)
        return swoop.minicpm_image(im)


def same_screen(a: bytes, b: bytes) -> bool:
    """Cheap: no visible change between two frames (a cursor blink or clock tick passes)."""
    try:
        diff = ImageChops.difference(_thumb(a), _thumb(b))
    except Exception:
        return False
    return sum(1 for p in diff.tobytes() if p > 12) <= 2


class OmniStream:
    def __init__(self, base_url: str, *, transport=None):
        self.base_url = base_url
        self.transport = transport
        self.lock = asyncio.Lock()
        self.frames: list[dict] = []     # content parts, oldest first: a "Frame N:" label, then its image
        self.n = 0
        self.last_seq: int | None = None
        self.last_jpeg: bytes | None = None
        self.fed_mono = 0.0

    async def _complete(self, tail_text: str, max_tokens: int, timeout: float) -> str:
        body = {
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": [*self.frames, {"type": "text", "text": tail_text}]}],
            "max_tokens": max_tokens, "temperature": 0, "cache_prompt": True, "id_slot": STREAM_SLOT,
            "lora": [{"id": 0, "scale": 0.0}], "chat_template_kwargs": {"enable_thinking": False},
        }
        async with httpx.AsyncClient(base_url=self.base_url, timeout=timeout, transport=self.transport,
                                     trust_env=False) as client:
            r = await client.post("/v1/chat/completions", json=body)
            r.raise_for_status()
            return (r.json()["choices"][0]["message"].get("content") or "").strip()

    async def feed(self, frame) -> bool:
        """Add the frame to the stream and let the server read it now, so a later
        question does not wait for it. False if it was not new or the server failed."""
        if frame is None or (self.last_seq is not None and frame.seq <= self.last_seq):
            return False  # seen, or older than what the stream already shows
        if self.last_jpeg is not None and await asyncio.to_thread(same_screen, self.last_jpeg, frame.jpeg):
            self.last_seq = frame.seq
            return False
        async with self.lock:
            if self.last_seq is not None and frame.seq <= self.last_seq:
                return False  # the feeder took it while we waited
            part = await asyncio.to_thread(frame_part, frame)
            before = self.frames
            self.n += 1
            self.frames = self.frames + [{"type": "text", "text": f"Frame {self.n}:"}, part]
            if len(self.frames) > 2 * MAX_FRAMES:
                self.frames = self.frames[-2 * KEEP_FRAMES:]
            try:
                await self._complete("ok", 1, 30.0)
            except BaseException as exc:  # a check that ran out of time cancels this too
                self.frames = before
                self.n -= 1
                if not isinstance(exc, Exception):
                    raise
                return False
            self.last_seq, self.last_jpeg = frame.seq, frame.jpeg
            self.fed_mono = time.monotonic()
            return True

    async def ask(self, question: str, *, timeout: float = 3.0, max_tokens: int = 80) -> str:
        """A short answer about the screen as the stream last saw it."""
        async with self.lock:
            async with asyncio.timeout(timeout):
                return await self._complete(question, max_tokens, timeout)

    async def check(self, after, description: str, *, timeout: float = 3.0) -> str:
        """Echo's step check through the stream: has `description` happened on
        screen? It has seen the frames before and after. "yes" or "no"."""
        async with asyncio.timeout(timeout):  # the wait for the feeder counts too
            await self.feed(after)
            if self.last_seq is None or self.last_seq < after.seq:
                raise ValueError("the stream did not take the new frame")
            answer = await self.ask(
                f"Look only at frame {self.n}, the screen now. In frame {self.n}, is this true: {description}? Answer only yes or no.",
                timeout=timeout, max_tokens=3,
            )
        word = answer.strip().strip(".!\"' ").split()[0].lower() if answer.strip() else ""
        if word not in ("yes", "no"):
            raise ValueError(f"invalid stream check answer: {answer[:60]!r}")
        return word

    async def run(self, ring, active) -> None:
        """Feed the newest frame about once a second while `active()` is true."""
        while True:
            if active():
                try:
                    await self.feed(ring.newest())
                except Exception:
                    pass
            await asyncio.sleep(FEED_INTERVAL_S)
