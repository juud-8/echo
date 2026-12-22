"""Echo: on-device speech-to-text & text-to-speech for local Live (no cloud).

POST /transcribe?rate=16000 with raw mono PCM16LE -> {"text": "..."}.
POST /speak with UTF-8 text -> raw mono PCM16LE at 24 kHz:
  - English: Kokoro-82M ONNX (Apache-2.0, local CPU via onnxruntime), see
    freefall/audio/kokoro.py. No GPL package is needed.
  - Spanish: Piper (es_ES-davefx-medium.onnx), only if the user installed Piper
    themselves (GPL-3.0, so Echo does not ship it) - never Windows SAPI.
GET /health -> {"status": "ok", "stt": STATE, "tts": STATE, "problems": [...]}, where
  STATE is "ready", "loading" or "missing" and each problem is one sentence with its fix.

The server stays up when a model or package is missing: that half answers 503 with
{"error": the same sentence}, and it starts working as soon as the files are there.
Uses Freefall's own Parakeet v3 (ONNX, CPU, hash-checked install,
~0.2 s for a 5 s request on a Ryzen 5 7600). Listens on 127.0.0.1 only.
Run with .venv\\Scripts\\python.exe (it has onnx-asr).
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

_ROOT = Path(__file__).resolve().parent.parent
for _src in (_ROOT / "freefall-src" / "src", _ROOT / "src"):
    if _src.is_dir():
        sys.path.insert(0, str(_src))
from freefall.audio import kokoro  # noqa: E402
from freefall.audio import local_speech as ls  # noqa: E402

log = logging.getLogger("echo.speech")
PORT = int(os.environ.get("ECHO_STT_PORT", "8793"))
MAX_BYTES = 16_000 * 2 * 60  # one minute at 16 kHz
SPEC = "parakeet:v3"
VOICES = Path(__file__).resolve().parent / "voices"
KOKORO_DIR = VOICES / "kokoro"
KOKORO_VOICE = os.environ.get("ECHO_KOKORO_VOICE", "af_heart")
KOKORO_SPEED = float(os.environ.get("ECHO_KOKORO_SPEED", "1.05"))
SPANISH = re.compile(r"[áéíóúñ¿¡]|\b(el|la|los|las|de|que|y|en|un|una|está|listo|hecho|no he|he )\b", re.I)
RETRY_S = 5.0  # a missing model is looked for again this often


class _Server(ThreadingHTTPServer):
    """Binds the port exclusively: on Windows the default lets a second copy share it."""
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Unavailable(RuntimeError):
    """This half of speech cannot work now; the text says why and what to do."""


class Part:
    """Speech-to-text or the voice: loaded once, looked for again while it is missing."""

    def __init__(self, load: Callable[[], object], problem: Callable[[], str | None], what: str):
        self.load, self.find_problem, self.what = load, problem, what
        self.lock = threading.Lock()  # one load, and one use at a time
        self.model: object | None = None
        self.problem: str | None = None
        self.tried = 0.0

    @property
    def state(self) -> str:
        return "ready" if self.model is not None else "missing" if self.problem else "loading"

    def refresh(self) -> None:
        """Load it if it can be loaded now. Call with the lock held."""
        if self.model is not None or (self.problem and time.monotonic() - self.tried < RETRY_S):
            return
        self.tried = time.monotonic()
        try:
            problem = self.find_problem()
            if problem is None:
                self.model = self.load()
        except kokoro.NoVoice as exc:
            problem = str(exc)
        except Exception as exc:  # noqa: BLE001 - a damaged file or package: say so, stay up
            log.exception("%s did not load", self.what)
            problem = f"{self.what} did not load ({type(exc).__name__}). Details are in local-ai\\stt-server.log."
        if problem and problem != self.problem:
            log.warning("%s", problem)
        self.problem = problem
        if self.model is not None:
            log.info("%s ready in %.1f s", self.what, time.monotonic() - self.tried)

    def get(self):
        """The loaded model, or Unavailable. Call with the lock held."""
        self.refresh()
        if self.model is None:
            raise Unavailable(self.problem or f"{self.what} is still loading.")
        return self.model

    def health(self) -> str:
        if self.model is None and self.lock.acquire(blocking=False):  # not while it loads
            self.lock.release()
            threading.Thread(target=self._refresh, daemon=True).start()
        return self.state

    def _refresh(self) -> None:
        with self.lock:
            self.refresh()


def stt_problem() -> str | None:
    why = ls.problem(SPEC)
    if why is None:
        return None
    if ls.runtime_available() and not ls.installed(SPEC):
        return "My speech model is not downloaded, so I can't hear you. Restart Echo and it downloads by itself (about 640 MB)."
    return f"Speech recognition can't run: {why}"


def tts_problem() -> str | None:
    if not (KOKORO_DIR / "kokoro-v1.0.onnx").is_file() or not (KOKORO_DIR / "voices-v1.0.bin").is_file():
        return "My voice is not downloaded yet, so replies are text only. Restart Echo and it downloads by itself (about 340 MB)."
    if not kokoro.dictionary_installed():
        return ('My voice needs one more package, so replies are text only. In the Echo folder, run: '
                r'.\.venv\Scripts\python.exe -m pip install -e ".[local-stt]"')
    return None


class Voice:
    """Kokoro, with the short replies Echo says all day ("Done.") kept ready."""

    KEEP = 64  # at most 60 characters each: a few MB in all

    def __init__(self):
        self.kokoro = kokoro.Kokoro(KOKORO_DIR, threads=min(4, os.cpu_count() or 1))
        self.said: dict[str, bytes] = {}
        self.speak("Done.")  # also warms the model up

    def speak(self, text: str) -> bytes:
        pcm = self.said.pop(text, None) or self.kokoro.speak(text, KOKORO_VOICE, KOKORO_SPEED)
        if len(text) <= 60:
            self.said[text] = pcm  # the newest last
            if len(self.said) > self.KEEP:
                del self.said[next(iter(self.said))]
        return pcm


STT = Part(lambda: ls.Model(SPEC), stt_problem, "Speech recognition")
TTS = Part(Voice, tts_problem, "My voice")
_piper: dict = {}


def _speak_piper(text: str, lang: str) -> bytes | None:
    """The user's own Piper install, or None without one."""
    name = {"es": "es_ES-davefx-medium.onnx"}.get(lang, "en_US-lessac-medium.onnx")
    try:
        if lang not in _piper:
            from piper import PiperVoice

            _piper[lang] = PiperVoice.load(str(VOICES / name))
    except Exception:  # noqa: BLE001 - not installed, or no such voice
        return None
    from freefall.live.base import resample_pcm16

    v = _piper[lang]
    pcm = b"".join(c.audio_int16_bytes for c in v.synthesize(text))
    return resample_pcm16(pcm, v.config.sample_rate, kokoro.RATE)


