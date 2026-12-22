"""Echo: scripts for Blender and Photoshop: only the scene or document, never the PC."""

import pytest

from freefall.live import files, owl_plan, scripts


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_known_folder", lambda name: tmp_path / name.capitalize())
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Pictures").mkdir()
    return tmp_path


GOOD = """import bpy, math
from mathutils import Vector
m = bpy.data.materials.new('Red')
m.use_nodes = True
m.node_tree.nodes['Principled BSDF'].inputs['Base Color'].default_value = (1, 0, 0, 1)
ob = bpy.data.objects['Cube']
ob.data.materials.clear()
ob.data.materials.append(m)
for i in range(3):
    bpy.ops.mesh.primitive_uv_sphere_add(location=(i * 3, 0, math.sin(i)))
render('Pictures\\\\x.png')
"""


def test_a_normal_blender_script_passes():
    assert scripts.check_blender(GOOD) == {"render": ["Pictures\\x.png"]}


@pytest.mark.parametrize("bad", [
    "import os", "import bpy as b", "from bpy import ops", "import bpy.ops", "from random import _os",
    "open('x')\n__import__('os')", "().__class__", "bpy.ops.wm.quit_blender()", "o = bpy.ops\no.wm.x()",
    "bpy.app.handlers", "bpy.utils.execfile('x')", "bpy.data.texts.new('x').as_module()", "bpy.data.images.load('C:/x.png')",
    "bpy.context.scene.render.filepath = 'C:/x'", "ob.driver_add('location')", "'{0.x}'.format(1)", "bpy.ops.script.python_file_run()",
    "bpy.ops.object.bake(filepath='x')", "f(**{'filepath': 'x'})", "p = 'x'\nrender(p)", "r = render", "render = 1", "bpy = 1",
    "class A: pass", "bpy.ops.export_scene.gltf()", "bpy.context.preferences", "bmesh = bpy", "def f(bpy): pass", "bpy.data.libraries",
    "bpy.ops.anim.update_animated_transform_constraints()", "o = bpy.ops.object", "bpy.ops.node.add_node(type='x')",
    "match 1:\n case render:\n  pass", "(render := 1)", "bpy.ops.object.volume_import()",
    "def bmesh(): pass", "bpy.ops.image.save_as()", "bpy.data.images['a'].save()",
])
def test_blender_scripts_cannot_leave_the_scene(bad):
    with pytest.raises(files.FileToolError):
        scripts.check_blender(bad)


def test_a_normal_photoshop_script_passes(home):
    out = scripts.check_photoshop(
        "var d = app.documents.add(1000, 600, 72, 'Card'); // new\nfillAll(20, 30, 60); d.activeLayer.invert(); undo();"
        "\nvar w = d.width / 2; at(d.layers, 0).name = 'a/b'; d.layers[0].opacity = 50; savePng('Pictures\\\\card.png');")
    assert "// new" not in out and (home / "Pictures" / "card.png").as_posix() in out


@pytest.mark.parametrize("bad", [
    "new File('C:/x').remove()", "app.system('calc')", "eval('1')", "app['sys' + 'tem']('calc')", "var i = 'system'; app[i]('calc')",
    "$.evalFile('x')", "#include 'x'", "var a = /\"/; File('x'); /\"/", "return /\"/", "\\u0046ile('x')", "app.load('x')",
    "this.x", "savePng(p)", "savePng('Pictures\\\\' + x)", "function savePng(p) {}", "app.doAction('a', 'b')", "x = <a></a>",
    "savePng('Pictures\\\\CON.png')", "savePng('Pictures\\\\a.png:b.png')", "Object.defineProperty(app, 'x', {})",
    "savePng('C:\\\\Windows\\\\x.png')", "savePng('Pictures\\\\x.exe')", "app.preferences.x = 1", "var s = 'abc\nFile('x')'",
    "app.activeDocument.save()", "''.constructor", "app.activeDocument.close()", "(function(){}).call(app)",
])
def test_photoshop_scripts_cannot_leave_the_document(home, bad):
    with pytest.raises(files.FileToolError):
        scripts.check_photoshop(bad)


def test_a_users_file_is_never_overwritten(home):
    (home / "Pictures" / "mine.png").write_bytes(b"x")
    with pytest.raises(files.FileToolError, match="not overwritten"):
        scripts.check_photoshop("savePng('Pictures\\\\mine.png')")


def test_the_planner_can_write_a_script_line():
    line = r'''blender.run "new" "Documents\\a.blend" "import bpy\nx = {'a': 1}; y = 2 # c\nprint(\"hi\")"'''
    lines, end, _ = owl_plan.parse(line)
    assert lines == [line] and end is None
    assert "blender.run" in owl_plan.system_for("make a red cube in Blender")
    assert "blender.run" not in owl_plan.system_for("open Spotify")


def test_a_menu_line_is_its_clicks():
    lines, end, _ = owl_plan.parse('menu "File > Export > Export As..."\ntype "a > b"\ndone "Done."')
    assert lines == ['click @"File"', 'click @"Export"', 'click @"Export As..."', 'type "a > b"'] and end == "done"


def test_open_paths_keep_their_backslashes():
    from freefall.commands import parse_line
    for text in ('open "Documents\\poster\\neon.png"', 'open "Documents\\\\poster\\\\neon.png"'):
        lines, _, _ = owl_plan.parse(text)
        assert parse_line(lines[0]).args["text"] == "Documents\\poster\\neon.png"


@pytest.mark.parametrize("name,ok", [("Vuelta", 1), ("Departure date", 1), ("Replace", 1), ("¿A dónde quieres ir?", 0), ("Message", 0),
                                     ("To", 0), ("Reply to thread", 0), ("Find a friend and message", 0)])
def test_enter_in_a_date_or_find_field_does_not_ask(name, ok):
    from freefall.server.dispatch import HARMLESS_FIELD
    assert bool(HARMLESS_FIELD.fullmatch(f'the focused element is field "{name}", where Return may send')) == bool(ok)


def test_a_script_over_several_lines_is_one_line():
    text = 'file.mkdir "Documents\\\\a"\nblender.run "new" "Documents\\\\a\\\\b.blend" "import bpy\nfor i in range(2):\n    print(i)\n"\nopen "x"\n'
    lines, _, _ = owl_plan.parse(text)
    assert len(lines) == 3 and "\n" not in lines[1] and lines[2] == 'open "x"'
    code = scripts._unescape(scripts._ARG.findall(scripts.VERB.match(lines[1]).group(2))[-1])
    assert code == "import bpy\nfor i in range(2):\n    print(i)\n"
    # Streamed: nothing is handed over before the closing quote is there.
    start = 'blender.run "new" "a.blend" "import bpy\nx = 1\n'
    assert owl_plan.next_line(start) == (None, start)
    line, rest = owl_plan.next_line(start + 'y = 2"\ndone "Done."\n')
    assert line.endswith('x = 1\\ny = 2"') and rest == 'done "Done."\n'
    assert owl_plan.next_line('type "a\nb\n') == ('type "a', "b\n")
