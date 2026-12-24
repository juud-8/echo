"""Tests for typing-in-a-box certainty, conversational voice self-commands, and Paint rocket ship drawing."""

from __future__ import annotations

from PIL import Image, ImageDraw

from freefall import commands, memory, modes, tidy, typing_intent
from freefall.live import agent, owl_plan, paint_canvas


# ---------------------------------------------------------------- conversational self-commands
def test_conversational_voice_mode_and_self_commands():
    # Exact spoken phrase from the user's real test log!
    assert modes.classify_mode_command("Can you switch into turbo mode, Echo?") == "turbo"
    assert modes.classify_mode_command("Hey Echo, could you please put yourself into hands-off mode for me?") == "handsoff"
    assert modes.classify_mode_command("Echo, set yourself to private mode please.") == "private"
    assert tidy.classify_tidy_command("Can you tidy up for me, Echo?")
    assert memory.classify_remember_command("Hey Echo, can you remember that I use Windows 11?") == "I use Windows 11"


# ---------------------------------------------------------------- typing certainty & box targeting
def test_parse_box_type_and_expand_plan_shorthand():
    hit = typing_intent.parse_box_type('Type "rocket ship" into the search box and press enter')
    assert hit is not None
    assert (hit.text, hit.box, hit.submit) == ("rocket ship", "search", True)

    hit2 = typing_intent.parse_box_type("Put 1920 into Horizontal")
    assert hit2 is not None and hit2.text == "1920" and hit2.box == "Horizontal" and not hit2.submit

    # Multi-step coding tasks are not single-box literals
    assert typing_intent.parse_box_type("write a python script in VS Code and run it") is None

    assert typing_intent.expand_type_at_line('type @"Search box" "hello world"') == [
        'click @"Search box"',
        'type "hello world"',
    ]


def test_check_type_allowed_blocks_false_positives_and_non_text_focus():
    # 1. Never type into Antigravity / Claude / Echo unless explicitly asked
    why = typing_intent.check_type_allowed(
        "hello",
        "type hello",
        box_targeted_in_task=True,
        ax_focus={"role": "field"},
        front_program="Antigravity.exe",
    )
    assert why is not None and "antigravity is in front" in why.lower()

    # 2. Never echo an Echo meta-command into a text box
    why2 = typing_intent.check_type_allowed(
        "switch to turbo mode",
        "Can you switch into turbo mode, Echo?",
        box_targeted_in_task=True,
        ax_focus={"role": "field"},
        front_program="notepad.exe",
    )
    assert why2 is not None and "instruction to echo" in why2.lower()

    # 3. Never blindly type into an un-clicked foreground window when user didn't ask to type
    why3 = typing_intent.check_type_allowed(
        "paint a rocket",
        "Open Paint and paint a rocket ship",
        box_targeted_in_task=False,
        ax_focus={"role": "field"},
        front_program="chrome.exe",
    )
    assert why3 is not None and "no input box was clicked" in why3.lower()

    # 4. Never type when focus is on a button / non-editable control
    why4 = typing_intent.check_type_allowed(
        "groceries.txt",
        "Save the file as groceries.txt",
        box_targeted_in_task=True,
        ax_focus={"role": "button", "title": "Save"},
        front_program="notepad.exe",
    )
    assert why4 is not None and "not an editable text box" in why4.lower()

    # 5. Allowed when user wants typing, box was clicked, and focus is editable
    ok = typing_intent.check_type_allowed(
        "hello world",
        'Type "hello world" into Notepad',
        box_targeted_in_task=True,
        ax_focus={"role": "document", "title": "Text editor"},
        front_program="notepad.exe",
    )
    assert ok is None


def test_typing_without_a_known_request_keeps_the_other_checks():
    # The rule about what the user asked for needs their words (undo and Live's own acts have none).
    assert typing_intent.check_type_allowed("bread", "", box_targeted_in_task=False, front_program="notepad.exe") is None
    assert "claude is in front" in typing_intent.check_type_allowed("bread", "", box_targeted_in_task=False, front_program="claude.exe")
    assert "instruction to Echo" in typing_intent.check_type_allowed("turbo mode", "", box_targeted_in_task=False, front_program="notepad.exe")
    assert "currently on a button" in typing_intent.check_type_allowed(
        "bread", "", box_targeted_in_task=False, ax_focus={"role": "button"}, front_program="notepad.exe")


