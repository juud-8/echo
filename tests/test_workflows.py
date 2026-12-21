"""Tests for portable, privacy-preserving Experience Replay workflows (BRIEF-20 #1)."""
from __future__ import annotations

import json
from types import SimpleNamespace

from freefall.live import owl_plan
from freefall.live.skills import Recipe
from freefall.live.workflows import WorkflowStore, contains_sensitive, parameterize_trace


def test_shipped_library_matches_parameterized_folder_and_file(tmp_path):
    store = WorkflowStore(SimpleNamespace(data_dir=tmp_path), win_lang="en-US")
    hit = store.match(
        "In my Documents folder, make a folder called Project Alpha with a text file inside named notes.txt and leave it empty"
    )
    assert hit is not None
    assert hit.store == "shipped"
    assert hit.workflow_id == "explorer.folder_and_text_file"
    assert hit.lines[0] == 'open "Documents"'
    assert 'type "Project Alpha"' in hit.lines
    assert 'type "%USERPROFILE%\\Documents\\Project Alpha\\notes.txt"' in hit.lines
    assert hit.lines[-1] == 'click @"Save"'


def test_shipped_library_matches_zip_and_github_releases(tmp_path):
    store = WorkflowStore(SimpleNamespace(data_dir=tmp_path), win_lang="en-US")

    z = store.match("Make a zip file of the Client Reports folder in my Desktop")
    assert z is not None
    assert z.workflow_id == "explorer.zip_folder_7zip"
    assert z.lines == [
        'open "Desktop"',
        'click @"Client Reports" right',
        'click @"7-Zip"',
        'click @"Add to Client Reports.zip"',
    ]

    gh = store.match("Open the ggml-org/llama.cpp GitHub page and go to its releases")
    assert gh is not None
    assert gh.lines == ['open "https://github.com/ggml-org/llama.cpp/releases"']


def test_read_questions_and_secrets_never_replay(tmp_path):
    store = WorkflowStore(SimpleNamespace(data_dir=tmp_path), win_lang="en-US")
    assert store.match("What is the population of Madrid?") is None
    assert store.match("Make a zip file of my password folder in Documents") is None
    assert store.match("In Documents make a folder called alice@example.com with a text file named a.txt") is None
    assert contains_sensitive("Bearer eyJhbGciOiJIUzI1NiJ9") is True
    assert contains_sensitive("alice@example.com") is True


def test_parameterize_trace_is_portable_private_and_no_coordinates():
    wf = parameterize_trace(
        "In Documents make a folder called Budget2026 with a file called plan.txt",
        "explorer",
        [
            'open "Documents"',
            "press ctrl+shift+n",
            'type "Budget2026"',
            "press enter",
            'open "Notepad"',
            "press ctrl+n",
            "press ctrl+s",
            "press alt+n",
            r'type "C:\Users\Alice\Documents\Budget2026\plan.txt"',
            'click @"Save"',
        ],
        app_version="10.0.26100",
        win_lang="en-US",
    )
    assert wf is not None
    assert wf["app"] == "explorer"
    assert wf["app_version"] == "10.0.26100"
    assert wf["win_lang"] == "en-US"
    blob = json.dumps(wf)
    # Zero personal names, paths, or coordinates survive into stored JSON
    assert "Budget2026" not in blob
    assert "plan.txt" not in blob
    assert "Alice" not in blob
    assert "%USERPROFILE%" in blob
    assert "{p1}" in blob and "{p2}" in blob

    # Rejects numeric coordinates
    assert parameterize_trace("click it", "explorer", ["click 400 200"]) is None
    # Rejects private recipes and unparameterized personal literals
    assert parameterize_trace("do thing", "notepad", ['type "my secret diary"']) is None
    assert parameterize_trace("do thing", "notepad", ['open "Notepad"'], private=True) is None


