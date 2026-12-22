"""Echo's own speech: text to phonemes, the speech server when files are missing, and a real round trip."""

import asyncio
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from freefall.audio import kokoro, local_speech
from freefall.live import local

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "local-ai" / "stt_server.py"
VOICE = ROOT / "local-ai" / "voices" / "kokoro"
words_only = pytest.mark.skipif(not kokoro.dictionary_installed(), reason="misaki is not installed")


def server_module():
    spec = importlib.util.spec_from_file_location("echo_stt_server", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- text --------------------------------------------------------------------
@pytest.mark.parametrize(
    "text, said",
    [
        ("It costs $1,234.50.", "It costs one thousand two hundred thirty four dollars and fifty cents ."),
        ("$1 and $0.99", "one dollar and ninety nine cents"),
        ("At 3:05 pm", "At three oh five P M"),
        ("At 9 AM", "At nine A M"),
        ("2026, the 21st", "twenty twenty six, the twenty first"),
        ("In 2005", "In two thousand five"),
        ("20% of 3.5", "twenty percent of three point five"),
        ("report_v2.docx", "report v two dot docx"),
        ("192.168.1.1", "one hundred ninety two dot one hundred sixty eight dot one dot one"),
        ("code 00482", "code zero zero four eight two"),
        ("-5 degrees", "minus five degrees"),
        ("https://www.example.com/a", "example dot com a"),
    ],
)
def test_numbers_and_file_names_become_words(text, said):
    assert " ".join(kokoro.words(text).split()) == said


@words_only
def test_every_word_gets_a_sound_the_model_knows():
    for text in ("Done. I opened Notepad.", "Zxqv Kubernetes Spotify GitHub café naïve", "VS Code and OBS", "Wi-Fi's off!"):
        ps = kokoro.phonemes(text)
        assert ps and all(c in kokoro._VOCAB for c in ps)
        assert len(ps.split()) >= len(text.split()) - 1, text
    assert kokoro.phonemes("the apple") == "ði " + kokoro.phonemes("apple")
    assert kokoro.phonemes("the file").startswith("ðə ")
    assert kokoro.phonemes("I record it") != kokoro.phonemes("the record it")  # verb, noun


@words_only
def test_text_with_nothing_to_say_is_silence_not_an_error():
    for text in ("", "   ", "!!!", "…", "你好", "\x00"):
        assert kokoro.pieces(kokoro.phonemes(text)) == []


def test_long_text_is_cut_at_sentences_and_loses_nothing():
    ps = ("aaa bbb ccc, ddd. " * 200).strip()
    got = kokoro.pieces(ps)
    assert all(len(p) <= kokoro.MAX_PHONEMES for p in got)
    assert " ".join(got) == ps and all(p.endswith(".") for p in got)
    solid = "a" * 1300
    assert "".join(kokoro.pieces(solid)) == solid


def test_no_gpl_package_is_needed_or_listed():
    pins = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    installer = (ROOT / "installer" / "build_installer.ps1").read_text(encoding="utf-8-sig")
    listed = "\n".join(line for line in pins.splitlines() if line.strip().startswith('"'))
    for gpl in ("phonemizer", "espeak", "piper", "misaki["):
        assert gpl not in listed.lower() and gpl not in installer.lower()
    for name in ("misaki", "addict", "regex"):
        assert re.search(rf'"{name}==([\d.]+)', listed)[1] == re.search(rf'"{name}==([\d.]+)"', installer)[1]


def test_long_replies_are_spoken_sentence_by_sentence():
    text = "I moved the three invoices into the Paid folder. Two of them were from March. Do you want me to email them?"
    parts = local._spoken_parts(text)
    assert len(parts) > 1 and " ".join(parts) == text
    assert local._spoken_parts("Done.") == ["Done."] and local._spoken_parts("  ") == []
    assert local._spoken_parts("It is version 1.0.4 of the app.") == ["It is version 1.0.4 of the app."]


# --- the server without its files --------------------------------------------
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def ask(port: int, path: str, body: bytes | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def wait_for(port: int, ready, seconds: float = 90) -> dict:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            got = json.loads(ask(port, "/health")[1])
            if ready(got):
                return got
        except OSError:
            pass
        time.sleep(0.2)
    raise AssertionError("the speech server did not get there")


@pytest.fixture
def run_server():
    procs = []

    def start(**env):
        port = free_port()
        full = {**os.environ, "ECHO_STT_PORT": str(port), **env}
        procs.append(subprocess.Popen([sys.executable, "-I", str(SERVER)], env=full, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL))
        return port, procs[-1]

    yield start
    for p in procs:
        p.kill()
        p.communicate()


def test_the_server_stays_up_and_says_what_is_missing(run_server, tmp_path):
    port, proc = run_server(FREEFALL_MODELS_DIR=str(tmp_path))
    got = wait_for(port, lambda h: h["stt"] != "loading", 30)
    assert got["status"] == "ok" and got["stt"] == "missing" and got["problems"]
    code, body = ask(port, "/transcribe?rate=16000", b"\0" * 32000)
    said = json.loads(body)["error"]
    assert code == 503 and "NoModel" not in said and len(said) < 240
    if local_speech.runtime_available():
        assert "not downloaded" in said and "Restart Echo" in said
    assert proc.poll() is None  # it used to crash here

    # The brain passes that sentence on instead of an exception name.
    with pytest.raises(local.SpeechUnavailable) as exc:
        asyncio.run(local.http_stt(b"\0" * 32000, 16000, f"http://127.0.0.1:{port}"))
    assert local._speech_error("local speech", exc.value) == f"local speech: {said}"


def test_a_missing_part_starts_working_when_its_files_arrive():
    mod = server_module()
    why = ["not here yet"]
    part = mod.Part(lambda: "model", lambda: why[0], "Speech")
    with part.lock, pytest.raises(mod.Unavailable, match="not here yet"):
        part.get()
    assert part.state == "missing"
    why[0] = None
    with part.lock, pytest.raises(mod.Unavailable):
        part.get()  # not looked for on every request
    part.tried -= mod.RETRY_S
    with part.lock:
        assert part.get() == "model"
    assert part.state == "ready" and part.problem is None


def test_a_damaged_model_is_reported_and_does_not_end_the_server(monkeypatch):
    mod = server_module()

    def broken():
        raise ValueError("bad protobuf")

    monkeypatch.setattr(mod, "STT", mod.Part(broken, lambda: None, "Speech recognition"))
    monkeypatch.setattr(mod, "TTS", mod.Part(lambda: "voice", lambda: None, "My voice"))
    server = mod._Server(("127.0.0.1", 0), mod.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        got = wait_for(port, lambda h: h["stt"] == "missing" and h["tts"] == "ready", 10)
        assert "did not load (ValueError)" in got["problems"][0]
        assert ask(port, "/transcribe", b"\0\0")[0] == 503
        assert ask(port, "/speak", "Hola, ¿qué tal está el día?".encode())[0] == 503  # no Spanish voice shipped
        assert ask(port, "/transcribe", b"")[0] == 400 and ask(port, "/nothing", b"x")[0] == 404
        assert ask(port, "/speak", b"x" * 4001)[0] == 400
    finally:
        server.shutdown()
        server.server_close()


def test_short_replies_are_made_once(monkeypatch):
    mod = server_module()
    made = []

    class Fake:
        def __init__(self, *a, **k):
            pass

        def speak(self, text, *a):
            made.append(text)
            return text.encode()

    monkeypatch.setattr(mod.kokoro, "Kokoro", Fake)
    voice = mod.Voice()
    assert voice.speak("Done.") == b"Done." and made == ["Done."]
    long = "x" * 61
    assert voice.speak(long) == voice.speak(long) == long.encode() and made.count(long) == 2
    for i in range(mod.Voice.KEEP + 5):
        voice.speak(str(i))
    assert len(voice.said) == mod.Voice.KEEP and "Done." not in voice.said


# --- downloads ----------------------------------------------------------------
def test_the_first_run_downloads_exactly_what_the_speech_server_looks_for(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("echo_wizard_voice", ROOT / "installer" / "echo_setup_wizard.py")
    wizard = importlib.util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(ROOT / "installer"))
    spec.loader.exec_module(wizard)
    monkeypatch.setenv("FREEFALL_MODELS_DIR", str(tmp_path))
    manifest = wizard.load_manifest(ROOT / "installer" / "models.json")
    speech = [m for m in wizard.with_speech_files(wizard.select_models_for_hardware(manifest, 0.1)) if m["id"] == "parakeet_stt"]
    model = local_speech.MODELS["parakeet:v3"]
    got = {Path(m["dest_rel"]): (m["url"], m["bytes"], m["sha256"]) for m in speech}
    assert got == {
        local_speech.model_dir("parakeet:v3") / name: (
            f"https://huggingface.co/{model.repo}/resolve/{model.revision}/{remote}", size, sha)
        for name, (remote, size, sha) in model.files.items()
    }


# --- the real models, on a PC that has them -----------------------------------
real_models = Path.home() / ".freefall" / "models"


@pytest.mark.skipif(
    not (kokoro.dictionary_installed() and local_speech.runtime_available() and (VOICE / "kokoro-v1.0.onnx").is_file()
         and (real_models / local_speech.MODELS["parakeet:v3"].folder / "encoder-model.int8.onnx").is_file()),
    reason="the speech model and the voice are not on this PC")
def test_what_echo_says_is_what_echo_hears(run_server):
    port, _ = run_server(FREEFALL_MODELS_DIR=str(real_models))
    assert wait_for(port, lambda h: "loading" not in (h["stt"], h["tts"]))["problems"] == []
    text = "Open the calendar and move the meeting with Anna to Thursday morning."
    code, pcm = ask(port, "/speak", text.encode())
    assert code == 200 and 2 * 24000 * 2 < len(pcm) < 10 * 24000 * 2  # two to ten seconds of sound
    code, body = ask(port, "/transcribe?rate=24000", pcm)
    heard = re.sub(r"[^a-z0-9 ]", "", json.loads(body)["text"].lower())
    assert code == 200 and heard == re.sub(r"[^a-z ]", "", text.lower())