# ---------------------------------------------------------------- Paint app alias & canvas rocket ship
def test_paint_app_alias_and_planner_prompt_inclusion():
    assert agent.repair_line('open "MS Paint"') == 'open "Paint"'
    assert agent.repair_line('open "Microsoft Paint"') == 'open "Paint"'
    assert agent.repair_line('open "mspaint.exe"') == 'open "Paint"'

    prompt = owl_plan.system_for("open a paint software thats free like ms paint and paint a rocket ship")
    assert "paint.draw" in prompt
    # Unrelated tasks don't get padded with paint.draw docs
    assert "paint.draw" not in owl_plan.system_for("open Calculator and compute 15 * 24")


def test_paint_canvas_detection_swatch_lookup_and_rocket_ship_compilation():
    # Simulate a 1280x800 Windows 11 Paint window: dark ribbon on top, gray workspace, centered white sheet
    screen = Image.new("RGB", (1280, 800), (42, 42, 46))
    d = ImageDraw.Draw(screen)
    # Draw swatch circles in top ribbon (x ~ 700..920, y ~ 70)
    swatches = [
        ("red", 720, 70, (237, 28, 36)),
        ("orange", 750, 70, (255, 127, 39)),
        ("yellow", 780, 70, (255, 242, 0)),
        ("turquoise", 810, 70, (0, 162, 232)),
        ("light_gray", 840, 100, (195, 195, 195)),
        ("dark_gray", 870, 70, (110, 110, 110)),
        ("black", 690, 70, (0, 0, 0)),
    ]
    for _, sx, sy, rgb in swatches:
        d.ellipse([sx - 8, sy - 8, sx + 8, sy + 8], fill=rgb)
    # White drawing sheet (220, 170) -> (1060, 730)
    d.rectangle([220, 170, 1060, 730], fill=(255, 255, 255))

    box = paint_canvas.find_canvas_box(screen)
    assert box is not None
    assert 220 <= box.left <= 270 and 170 <= box.top <= 220
    assert box.left + box.width <= 1060 and box.top + box.height <= 730

    # RGB fallback swatch finder hits every swatch cleanly even with zero UIA elements!
    for cname, sx, sy, _ in swatches:
        hit = paint_canvas.find_color_click(cname, screen, elements=())
        assert hit is not None, f"missed swatch {cname}"
        assert abs(hit[0] - sx) <= 10 and abs(hit[1] - sy) <= 10

    # Compile full rocket ship and verify every single wire command parses in commands.py
    # and respects MAX_STROKES_PER_TURN (6) and MAX_STROKE_POINTS (40)!
    ops = paint_canvas.parse_draw_line('paint.draw "rocket"')
    cmds, notes = paint_canvas.compile_ops(ops, box, frame=screen)
    assert notes == []
    batches = paint_canvas.chunk_batches(cmds)
    assert 5 <= len(batches) <= 20

    for batch in batches:
        strokes = 0
        move_pts = 0
        holding = False
        for raw in batch:
            parsed = commands.parse_line(raw, width=1280, height=800)
            assert isinstance(parsed, commands.Command), f"invalid wire cmd {raw!r}: {parsed}"
            if parsed.verb == "drag":
                strokes += 1
            elif parsed.verb == "hold":
                strokes += 1
                holding = True
                move_pts = 0
            elif parsed.verb == "move" and holding:
                move_pts += 1
            elif parsed.verb == "release":
                holding = False
                assert move_pts <= commands.MAX_STROKE_POINTS
        assert not holding, "batch left mouse button held!"
        assert strokes <= commands.MAX_STROKES_PER_TURN

    # Verify visual render actually contains red (nose/fins/flame), orange, yellow, blue porthole, gray nozzle, and black outlines!
    rendered = paint_canvas.render_preview(ops, size=400, brush_px=4)
    colors_seen = set(rendered.getdata())
    assert (237, 28, 36) in colors_seen  # Red nose cone / fins / outer flame
    assert (255, 127, 39) in colors_seen  # Orange flame
    assert (255, 242, 0) in colors_seen  # Yellow flame core & stars
    assert (0, 162, 232) in colors_seen  # Turquoise porthole window
    assert (0, 0, 0) in colors_seen  # Black structural outlines