def test_personal_store_saves_locally_and_replays_new_parameters(tmp_path):
    store = WorkflowStore(SimpleNamespace(data_dir=tmp_path), win_lang="en-US")
    recipe = Recipe(denials=0)
    recipe.record("explorer", 'open "Documents"')
    recipe.record("explorer", 'click @"Alpha" right')
    recipe.record("explorer", 'click @"7-Zip"')
    recipe.record("explorer", 'click @"Add to Alpha.zip"')

    # Unverified, denied, confirmed, or errored runs MUST NEVER be stored as workflows!
    assert store.save_trace(
        "Archive the Alpha directory inside Documents",
        recipe,
        verified=False,
        app="explorer",
        app_version="11.0",
        win_lang="en-US",
    ) is False
    assert not (tmp_path / "workflows.json").exists()

    denied_recipe = Recipe(denials=1)
    denied_recipe.record("explorer", 'open "Documents"')
    assert store.save_trace("Archive the Alpha directory inside Documents", denied_recipe, verified=True) is False

    confirmed_recipe = Recipe(denials=0)
    confirmed_recipe.confirmations = 1
    confirmed_recipe.record("explorer", 'open "Documents"')
    assert store.save_trace("Archive the Alpha directory inside Documents", confirmed_recipe, verified=True) is False

    errored_recipe = Recipe(denials=0)
    errored_recipe.errors = 1
    errored_recipe.record("explorer", 'open "Documents"')
    assert store.save_trace("Archive the Alpha directory inside Documents", errored_recipe, verified=True) is False

    saved = store.save_trace(
        "Archive the Alpha directory inside Documents",
        recipe,
        verified=True,
        app="explorer",
        app_version="11.0",
        win_lang="en-US",
    )
    assert saved is True
    assert (tmp_path / "workflows.json").exists()
    raw_file = (tmp_path / "workflows.json").read_text(encoding="utf-8")
    assert "Alpha" not in raw_file  # parameterized, zero personal literals on disk!

    # Replays on a brand-new folder name with 0 planner calls
    hit = store.match("Archive the Beta directory inside Documents", app="explorer", win_lang="en-US")
    assert hit is not None
    assert hit.store == "personal"
    assert hit.lines == [
        'open "Documents"',
        'click @"Beta" right',
        'click @"7-Zip"',
        'click @"Add to Beta.zip"',
    ]

    # Respects Windows language tag
    assert store.match("Archive the Beta directory inside Documents", app="explorer", win_lang="de-DE") is None


def test_owl_plan_parse_accepts_done_with_parentheses():
    lines, end, said = owl_plan.parse('done("100 US dollars is about 93.69 euros.")')
    assert lines == []
    assert end == "done"
    assert said == "100 US dollars is about 93.69 euros."


def test_open_chunk_barrier_waits_for_window_change_not_stale_settled():
    import asyncio
    from freefall.capture.ring import FrameRing
    from freefall.live.agent import LiveAgent
    from freefall.types import Frame

    async def _run():
        ring = FrameRing()
        ring.push(Frame(b"f0", 1280, 720, 0.0, changed=False, meta={"window": "OLD_HWND", "settled": True}))
        seq_before = ring.seq

        agent = object.__new__(LiveAgent)
        agent.s = SimpleNamespace(ring=ring, capabilities=("settled",), state={"front_program": "msedge.exe", "front_title": "Edge"})
        agent.resolver = None

        async def _feed():
            await asyncio.sleep(0.03)
            # Premature unchanged settled heartbeat from OLD_HWND must be ignored.
            ring.push(Frame(b"f1", 1280, 720, 0.03, changed=False, meta={"window": "OLD_HWND", "settled": True}))
            await asyncio.sleep(0.05)
            # Explorer opens with a new HWND and settles.
            ring.push(Frame(b"f2", 1280, 720, 0.08, changed=True, meta={"window": "EXPLORER_HWND", "settled": False}))
            await asyncio.sleep(0.04)
            ring.push(Frame(b"f3", 1280, 720, 0.12, changed=False, meta={"window": "EXPLORER_HWND", "settled": True}))

        feeder = asyncio.create_task(_feed())
        await agent._settle_between_chunks('open "Documents"', ['click @"Echo Zip Test" right'], seq_before)
        await feeder
        newest = ring.newest()
        assert newest is not None
        assert newest.meta.get("window") == "EXPLORER_HWND"
        assert newest.meta.get("settled") is True

    asyncio.run(_run())