def speak(text: str) -> bytes:
    lang = "es" if len(SPANISH.findall(text)) >= 2 else "en"
    if lang != "en" or os.environ.get("ECHO_TTS_ENGINE", "kokoro").lower() == "piper":
        pcm = _speak_piper(text, lang)
        if pcm:
            return pcm
        if lang != "en":
            raise Unavailable("I only have an English voice, so this reply is text only.")
    return TTS.get().speak(text)


def health() -> dict:
    stt, tts = STT.health(), TTS.health()
    return {"status": "ok", "stt": stt, "tts": tts, "problems": [p for p in (STT.problem, TTS.problem) if p]}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._send(200, health())

    def do_POST(self):
        url = urlparse(self.path)
        try:
            if url.path == "/speak":
                n = int(self.headers.get("Content-Length") or 0)
                if not 0 < n <= 4000:
                    return self._send(400, {"error": "bad length"})
                text = self.rfile.read(n).decode("utf-8", "replace").strip()
                with TTS.lock:
                    pcm = speak(text)
                return self._answer(200, "application/octet-stream", pcm)
            if url.path != "/transcribe":
                return self._send(404, {"error": "not found"})
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= MAX_BYTES:
                return self._send(400, {"error": "bad length"})
            try:
                rate = int(parse_qs(url.query).get("rate", ["16000"])[0])
            except ValueError:
                return self._send(400, {"error": "bad rate"})
            if not 8000 <= rate <= 48000:
                return self._send(400, {"error": "bad rate"})
            pcm = self.rfile.read(n)
            with STT.lock:
                text = STT.get().transcribe(pcm, rate)
            self._send(200, {"text": text})
        except Unavailable as exc:
            self._send(503, {"error": str(exc)})
        except (ConnectionError, TimeoutError):
            pass  # the brain stopped waiting (the user talked over the reply)
        except Exception as exc:  # noqa: BLE001 - one bad request never ends the server
            log.exception("%s failed", url.path)
            self._send(500, {"error": f"Speech failed ({type(exc).__name__})."})

    def _send(self, code: int, obj: dict):
        self._answer(code, "application/json", json.dumps(obj).encode())

    def _answer(self, code: int, kind: str, body: bytes):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main() -> None:
    # Take the port before loading a model, so a copy started while one runs exits at once.
    try:
        server = _Server(("127.0.0.1", PORT), Handler)
    except OSError:
        sys.exit(f"speech server already running on {PORT}")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    for part in (STT, TTS):  # no first-reply lag
        threading.Thread(target=part._refresh, daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
