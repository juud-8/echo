"""`doctor.ps1`: every line that needs something says what to do, and no key is ever shown."""

import json
import sys
from pathlib import Path

import pytest

from freefall import cli, echo_doctor
from freefall.audio import kokoro, local_speech

ROOT = Path(__file__).resolve().parents[1]
SECRET = "sk-ant-" + "synthetic" * 4
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Echo runs on Windows")


@pytest.fixture
def no_keys(monkeypatch):
    """No key in the environment, the registry or the key store of this computer."""
    import winreg

    for name in echo_doctor.PLANNERS.values():
        monkeypatch.delenv(name, raising=False)

    class Store:
        keys: dict = {}

        @classmethod
        def load_keys(cls):
            return cls.keys

    def none(*a):
        raise OSError

    monkeypatch.setattr(winreg, "QueryValueEx", none)
    monkeypatch.setattr(echo_doctor, "_module", lambda path: Store)
    return Store


def test_a_missing_key_names_it_and_the_menu(no_keys):
    line = echo_doctor.keys(ROOT, "anthropic:claude-haiku-5-5")
    assert "ANTHROPIC_API_KEY is missing" in line.status and "API keys" in line.fix
    no_keys.keys = {"OPENAI_API_KEY": SECRET}
    line = echo_doctor.keys(ROOT, "anthropic:claude-haiku-5-5")
    assert line.fix and "saved: OPENAI_API_KEY" in line.status and SECRET not in repr(line)


def test_a_saved_key_is_found_but_never_shown(no_keys):
    no_keys.keys = {"ANTHROPIC_API_KEY": SECRET}
    line = echo_doctor.keys(ROOT, "anthropic:claude-haiku-5-5")
    assert line.fix is None and "ANTHROPIC_API_KEY found" in line.status and "sk-" not in repr(line)
    assert echo_doctor.keys(ROOT, "ollama:qwen").fix is None  # a local planner needs none


def test_missing_speech_and_voice_say_what_to_do(tmp_path, monkeypatch):
    monkeypatch.setattr(local_speech, "problem", lambda spec: "The speech model parakeet:v3 is not downloaded.")
    monkeypatch.setattr(local_speech, "runtime_available", lambda: True)
    assert "downloads by itself" in echo_doctor.speech_model().fix
    monkeypatch.setattr(local_speech, "problem", lambda spec: None)
    assert echo_doctor.speech_model().fix is None

    assert "downloads by itself" in echo_doctor.voice(tmp_path).fix
    folder = tmp_path / "local-ai/voices/kokoro"
    folder.mkdir(parents=True)
    for name in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
        (folder / name).write_bytes(b"x")
    monkeypatch.setattr(kokoro, "dictionary_installed", lambda: False)
    assert "pip install" in echo_doctor.voice(tmp_path).fix
    monkeypatch.setattr(kokoro, "dictionary_installed", lambda: True)
    assert echo_doctor.voice(tmp_path).fix is None


def test_ports_held_by_something_else_are_named():
    assert echo_doctor.ports({}, False).fix is None
    assert echo_doctor.ports({8792: "Echo.exe (process 4)"}, True).fix is None
    line = echo_doctor.ports({8793: "other.exe (process 41)"}, False)
    assert "8793 for the speech" in line.status and "other.exe" in line.status and line.fix


@pytest.mark.parametrize(
    "vram, local, key, ok",
    [(0.1, False, True, True), (0.1, False, False, False), (12.0, True, True, True), (12.0, False, True, False)],
)
def test_clicks_without_a_strong_graphics_card_need_the_cloud(tmp_path, monkeypatch, vram, local, key, ok):
    class Setup:
        detect_gpu_adapter_name = staticmethod(lambda: "Some GPU")
        detect_gpu_vram_gb = staticmethod(lambda: vram)
        is_integrated_gpu = staticmethod(lambda v, n: v < 6)

    monkeypatch.setattr(echo_doctor, "_module", lambda path: Setup)
    if local:
        (tmp_path / "local-ai/models/echo-vision-1").mkdir(parents=True)
        (tmp_path / "local-ai/models/echo-vision-1/m.gguf").write_bytes(b"x")
    line = echo_doctor.clicks(tmp_path, key)
    assert (line.fix is None) is ok and "Some GPU" in line.status


def test_the_real_graphics_check_and_phone_link_load():
    assert "could not check" not in echo_doctor.clicks(ROOT, True).status
    assert echo_doctor.phone(ROOT, False).status != "not part of this copy"


def test_missing_programs_and_a_plain_freefall(tmp_path, monkeypatch):
    monkeypatch.delenv("ECHO_CLIENT", raising=False)
    line = echo_doctor.driver(tmp_path)
    assert "the Echo bar" in line.status and line.fix
    monkeypatch.setattr(echo_doctor, "echo_root", lambda: None)
    assert echo_doctor.check("anthropic:x") == []


def test_the_command_lists_fixes_and_sets_the_exit_code(monkeypatch, capsys):
    lines = [echo_doctor.Line("API key", "found"), echo_doctor.Line("speech model", "not downloaded", "Start Echo.")]
    monkeypatch.setattr(echo_doctor, "check", lambda provider: lines)
    assert cli.main(["doctor", "--echo"]) == 1
    out = capsys.readouterr().out
    assert "FIX speech model" in out and "1. Start Echo." in out and "Permissions" not in out
    monkeypatch.setattr(echo_doctor, "check", lambda provider: lines[:1])
    assert cli.main(["doctor", "--echo"]) == 0
    assert "everything it needs" in capsys.readouterr().out
    monkeypatch.setattr(echo_doctor, "check", lambda provider: [])
    assert cli.main(["doctor", "--echo"]) == 2


def test_only_health_answers_are_read(monkeypatch):
    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return json.dumps(["not a dict"]).encode()

    class Opener:
        def open(self, url, timeout):
            return Reply()

    monkeypatch.setattr(echo_doctor.urllib.request, "build_opener", lambda *a: Opener())
    assert echo_doctor.get_json("http://127.0.0.1:1/health") is None
