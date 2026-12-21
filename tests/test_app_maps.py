"""Tests for BRIEF-20 #2 Portable & Private App Maps, Focus-Change UIA Prefetch, and UIA-Only Replay."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from freefall.capture.ring import FrameRing
from freefall.live.app_maps import AppMapStore
from freefall.live.resolve import Resolver
from freefall.types import Frame


def test_shipped_app_map_returns_portable_route_hints(tmp_path):
    store = AppMapStore(SimpleNamespace(data_dir=tmp_path), win_lang="en-US")
    hints = store.hints("OBS Studio", "open Settings and go to the Video tab")
    assert hints
    assert any("Video" in h and "Cancel" in h for h in hints)
    # Respects Windows language filter
    assert store.hints("OBS Studio", "Video", win_lang="de-DE") == []


def test_personal_app_map_scrubs_personal_and_non_structural_controls(tmp_path):
    store = AppMapStore(SimpleNamespace(data_dir=tmp_path), win_lang="en-US")
    cands = [
        {"role": "AXButton", "title": "Export PNG", "x": 100, "y": 200, "w": 80, "h": 30},
        {"role": "AXTab", "title": "Performance", "x": 10, "y": 10, "w": 60, "h": 24},
        # Non-structural / personal items MUST be dropped
        {"role": "AXListItem", "title": "TaxReturn2026.pdf", "x": 10, "y": 40, "w": 120, "h": 20},
        {"role": "AXButton", "title": "alice@example.com", "x": 10, "y": 70, "w": 120, "h": 20},
        {"role": "AXButton", "title": "Enter password", "x": 10, "y": 100, "w": 120, "h": 20},
        {"role": "AXButton", "title": r"C:\Users\Alice\secret.txt", "x": 10, "y": 130, "w": 120, "h": 20},
    ]
    added = store.observe_uia("MyApp.exe", cands, app_version="2.1", win_lang="en-US")
    assert added == 2
    saved = (tmp_path / "app_maps.json").read_text(encoding="utf-8")
    data = json.loads(saved)
    assert data["store"] == "personal"
    assert "TaxReturn2026" not in saved
    assert "alice@example.com" not in saved
    assert "password" not in saved
    assert "Alice" not in saved
    # Zero pixel coordinates stored
    assert '"x"' not in saved and '"y"' not in saved
    names = [c["name"] for c in data["apps"]["myapp"]["controls"]]
    assert names == ["Export PNG", "Performance"]


def test_focus_change_prefetch_and_uia_only_replay():
    async def run():
        ring = FrameRing()
        f = ring.push(Frame(b"jpg", 640, 360, 0.0))
        ax_calls = [0]
        ground_calls = [0]

        async def ax_query():
            ax_calls[0] += 1
            return [{"role": "AXButton", "title": "Save", "x": 100, "y": 200, "w": 60, "h": 24}]

        class FakeGrounder:
            name = "fake"

            async def locate(self, target, frame):
                ground_calls[0] += 1
                return (50, 50)

        r = Resolver(ax_query, FakeGrounder(), lambda: f, ring=ring)
        # Focus-change prefetch warms `prefetched` asynchronously (single-flight)
        assert r.schedule_focus_prefetch("notepad|Save As|1") is True
        await asyncio.sleep(0.02)
        assert ax_calls[0] == 1
        # Next UIA lookup hits prefetched table with ZERO extra ax_query calls!
        hit = await r.find("Save")
        assert hit is not None and hit.via == "ax"
        assert ax_calls[0] == 1

        # UIA-only replay mode skips grounder immediately on missing UIA target
        miss = await r.find("Nonexistent Button", wait_s=0.1, uia_only=True)
        assert miss is None
        assert ground_calls[0] == 0

    asyncio.run(asyncio.wait_for(run(), 3))
