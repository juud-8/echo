

def test_echo_windows_role_names_match_like_mac_ones():
    from freefall.live.resolve import mac_roles, match_ax

    cands = mac_roles(
        [
            {"role": "text", "title": "Search", "x": 10, "y": 10, "w": 40, "h": 10},
            {"role": "field", "title": "Search", "x": 10, "y": 30, "w": 200, "h": 24},
            {"role": "button", "title": "Search", "x": 220, "y": 30, "w": 40, "h": 24},
        ]
    )
    assert match_ax("search field", cands)[0]["role"] == "AXTextField"
    assert match_ax("Search button", cands)[0]["role"] == "AXButton"


def test_windows_web_page_button_beats_browser_chrome_after_role_mapping():
    # BRIEF-13: "document" was renamed to AXTextArea before the in-page check,
    # so Edge's own toolbar "Sign in" could win over the page's Sign in.
    from freefall.live.resolve import mac_roles, match_ax

    cands = mac_roles([
        {"role": "button", "title": "Sign in", "x": 900, "y": 10, "w": 60, "h": 30},
        {"role": "document", "title": "Page", "x": 0, "y": 80, "w": 1280, "h": 900},
        {"role": "button", "title": "Sign in", "x": 600, "y": 400, "w": 80, "h": 30},
    ])
    found = match_ax("click Sign in", cands)
    assert found and found[0]["y"] == 400


def test_plan_prefetch_reused_only_while_the_screen_is_unchanged():
    # BRIEF-13: the plan step's AX table saves the first lookup a second query.
    import asyncio

    from freefall.capture.ring import FrameRing
    from freefall.live.resolve import Resolver

    calls = []

    async def ax():
        calls.append(1)
        return [{"role": "button", "title": "Save", "x": 10, "y": 10, "w": 40, "h": 20}]

    ring = FrameRing()
    r = Resolver(ax, None, lambda: None, ring=ring)
    table = [{"role": "button", "title": "Save", "x": 500, "y": 300, "w": 40, "h": 20}]
    r.prefetch(table)
    found = asyncio.run(r.find("Save"))
    assert calls == [] and found.x == 520
    r.prefetch(table)
    ring.changes += 1  # a changed frame arrived: the table may be stale
    found = asyncio.run(r.find("Save"))
    assert calls == [1] and found.x == 30


def test_prefetched_hit_keeps_the_original_window_even_across_an_identical_heartbeat():
    import asyncio

    from freefall.capture.ring import FrameRing
    from freefall.live.resolve import Resolver
    from freefall.types import Frame

    ring = FrameRing()
    first = ring.push(Frame(b"x", 80, 60, 0, meta={"window": "original"}))
    resolver = Resolver(lambda: None, None, ring.newest, ring=ring)
    resolver.prefetch([{"role": "button", "title": "Save", "x": 10, "y": 10, "w": 40, "h": 20}])
    ring.push(Frame(b"x", 80, 60, 1, changed=False, meta={"window": "replacement"}))
    hit = asyncio.run(resolver.find("Save"))
    assert hit.frame_seq == first.seq and hit.window == "original"


def test_windows_duplicate_label_needs_more_evidence():
    from freefall.live.resolve import mac_roles, match_ax

    cands = mac_roles([
        {"role": "button", "title": "Save", "x": 20, "y": y, "w": 80, "h": 30}
        for y in (10, 100)
    ])
    assert match_ax("Save button", cands) is None
    assert match_ax("second Save button", cands)[0]["y"] == 100
    cands[1]["layer"] = "dialog"
    assert match_ax("Save button", cands)[0]["y"] == 100


def test_uia_never_matches_on_shared_generic_word_spanish_and_english():
    from freefall.live.resolve import mac_roles, match_ax

    # Spanish Gmail regression: "Opciones de formato" MUST NOT match "Más opciones de envío"
    only_send_opts = mac_roles([
        {"role": "button", "title": "Enviar", "x": 820, "y": 590, "w": 60, "h": 30},
        {"role": "button", "title": "Más opciones de envío", "x": 880, "y": 590, "w": 24, "h": 30},
    ])
    assert match_ax("Opciones de formato", only_send_opts) is None
    assert match_ax("Formatting options", only_send_opts) is None

    # English equivalent: "Formatting options" MUST NOT match "More send options"
    en_only_send = mac_roles([
        {"role": "button", "title": "Send", "x": 820, "y": 590, "w": 60, "h": 30},
        {"role": "button", "title": "More send options", "x": 880, "y": 590, "w": 24, "h": 30},
    ])
    assert match_ax("Formatting options", en_only_send) is None
    assert match_ax("More tools", en_only_send) is None

    # 7-Zip regression: "7-Zip" MUST NOT match "Echo Zip Test" on "zip" alone
    explorer_items = mac_roles([
        {"role": "row", "title": "Echo Zip Test", "x": 650, "y": 370, "w": 120, "h": 24},
    ])
    assert match_ax("7-Zip", explorer_items) is None


