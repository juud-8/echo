"""Echo: stream the screen into a local planner (llama.cpp) as it changes.

A local vision model spends most of a planning call reading the screenshot
(~0.5-1.1 s on an RX 7800 XT). Like a live model, this keeps the newest
changed screen already read into the server's prompt cache, so a planning
call with that same frame only reads the request text (~0.2-0.3 s measured,
bench/live_vision/prewarm_planner.py, 2026-12-17).

The planner must send the same system text and the frame's image first (the
OpenAI-compatible payload does), and the server must cache prompts
(llama-server does by default). One request at a time: planning holds `lock`.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import io
import os
import time

import httpx

WIDTH = int(os.environ.get("ECHO_PLAN_STREAM_W", "1024"))  # planner pictures; 0.5 s a read at 1024 vs 1.1 s at 1280


class ScreenStream:
    def __init__(self, ring, base_url: str, system: str, model: str = "local"):
        self.ring = ring
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.system = system
        self.model = model
        self.lock = asyncio.Lock()
        self.warm = None  # frame the server has read
        self.warm_changes = -1  # ring.changes when it was taken
        self.reads = 0
        self._task: asyncio.Task | None = None
        self._small: dict[int, object] = {}

    def shrink(self, frame):
        """The frame at the planner's width. The same object for the same frame, so the
        bytes the planner sends match what was streamed in (the cache needs that)."""
        if frame is None or not WIDTH or frame.width <= WIDTH:
            return frame
        got = self._small.get(frame.seq)
        if got is not None:
            return got
        from PIL import Image

        im = Image.open(io.BytesIO(frame.jpeg)).convert("RGB")
        h = round(im.height * WIDTH / im.width)
        buf = io.BytesIO()
        im.resize((WIDTH, h), Image.LANCZOS).save(buf, "JPEG", quality=85)
        small = dataclasses.replace(frame, jpeg=buf.getvalue(), width=WIDTH, height=h)
        if len(self._small) > 16:
            self._small.clear()
        self._small[frame.seq] = small
        return small

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task

    async def _loop(self) -> None:
        async with httpx.AsyncClient(timeout=60) as client:
            while True:
                changes = self.ring.changes
                frame = self.shrink(self.ring.newest())
                if frame is not None and changes != self.warm_changes:
                    async with self.lock:
                        await self._read(client, frame, changes)
                    continue
                await self.ring.wait_for(lambda _f, c=changes: self.ring.changes != c, timeout=2.0)

    async def _read(self, client: httpx.AsyncClient, frame, changes: int) -> None:
        body = {"model": self.model, "max_tokens": 1, "cache_prompt": True, "messages": [
            {"role": "system", "content": self.system},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": frame.data_url()}}]},
        ]}
        try:
            r = await client.post(self.url, json=body)
            r.raise_for_status()
        except Exception:
            return
        self.warm, self.warm_changes = frame, changes
        self.reads += 1

    async def frame_for_plan(self, min_seq: int, wait_s: float = 2.5):
        """A frame the server has already read that was captured at or after min_seq
        (after the last actions settled). Waits for the read under way, up to wait_s."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        while loop.time() < deadline:
            if self.warm is not None and self.warm.seq >= min_seq:
                return self.warm
            await asyncio.sleep(0.02)
        return None


