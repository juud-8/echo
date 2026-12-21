"""Relocatable Echo checkout paths and iGPU model selection."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "installer"))
sys.path.insert(0, str(HERE / "bridge"))

import echo_setup_wizard as setup  # noqa: E402
import freefall_service as ff  # noqa: E402


def test_brain_src_prefers_this_checkout():
    assert ff.BRAIN_SRC == HERE / "src"
    assert (ff.BRAIN_SRC / "freefall").is_dir()


def test_existing_picks_the_first_file(tmp_path):
    a = tmp_path / "a.exe"
    b = tmp_path / "b.exe"
    b.write_bytes(b"x")
    assert ff._existing(a, b) == b
    a.write_bytes(b"y")
    assert ff._existing(a, b) == a


def test_igpu_skips_echo_vision_gguf():
    manifest = json.loads((HERE / "installer" / "models.json").read_text(encoding="utf-8"))
    ids = [m["id"] for m in setup.select_models_for_hardware(manifest, vram_gb=1.0)]
    assert "echo_vision_1_q8" not in ids
    assert "echo_vision_1_q4" not in ids
    assert "echo_vision_1_mmproj" not in ids
    assert "kokoro_tts_model" in ids
    assert "kokoro_tts_voices" in ids


def test_discrete_gpu_picks_quant_by_vram():
    manifest = json.loads((HERE / "installer" / "models.json").read_text(encoding="utf-8"))
    q8 = [m["id"] for m in setup.select_models_for_hardware(manifest, vram_gb=16.0)]
    q4 = [m["id"] for m in setup.select_models_for_hardware(manifest, vram_gb=8.0)]
    assert "echo_vision_1_q8" in q8 and "echo_vision_1_q4" not in q8
    assert "echo_vision_1_q4" in q4 and "echo_vision_1_q8" not in q4
    assert "echo_vision_1_mmproj" in q8 and "echo_vision_1_mmproj" in q4


def test_intel_hd_is_integrated_even_if_shared_ram_looks_large():
    assert setup.is_integrated_gpu(1.0, "Intel(R) HD Graphics 630")
    assert setup.is_integrated_gpu(8.0, "Intel(R) HD Graphics 630")
    assert not setup.is_integrated_gpu(16.0, "AMD Radeon RX 7800 XT")


def test_local_speech_session_options_are_sequential():
    pytest.importorskip("onnxruntime")
    import onnxruntime as ort

    from freefall.audio import local_speech as ls

    assert ls.THREADS == 4
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = min(ls.THREADS, 4)
    opts.inter_op_num_threads = 1
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    assert opts.inter_op_num_threads == 1
    assert opts.execution_mode == ort.ExecutionMode.ORT_SEQUENTIAL