def test_uia_spanish_gmail_controls_and_exact_priority():
    from freefall.live.resolve import mac_roles, match_ax

    gmail_es = mac_roles([
        {"role": "button", "title": "Redactar", "x": 40, "y": 140, "w": 110, "h": 44},
        {"role": "field", "title": "Para", "x": 700, "y": 240, "w": 300, "h": 28},
        {"role": "field", "title": "Asunto", "x": 700, "y": 280, "w": 300, "h": 28},
        {"role": "button", "title": "Enviar", "x": 710, "y": 590, "w": 70, "h": 32},
        {"role": "button", "title": "Más opciones de envío", "x": 782, "y": 590, "w": 24, "h": 32},
        {"role": "button", "title": "Opciones de formato", "x": 820, "y": 590, "w": 28, "h": 32},
        {"role": "button", "title": "Mostrar opciones de formato", "x": 850, "y": 590, "w": 28, "h": 32},
        {"role": "button", "title": "Fuente", "x": 890, "y": 550, "w": 80, "h": 28},
    ])
    assert match_ax("Redactar", gmail_es)[0]["title"] == "Redactar"
    assert match_ax("campo Para", gmail_es)[0]["title"] == "Para"
    assert match_ax("Asunto", gmail_es)[0]["title"] == "Asunto"
    assert match_ax("Enviar", gmail_es)[0]["title"] == "Enviar"
    assert match_ax("Opciones de formato", gmail_es)[0]["title"] == "Opciones de formato"
    assert match_ax("botón Fuente", gmail_es)[0]["title"] == "Fuente"
    # Accent-folded exact match on "Mas opciones de envio" still works when actually requested
    assert match_ax("Mas opciones de envio", gmail_es)[0]["title"] == "Más opciones de envío"


def test_owl_grounder_falls_back_to_cloud_when_local_server_is_down():
    import asyncio

    import httpx

    from freefall.live.resolve import OwlGrounder
    from freefall.types import Frame

    class Cloud:
        name = "cloud"

        async def locate(self, target, frame):
            assert target == "Save"
            return (11, 22)

    class Down(httpx.BaseTransport):
        def handle_request(self, request):
            raise httpx.ConnectError("llama-server is not running")

    g = OwlGrounder("owl:http://127.0.0.1:8081/v1", transport=Down(), zoom=False, fallback=Cloud())
    assert asyncio.run(g.locate("Save", Frame(b"x", 80, 60, 0))) == (11, 22)
    assert g._down
    assert asyncio.run(g.locate("Save", Frame(b"x", 80, 60, 0))) == (11, 22)


def test_a_failed_local_grounder_is_retried_after_the_cooldown(monkeypatch):
    # llama-server starts on demand: a refusal while it loads must not turn local clicks off for the session.
    import asyncio

    import httpx

    from freefall.live import resolve
    from freefall.types import Frame

    class Cloud:
        name = "cloud"

        async def locate(self, target, frame):
            return (1, 2)

    class Down(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise httpx.ConnectError("still loading")

    now = [1000.0]
    monkeypatch.setattr(resolve.time, "monotonic", lambda: now[0])
    g = resolve.OwlGrounder("owl:http://127.0.0.1:8081/v1", transport=Down(), zoom=False, fallback=Cloud())
    frame = Frame(b"x", 80, 60, 0)
    assert asyncio.run(g.locate("Save", frame)) == (1, 2) and g.calls == 1 and g._down
    assert asyncio.run(g.locate("Save", frame)) == (1, 2) and g.calls == 1  # skipped while cooling down
    now[0] += resolve.LOCAL_RETRY_S + 1
    assert not g._down
    assert asyncio.run(g.locate("Save", frame)) == (1, 2) and g.calls == 2  # tried the local server again


def test_a_name_made_only_of_small_words_is_found_when_it_is_the_whole_name():
    """2026-12-22: Calculator's "One" was never found, nor a button "Open" or "Last"."""
    from freefall.live.resolve import mac_roles, match_ax

    names = ["Zero", "One", "Two", "OneDrive", "Open", "Open navigation", "Last", "Last week", "Page setup", "×"]
    cands = mac_roles([{"role": "button", "title": n, "x": 10, "y": 40 * i, "w": 30, "h": 30} for i, n in enumerate(names)])
    for name in ("One", "Open", "Last", "open"):
        found = match_ax(name, cands)
        assert found and found[0]["title"].lower() == name.lower(), name
    # Such a word alone never stands for a longer name, and nothing never stands for something.
    for name in ("Page", "the screen", "list", "First", "", "÷"):
        assert match_ax(name, cands) is None, name
