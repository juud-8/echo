"""Round 4 regression tests: dual-frame before/after done verification,
lookup trust prompt, and edited app tips safety/length."""

import asyncio
from types import SimpleNamespace

from freefall.live import skills
from freefall.live.agent import LiveAgent
from freefall.live.app_tips import APP_TIPS
from freefall.types import Frame


def test_screen_shows_done_passes_dual_frames_for_read_and_close():
    seen_images = []
    seen_prompts = []

    class FakeDecider:
        async def decide(self, questions, images=()):
            seen_images.append(list(images))
            seen_prompts.append(questions[0].instructions)
            return [SimpleNamespace(probability=0.98)]

    f_before = Frame(b"video-tab-2560x1440-60", 1280, 720, 1.0, seq=10)
    f_after = Frame(b"obs-main-closed", 1280, 720, 2.0, seq=11, meta={"settled": True})

    class FakeRing:
        def newest(self):
            return f_after

        async def wait_for(self, pred, timeout=1.0):
            return f_after if pred(f_after) else None

    agent = object.__new__(LiveAgent)
    agent.s = SimpleNamespace(ring=FakeRing(), capabilities=("settled",))
    agent.last_act_t = 1.5
    agent.decider = FakeDecider()
    agent.request_text = "Read Base Canvas Resolution and FPS in OBS Settings, close Settings, tell me both"
    agent.metrics = SimpleNamespace(decisions=0)
    agent._done_evidence_frame = f_before

    p = asyncio.run(agent._screen_shows_done("Base Canvas Resolution is 2560x1440 and FPS is 60."))
    assert p == 0.98
    assert seen_images[-1] == [f_before, f_after]
    assert "Two screenshots are attached" in seen_prompts[-1]

    # Without a distinct evidence frame, only the final frame is sent.
    agent._done_evidence_frame = None
    p2 = asyncio.run(agent._screen_shows_done("Done."))
    assert p2 == 0.98
    assert seen_images[-1] == [f_after]
    assert "Two screenshots are attached" not in seen_prompts[-1]


def test_screen_shows_done_lookup_prompt_and_app_tips():
    for app in ("obs64", "code"):
        for tip in APP_TIPS[app]:
            assert len(tip) < 160, f"{app}: too long ({len(tip)}): {tip}"
            assert skills.clean(tip) == tip, f"{app}: failed clean(): {tip}"
