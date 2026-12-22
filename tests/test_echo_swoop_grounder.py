"""Echo: our trained click models (Swooplet, MiniCPM + click LoRA) as Live grounders."""
import asyncio
import json
import io

import httpx
from PIL import Image

from freefall.live.resolve import SwoopGrounder
from freefall.types import Frame


def frame():
    buf = io.BytesIO()
    Image.new("RGB", (1920, 1080), "white").save(buf, "JPEG")
    return Frame(jpeg=buf.getvalue(), width=1920, height=1080, t=0.0)


def transport(seen):
    def handle(req):
        seen.append(req)
        if req.url.path.endswith("/lora-adapters"):
            return httpx.Response(200, json=[{"id": 0, "scale": 0.0}])
        if req.url.path.endswith("/props"):
            return httpx.Response(200, json={"media_marker": "<m>"})
        if req.url.path.endswith("/completion"):
            return httpx.Response(200, json={"content": "click 500 250"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "500 250"}}]})
    return httpx.MockTransport(handle)


def test_swooplet_answer_and_close_up_map_to_screen_pixels():
    seen = []
    p = asyncio.run(SwoopGrounder("swoop:http://x:1", transport=transport(seen)).locate("Save button", frame()))
    assert p == (960, 189)  # the close-up around the first answer refines it
    assert [r.url.path for r in seen] == ["/props", "/completion", "/completion"]
    assert b"click the Save button" in seen[1].content


def test_minicpm_turns_its_click_lora_on_for_this_request_only():
    seen = []
    answer = transport(seen).handler
    adapters = [[], [{"id": 0, "scale": 0.0}]]  # first a merged model, then the server with the LoRA

    def handle(req):
        return httpx.Response(200, json=adapters[0]) if req.url.path.endswith("/lora-adapters") else answer(req)

    g = SwoopGrounder("minicpm:http://x:1/v1", transport=httpx.MockTransport(handle), zoom=False)
    asyncio.run(g.locate("Save button", frame()))
    assert "lora" not in json.loads(seen[-1].content)
    seen.clear()
    adapters.pop(0)
    p = asyncio.run(g.locate("Save button", frame()))
    assert p is not None and abs(p[0] - 961) <= 1 and abs(p[1] - 271) <= 1
    asked = [r for r in seen if r.url.path.endswith("/chat/completions")]  # the first request may list the adapters
    assert asked and all(json.loads(r.content)["lora"] == [{"id": 0, "scale": 1.0}] for r in asked)


def test_no_answer_is_none():
    def handle(req):
        return httpx.Response(200, json={"content": "I cannot see it", "media_marker": "<m>"})
    g = SwoopGrounder("swoop:http://x:1", transport=httpx.MockTransport(handle))
    assert asyncio.run(g.locate("Save", frame())) is None


def test_minicpm_zoom_gate_and_native_projection():
    import json
    from freefall.live.crop import Crop
    from freefall.live.swoop import encode_bin

    assert [encode_bin(v) for v in (0, 0.0019, 0.9999, 1)] == ["000", "001", "999", "999"]
    seen = []
    rects = []

    async def capture(f, rect):
        rects.append(rect)
        native = tuple(v * 2 for v in rect)
        return Crop(Image.new("RGB", native[2:], "red"), native, (f.width * 2, f.height * 2))

    def handle(req):
        body = json.loads(req.content)
        from freefall.live.grammars import GROUND
        assert body["grammar"] == GROUND
        seen.append(body)
        ans = "500 500" if len(seen) == 1 else "000 999"
        lp = [{"token": t, "logprob": -5 if t == " " else score} for t in ans]
        return httpx.Response(200, json={"choices": [{"message": {"content": ans}, "logprobs": {"content": lp}}]})

    g = SwoopGrounder("minicpm:http://x/v1", transport=httpx.MockTransport(handle))
    g.capture_crop = capture
    for target, score, zoom in (("document", -0.01, False), ("document", -2, True), ("tiny icon", -0.01, True)):
        seen.clear()
        rects.clear()
        point = asyncio.run(g.locate(target, frame()))
        assert len(seen) == 1 + zoom and seen[0]["logprobs"]
        assert len(rects) == int(zoom)
        if zoom:
            x, y, w, h = rects[0]
            assert point == (round(x + 0.0005 * w), round(y + 0.9995 * h))
            assert seen[1]["lora"] == seen[0]["lora"]
            # the close-up asks exactly what training asks (REPORT-14): no "zoomed view" wording
            assert seen[1]["messages"][0]["content"][1]["text"] == seen[0]["messages"][0]["content"][1]["text"]
