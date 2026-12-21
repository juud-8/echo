"""Echo: on-device speech-to-text & text-to-speech for local Live (no cloud).

POST /transcribe?rate=16000 with raw mono PCM16LE -> {"text": "..."}.
POST /speak with UTF-8 text -> raw mono PCM16LE at 24 kHz:
  - English: Kokoro-82M ONNX (Apache-2.0, local CPU via onnxruntime, misaki[en]
    dictionary G2P with fallback=None to avoid GPL espeak-ng), falling back to
    Piper only if Kokoro weights are missing or an OOV token cannot be phonemized.
  - Spanish: Piper (es_ES-davefx-medium.onnx) — never Windows SAPI.
Uses Freefall's own Parakeet v3 (ONNX, CPU, hash-checked install,
~0.2 s for a 5 s request on a Ryzen 5 7600). Listens on 127.0.0.1 only.
Run with freefall-src\\.venv\\Scripts\\python.exe (it has onnx-asr).
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

_ROOT = Path(__file__).resolve().parent.parent
for _src in (_ROOT / "freefall-src" / "src", _ROOT / "src"):
    if _src.is_dir():
        sys.path.insert(0, str(_src))
from freefall.audio import local_speech as ls  # noqa: E402

PORT = 8793
MAX_BYTES = 16_000 * 2 * 60  # one minute at 16 kHz


class _Server(ThreadingHTTPServer):
    """Binds the port exclusively: on Windows the default lets a second copy share it."""
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


# Take the port before loading the model, so a copy started while one runs exits at once.
try:
    SERVER = _Server(("127.0.0.1", PORT), BaseHTTPRequestHandler)
except OSError:
    sys.exit(f"speech server already running on {PORT}")
MODEL = ls.Model("parakeet:v3")
LOCK = threading.Lock()
VOICES = Path(__file__).resolve().parent / "voices"
KOKORO_DIR = VOICES / "kokoro"
KOKORO_VOICE = os.environ.get("ECHO_KOKORO_VOICE", "af_heart")
KOKORO_SPEED = float(os.environ.get("ECHO_KOKORO_SPEED", "1.05"))
_voices: dict = {}
_kokoro = None
_kokoro_g2p = None
_kokoro_failed = False
SPANISH = re.compile(r"[áéíóúñ¿¡]|\b(el|la|los|las|de|que|y|en|un|una|está|listo|hecho|no he|he )\b", re.I)

# Tech & app words absent from Misaki's standard English dictionary so Kokoro
# speaks them naturally without needing GPL espeak-ng fallback.
_CUSTOM_LEXICON = {
    "gmail": "gee mail",
    "youtube": "you tube",
    "github": "git hub",
    "chatgpt": "chat G P T",
    "excalidraw": "ex cali draw",
    "photoshop": "photo shop",
    "notepad": "note pad",
    "vscode": "V S code",
    "vs code": "V S code",
    "obs": "O B S",
    "wifi": "why fie",
    "wi-fi": "why fie",
    "localhost": "local host",
    "linkedin": "linked in",
    "whatsapp": "whats app",
    "huggingface": "hugging face",
}
_CUSTOM_LEXICON_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(_CUSTOM_LEXICON, key=len, reverse=True)) + r")\b",
    re.I,
)


def _load_kokoro():
    """Load Kokoro-82M ONNX + Misaki English dictionary G2P (no espeak-ng)."""
    global _kokoro, _kokoro_g2p, _kokoro_failed
    if _kokoro is not None and _kokoro_g2p is not None:
        return _kokoro, _kokoro_g2p
    if _kokoro_failed:
        return None, None
    model_path = KOKORO_DIR / "kokoro-v1.0.onnx"
    voices_path = KOKORO_DIR / "voices-v1.0.bin"
    if not (model_path.is_file() and voices_path.is_file()):
        _kokoro_failed = True
        return None, None
    try:
        from kokoro_onnx import Kokoro
        from misaki import en as misaki_en

        _kokoro_g2p = misaki_en.G2P(trf=False, british=False, fallback=None)
        _kokoro = Kokoro(str(model_path), str(voices_path))
        return _kokoro, _kokoro_g2p
    except Exception:
        _kokoro_failed = True
        return None, None


def _speak_kokoro(text: str) -> bytes | None:
    import numpy as np

    k, g2p = _load_kokoro()
    if k is None or g2p is None:
        return None
    normalized = _CUSTOM_LEXICON_RE.sub(lambda m: _CUSTOM_LEXICON[m.group(1).lower()], text)
    phonemes, _ = g2p(normalized)
    if not phonemes or "❓" in phonemes:
        # Cleanly fall back to Piper for rare OOV words instead of skipping them.
        return None
    samples, sr = k.create(phonemes, voice=KOKORO_VOICE, speed=KOKORO_SPEED, is_phonemes=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    if sr != 24_000:
        from freefall.live.base import resample_pcm16

        pcm = resample_pcm16(pcm, sr, 24_000)
    return pcm


def voice(lang: str):
    if lang not in _voices:
        from piper import PiperVoice

        name = {"es": "es_ES-davefx-medium.onnx"}.get(lang, "en_US-lessac-medium.onnx")
        _voices[lang] = PiperVoice.load(str(VOICES / name))
    return _voices[lang]


def speak(text: str) -> bytes:
    from freefall.live.base import resample_pcm16

    lang = "es" if len(SPANISH.findall(text)) >= 2 else "en"
    if lang == "en" and os.environ.get("ECHO_TTS_ENGINE", "kokoro").lower() != "piper":
        pcm = _speak_kokoro(text)
        if pcm:
            return pcm
    v = voice(lang)
    pcm = b"".join(c.audio_int16_bytes for c in v.synthesize(text))
    return resample_pcm16(pcm, v.config.sample_rate, 24_000)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        engine = "kokoro" if _kokoro is not None else "piper"
        self._send(200, {"status": "ok", "tts": engine})

    def do_POST(self):
        url = urlparse(self.path)
        if url.path == "/speak":
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= 4000:
                return self._send(400, {"error": "bad length"})
            text = self.rfile.read(n).decode("utf-8", "replace").strip()
            with LOCK:
                pcm = speak(text)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(pcm)))
            self.end_headers()
            self.wfile.write(pcm)
            return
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
        with LOCK:
            text = MODEL.transcribe(pcm, rate)
        self._send(200, {"text": text})

    def _send(self, code: int, obj: dict):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _preload():
    _load_kokoro()
    try:
        voice("en")
        voice("es")
    except Exception:
        pass


if __name__ == "__main__":
    threading.Thread(target=_preload, daemon=True).start()  # no first-reply lag
    SERVER.RequestHandlerClass = Handler
    SERVER.serve_forever()