def _thumb_signature(jpeg: bytes) -> bytes | None:
    """Tiny 64x36 grayscale thumbnail (~0.5 ms) used to tell sparse 2-107 px
    desktop noise (blinking caret, taskbar tick) apart from a real UI change."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(jpeg)) as im:
            return im.convert("L").resize((64, 36), Image.Resampling.BILINEAR).tobytes()
    except Exception:
        return None


def _visually_same(sig_a: bytes | None, sig_b: bytes | None, *, max_changed_frac: float = 0.005) -> bool:
    """True when two 64x36 thumbnails agree on > 99.5% of cells (<= 11/2304 cells
    moving by > 12 intensity levels). Real dialogs/menus/windows move dozens to
    hundreds of cells; 2-107 px desktop noise moves 0-2 cells."""
    if sig_a is None or sig_b is None or len(sig_a) != len(sig_b):
        return False
    changed = sum(1 for a, b in zip(sig_a, sig_b) if abs(a - b) > 12)
    return (changed / len(sig_a)) <= max_changed_frac


_checks_waiting = 0  # step checks on the local model right now


@contextlib.contextmanager
def checks_first():
    """No new screen read-ahead while a step check waits. 2026-12-21: three read-aheads in a
    row (1.2 s each) made the check miss its 2.5 s limit, and Echo planned the step again."""
    global _checks_waiting
    _checks_waiting += 1
    try:
        yield
    finally:
        _checks_waiting -= 1


class ClickPrewarm:
    """One cancellable read of the latest screen, only while a cloud plan is pending.

    Tolerates sparse desktop noise (so 2-107 px taskbar/cursor churn never
    cancels an in-flight vision prefill on llama-server) and exposes the exact
    warmed `Frame` so `SwoopGrounder.locate` gets a 100% KV prefix hit (~17 ms
    prompt eval instead of 1,100 ms cold).
    """

    def __init__(self, kind, url, transport, zoom):
        self.kind, self.url, self.transport, self.zoom = kind, url, transport, zoom
        self.watcher = self.read = None
        self.stats = {}
        self._warm_frame = None
        self._warm_sig: bytes | None = None
        self._inflight_sig: bytes | None = None
        self._inflight_frame = None
        self._inflight_started: float = 0.0

    def _body(self, frame):
        from PIL import Image
        from . import owl, swoop

        with Image.open(io.BytesIO(frame.jpeg)) as img:
            full = img.convert("RGB")
        if self.kind == "owl":
            payload = owl.body(owl.first_image(full), "")
        else:
            payload = swoop.minicpm_body(full, "", scores=self.zoom)
        payload["max_tokens"] = 1
        return payload

    def matching_warm_frame(self, frame):
        """Return the exact `Frame` already warmed in llama-server's KV cache if
        it visually matches `frame` (same size/window and <= 0.5% thumbnail diff)."""
        wf = self._warm_frame
        if wf is None or frame is None:
            return None
        if wf.jpeg == frame.jpeg:
            return wf
        if (wf.width, wf.height) != (frame.width, frame.height):
            return None
        if wf.meta.get("window") != frame.meta.get("window"):
            return None
        sig = _thumb_signature(frame.jpeg)
        if _visually_same(self._warm_sig, sig):
            return wf
        return None

    async def await_matching_warm_frame(self, frame, *, min_elapsed: float = 0.65, max_wait: float = 0.55):
        """Return a matching warmed frame immediately if ready, or briefly await
        an almost-finished matching prewarm (>= `min_elapsed` on GPU) rather than
        killing a 90%-complete vision encode and restarting cold."""
        warm = self.matching_warm_frame(frame)
        if warm is not None or frame is None:
            return warm
        read = self.read
        inf = self._inflight_frame
        if (
            read is None
            or read.done()
            or inf is None
            or (time.monotonic() - self._inflight_started) < min_elapsed
        ):
            return None
        if (inf.width, inf.height) != (frame.width, frame.height):
            return None
        if inf.meta.get("window") != frame.meta.get("window"):
            return None
        sig = _thumb_signature(frame.jpeg)
        if not _visually_same(self._inflight_sig, sig):
            return None
        try:
            await asyncio.wait({read}, timeout=max_wait)
        except Exception:
            return None
        return self.matching_warm_frame(frame)

    def stop_watcher(self):
        """Stop scheduling new prewarms while letting an already in-flight read
        finish populating the KV cache during AX resolution."""
        if self.watcher is not None:
            self.watcher.cancel()
            self.watcher = None

    def stop(self):
        # Never acquire the planner lock or wait for a server to acknowledge cancellation.
        for task in (self.watcher, self.read):
            if task is not None:
                task.cancel()
        self.watcher = self.read = None
        self._inflight_sig = None
        self._inflight_frame = None
        self._inflight_started = 0.0

    def start(self, ring, entry):
        newest = ring.newest() if ring is not None else None
        sig = _thumb_signature(newest.jpeg) if newest is not None else None
        # If lookahead already started warming this exact screen, keep that read
        # alive instead of cancelling it into a GPU zombie on llama-server!
        keep_inflight = (
            self.read is not None
            and not self.read.done()
            and sig is not None
            and _visually_same(self._inflight_sig, sig)
        )
        if self.watcher is not None:
            self.watcher.cancel()
            self.watcher = None
        if not keep_inflight:
            if self.read is not None:
                self.read.cancel()
                self.read = None
            self._inflight_sig = None
            self._inflight_frame = None
            self._inflight_started = 0.0
        self.stats = entry["grounder_cache"] = {"kind": self.kind, "reads": 0}
        if self._warm_frame is not None and sig is not None and _visually_same(self._warm_sig, sig):
            self.stats["reads"] = 1
        self.watcher = asyncio.create_task(self._watch(ring))

    async def _watch(self, ring):
        last_sig: bytes | None = self._inflight_sig or self._warm_sig
        while True:
            frame = ring.newest()
            if frame is None:
                return
            sig = await asyncio.to_thread(_thumb_signature, frame.jpeg)
            # Only restart prewarm on a REAL visual change (> 0.5% thumbnail diff),
            # never on sparse 2-107 px background noise or identical heartbeats.
            same_as_last = last_sig is not None and _visually_same(last_sig, sig)
            if not same_as_last:
                if self.read is not None and not self.read.done():
                    self.read.cancel()
                last_sig = sig
                self._inflight_sig = sig
                self._inflight_frame = frame
                self._inflight_started = time.monotonic()
                self.read = asyncio.create_task(self._read(ring, frame, sig))
            await ring.wait_for(lambda f, seq=frame.seq: f.seq > seq, timeout=2)

    async def _read(self, ring, frame, sig: bytes | None):
        try:
            payload = await asyncio.to_thread(self._body, frame)
            while _checks_waiting:
                await asyncio.sleep(0.03)
            newest = ring.newest()
            if newest is None or self.read is not asyncio.current_task():
                return
            if newest.jpeg != frame.jpeg:
                newest_sig = await asyncio.to_thread(_thumb_signature, newest.jpeg)
                if not _visually_same(sig, newest_sig):
                    return
            async with httpx.AsyncClient(base_url=self.url, transport=self.transport,
                                         trust_env=False, timeout=8) as client:
                response = await client.post("/chat/completions", json=payload)
                response.raise_for_status()
                if self.read is asyncio.current_task():
                    self._warm_frame = frame
                    self._warm_sig = sig
                    self._inflight_sig = None
                    self._inflight_frame = None
                    self._inflight_started = 0.0
                    self.stats["reads"] += 1
                    self.stats["warm_seq"] = newest.seq
        except Exception:
            # A speculative failure must not change the click path.
            return

    def observe(self, data):
        """Count cache reuse on real first passes only. Missing timings are unknown."""
        timing = data.get("timings")
        timing = timing if isinstance(timing, dict) else {}
        usage = data.get("usage")
        details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
        cached = timing.get("cache_n", details.get("cached_tokens") if isinstance(details, dict) else None)
        if isinstance(cached, int) and cached >= 0:
            samples = self.stats.setdefault("clicks", [])
            samples.append({"cached_tokens": cached, "prompt_tokens": timing.get("prompt_n"),
                            "prompt_ms": timing.get("prompt_ms")})
            self.stats["hits"] = self.stats.get("hits", 0) + int(cached > 0)


@contextlib.contextmanager
def warm_clicks(grounder, ring, entry):
    warmer = getattr(grounder, "warmer", None)
    if not isinstance(warmer, ClickPrewarm) or os.environ.get("ECHO_GROUND_STREAM", "1") == "0":
        yield
        return
    warmer.start(ring, entry)
    try:
        yield
    finally:
        # Stop watching for new frames, but let an in-flight prewarm finish its
        # last ~130 ms during AX resolution instead of cancelling at 1.0 s.
        warmer.stop_watcher()
