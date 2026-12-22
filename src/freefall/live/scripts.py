"""Echo: work inside Blender, Photoshop and After Effects by script instead of hunting for small buttons.

The planner writes one line:

    blender.run "new" "Documents\\Art\\cube.blend" "import bpy\\nbpy.data.objects['Cube'].scale = (2, 2, 2)"
    photoshop.run "var d = app.documents.add(1000, 600); fill(255, 0, 0); savePng('Pictures\\\\red.png');"
    aftereffects.run "new" "Documents\\\\Art\\\\title.aep" "newComp('Title', 1920, 1080, 5, 30); addText('HELLO');"

The code comes from a model that also reads web pages, so it is never trusted. It may
only touch the scene, document or project: the checks below refuse files, other programs, the
network, add-ons and anything that turns text into code. Opening and saving go through
helpers whose paths are plain text, checked by the file tool (the user's own folders
only), and nothing of the user's is ever overwritten.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .files import _ARG, FileToolError, _short, _unescape, resolve

VERB = re.compile(r"^\s*(blender|photoshop|aftereffects)\.run\b\s*(.*)$", re.I | re.S)
# A path in the code: 'Pictures\new.png' with one backslash is not a new line and "ew.png".
_PATHS = re.compile(r"'(?:Desktop|Documents|Downloads|Pictures|Music|Videos)\\[^'\"\r\n]*\.\w{2,5}'", re.I)
MAX_CODE = 12_000
BLENDER_S = 150
PHOTOSHOP_S = 120
AFTEREFFECTS_S = 150
_NO_WINDOW = 0x08000000

_ours: set[str] = set()  # files these scripts made since Echo started: a second try may replace them
_lock = threading.Lock()  # one script at a time


def run(line: str) -> str:
    """Do one *.run line. Returns what the app says now; raises FileToolError."""
    m = VERB.match(line)
    if not m:
        raise FileToolError("not a script line")
    app, args = m.group(1).lower(), _ARG.findall(m.group(2))
    need = 1 if app == "photoshop" else 3
    if len(args) != need or _ARG.sub("", m.group(2)).strip():
        raise FileToolError(f'{app}.run needs {need} quoted part(s) on ONE line, with \\n for new lines and single quotes '
                            "inside the code (or the code was cut off: write a shorter script, in two runs)")
    code = _unescape(_PATHS.sub(lambda m: re.sub(r"\\+", "/", m[0]), args[-1]))
    if len(code) > MAX_CODE:
        raise FileToolError("the script is too long: split it in two runs")
    with _lock:
        if app == "photoshop":
            return _photoshop(code)
        return (_blender if app == "blender" else _aftereffects)(args[0], args[1], code)


def _path(raw: str) -> Path:
    p = resolve(raw)
    if re.search(r"[\x00-\x1f:*?\"<>|]", str(p)[2:]) or re.match(r"(?i)(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$)", p.name):
        raise FileToolError(f"not a file name: {raw!r}")
    return p


def _new_file(raw: str, *kinds: str) -> Path:
    p = _path(raw)
    if p.suffix.lower() not in kinds:
        raise FileToolError(f"{raw}: the file name must end in {' or '.join(kinds)}")
    if p.exists() and str(p).lower() not in _ours:
        raise FileToolError(f"already exists, not overwritten: {_short(p)} (pick another name)")
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _old_file(raw: str, *kinds: str) -> Path:
    p = _path(raw)
    if not p.is_file():
        raise FileToolError(f"not found: {_short(p)}")
    if p.suffix.lower() not in kinds:
        raise FileToolError(f"{raw}: must be a {', '.join(kinds)} file")
    return p


# ---------------------------------------------------------------- Blender

PICTURES = (".png", ".jpg", ".jpeg")
MODELS = (".glb", ".fbx", ".obj", ".stl")
_IMPORTS = {"bpy", "bmesh", "math", "mathutils", "random"}
# Operators one by one, never a whole module: some old ones turn text into code
# (anim.update_animated_transform_constraints evals an F-curve's path; found in review 2026-12-22).
_OPS = {
    "object": """add armature_add camera_add collection_instance_add constraint_add constraints_clear convert delete randomize_transform duplicate
 duplicate_move effector_add empty_add join light_add lightprobe_add location_clear make_links_data make_local make_single_user
 material_slot_add material_slot_assign material_slot_remove metaball_add mode_set modifier_add modifier_apply modifier_move_to_index
 modifier_remove move_to_collection origin_clear origin_set parent_clear parent_no_inverse_set parent_set particle_system_add
 quick_explode quick_fur quick_smoke rotation_clear scale_clear select_all select_by_type select_pattern shade_auto_smooth shade_flat
 shade_smooth shade_smooth_by_angle shape_key_add subdivision_set text_add transform_apply visual_transform_apply voxel_remesh""",
    "mesh": """bevel bisect bridge_edge_loops delete dissolve_faces dissolve_limited duplicate edge_face_add extrude_context_move
 extrude_faces_move extrude_region_move fill fill_grid flip_normals inset knife_project loopcut_slide mark_seam mark_sharp merge
 normals_make_consistent primitive_circle_add primitive_cone_add primitive_cube_add primitive_cylinder_add primitive_grid_add
 primitive_ico_sphere_add primitive_monkey_add primitive_plane_add primitive_torus_add primitive_uv_sphere_add quads_convert_to_tris
 remove_doubles screw select_all select_mode select_more select_less select_random separate solidify spin subdivide
 tris_convert_to_quads vertices_smooth wireframe""",
    "curve": """primitive_bezier_circle_add primitive_bezier_curve_add primitive_nurbs_circle_add primitive_nurbs_curve_add
 primitive_nurbs_path_add handle_type_set select_all subdivide cyclic_toggle""",
    "surface": """primitive_nurbs_surface_sphere_add primitive_nurbs_surface_cylinder_add primitive_nurbs_surface_torus_add""",
    "transform": "translate rotate resize shrink_fatten mirror",
    "material": "new", "world": "new", "collection": "create", "rigidbody": "object_add world_add constraint_add",
    "armature": "bone_primitive_add extrude_move select_all", "pose": "select_all armature_apply",
    **dict(uv="smart_project unwrap cube_project cylinder_project sphere_project"),
}
_OPS = {k: frozenset(v.split()) for k, v in _OPS.items()}
_BUILTINS = ("abs all any bool dict divmod enumerate filter float frozenset int isinstance len list map max min next pow print "
             "range reversed round set slice sorted str sum tuple zip iter hasattr Exception ValueError TypeError KeyError "
             "IndexError RuntimeError StopIteration AttributeError").split()
_HELPERS = {"render": PICTURES, "export": MODELS, "image": PICTURES}
# Attributes that reach files, other code, or settings.
_NO_ATTR = {"app", "utils", "types", "props", "msgbus", "path", "texts", "text_editor", "libraries", "preferences", "extensions",
            "handlers", "timers", "driver_add", "driver_remove", "drivers", "expression", "script", "as_module", "as_pointer",
            "as_string", "wm", "load", "save", "save_as", "save_render", "write", "pack", "unpack", "unpack_all", "pack_all",
            "filepath", "filepath_raw", "filepath_from_user", "directory", "base_path", "file_slots", "file_output_items",
            "sequence_editor", "cache_directory", "format", "format_map", "sys", "os", "bl_rna", "rna_type", "register_class",
            "path_resolve", "gi_frame", "cr_frame", "f_globals", "tb_frame", "with_traceback"}
_NODES_OFF = (ast.ClassDef, ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith, ast.Global, ast.Nonlocal, ast.Yield,
              ast.YieldFrom)


def check_blender(code: str) -> dict[str, list[str]]:
    """The paths each helper is given, or FileToolError saying what is not allowed."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError) as e:
        raise FileToolError(f"the script has a mistake: {getattr(e, 'msg', e)} (line {getattr(e, 'lineno', '?')})") from None
    parent = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    paths: dict[str, list[str]] = {}

    def no(what: str):
        raise FileToolError(f"not allowed in a script: {what}. Change only the scene; use render('...png'), export('...glb') "
                            "and image('...png') for files, the .blend itself is saved for you")

    for n in ast.walk(tree):
        if isinstance(n, _NODES_OFF):
            no(type(n).__name__)
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name not in _IMPORTS or a.asname:
                    no(f"import {a.name}" + (" as ..." if a.asname else ""))
        elif isinstance(n, ast.ImportFrom):
            if n.level or n.module not in {"math", "mathutils", "random"} or any(a.asname or a.name.startswith("_") for a in n.names):
                no(f"from {n.module} import")
        elif isinstance(n, ast.Attribute):
            if n.attr.startswith("_") or n.attr in _NO_ATTR:
                no(f".{n.attr}")
            if n.attr == "ops" and not (isinstance(n.value, ast.Name) and n.value.id == "bmesh"):
                p, q = parent.get(n), parent.get(parent.get(n))
                if not (isinstance(p, ast.Attribute) and isinstance(q, ast.Attribute) and q.attr in _OPS.get(p.attr, ())):
                    names = [x.attr for x in (p, q) if isinstance(x, ast.Attribute)]
                    no(".".join(["bpy.ops", *names]) + (" (use bpy.data or bmesh for it)" if len(names) == 2 else " on its own"))
        elif isinstance(n, ast.Name):
            if n.id.startswith("_"):
                no(n.id)
            if not isinstance(n.ctx, ast.Load) and (n.id in _IMPORTS or n.id in _HELPERS):
                no(f"a new meaning for {n.id}")
            if n.id in _HELPERS and not (isinstance(parent.get(n), ast.Call) and parent[n].func is n):
                no(f"{n.id} without calling it")
        elif isinstance(n, (ast.FunctionDef, ast.arg)):
            name = n.name if isinstance(n, ast.FunctionDef) else n.arg
            if name.startswith("_") or name in _IMPORTS or name in _HELPERS:
                no(f"the name {name}")
        elif isinstance(n, (ast.Match, ast.NamedExpr)):
            no(type(n).__name__)
        elif isinstance(n, ast.ExceptHandler) and n.name and (n.name in _IMPORTS or n.name in _HELPERS):
            no(f"the name {n.name}")
        elif isinstance(n, ast.keyword) and (n.arg is None or n.arg.startswith("_") or n.arg in _NO_ATTR):
            no(f"{n.arg or '**'}= in a call")
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _HELPERS:
            if len(n.args) != 1 or n.keywords or not (isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
                no(f"{n.func.id}() with anything but one path written out in quotes")
            paths.setdefault(n.func.id, []).append(n.args[0].value)
    return paths


# Runs inside Blender. JOB is a JSON file: code, paths {helper: {as written: full path}}, out.
_BLENDER_RUNNER = r'''
import bpy, builtins, json, sys, traceback
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector
job = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
said, made, cut = [], [], []
def corners(o):
    return [o.matrix_world @ Vector(c) for c in o.bound_box]
def things():
    """What the picture is of: every solid object but a ground or water plane much wider than the rest."""
    all_ = [o for o in bpy.context.scene.objects if o.type in ("MESH", "CURVE", "SURFACE", "FONT", "META") and not o.hide_render]
    wide = lambda o: max(o.dimensions.x, o.dimensions.y)
    solid = [o for o in all_ if o.dimensions.z > 0.03 * wide(o)]
    ref = max([wide(o) for o in solid] or [0])
    return [o for o in all_ if o in solid or wide(o) <= 1.3 * ref] or all_
def stage():
    """A camera that shows everything, a sun and a sky, where the script made none of its own."""
    s = bpy.context.scene
    bpy.context.view_layer.update()
    objs = things()
    cam = s.camera
    if cam is None or tuple(cam.location) == first_cam:
        if cam is None:
            cam = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
            s.collection.objects.link(cam)
            s.camera = cam
        cam.rotation_mode = "XYZ"
        cam.rotation_euler = Vector((-1, 1.35, -0.62)).to_track_quat("-Z", "Y").to_euler()
        cam.data.clip_end = 5000
        if objs:
            bpy.context.view_layer.update()
            pts = [c for o in objs for c in corners(o)]
            mid = sum(pts, Vector()) / len(pts)
            pts = [mid + (p - mid) * 1.12 for p in pts]
            at, _ = cam.camera_fit_coords(bpy.context.evaluated_depsgraph_get(), [v for p in pts for v in p])
            cam.location = at
    lights = [o for o in s.objects if o.type == "LIGHT" and tuple(o.location) != first_light]
    if not lights:
        for o in [o for o in s.objects if o.type == "LIGHT"]:
            bpy.data.objects.remove(o, do_unlink=True)
        sun = bpy.data.objects.new("Sun", bpy.data.lights.new("Sun", "SUN"))
        sun.data.energy, sun.data.angle = 2.4, 0.15
        sun.rotation_euler = Vector((0.35, 1, -1.1)).to_track_quat("-Z", "Y").to_euler()
        s.collection.objects.link(sun)
    if s.world is None:
        s.world = bpy.data.worlds.new("World")
    bg = next((n for n in (s.world.node_tree.nodes if s.world.node_tree else []) if n.type == "BACKGROUND"), None)
    if bg and max(bg.inputs["Color"].default_value[:3]) < 0.06:
        bg.inputs["Color"].default_value = (0.5, 0.72, 0.95, 1)
        bg.inputs["Strength"].default_value = 0.45
        s.view_settings.view_transform = "Standard"
    bpy.context.view_layer.update()
    for o in objs:
        seen = [world_to_camera_view(s, cam, c) for c in corners(o)]
        if any(not (-0.01 <= v.x <= 1.01 and -0.01 <= v.y <= 1.01 and v.z > 0) for v in seen):
            cut.append(o.name)
def render(p):
    s = bpy.context.scene
    full = job["paths"]["render"][p]
    cut.clear()
    stage()
    s.render.image_settings.file_format = "PNG" if full.lower().endswith(".png") else "JPEG"
    s.render.filepath, old = full, s.render.filepath
    bpy.ops.render.render(write_still=True)
    s.render.filepath = old
    made.append(full)
def export(p):
    full = job["paths"]["export"][p]
    kind = full.lower().rsplit(".", 1)[1]
    {"glb": lambda: bpy.ops.export_scene.gltf(filepath=full), "fbx": lambda: bpy.ops.export_scene.fbx(filepath=full),
     "obj": lambda: bpy.ops.wm.obj_export(filepath=full), "stl": lambda: bpy.ops.wm.stl_export(filepath=full)}[kind]()
    made.append(full)
def image(p):
    return bpy.data.images.load(job["paths"]["image"][p])
def out(*a, **k):
    said.append(" ".join(str(x) for x in a)[:300])
real = builtins.__import__
def imp(name, g=None, l=None, f=(), level=0):
    if name not in job["imports"] or level:
        raise ImportError(name)
    return real(name, g, l, f, level)
safe = {k: getattr(builtins, k) for k in job["builtins"]}
safe.update(print=out, __import__=imp)
ans = {"ok": True}
first_cam = tuple(bpy.context.scene.camera.location) if job["new"] and bpy.context.scene.camera else None
first_light = next((tuple(o.location) for o in bpy.context.scene.objects if job["new"] and o.type == "LIGHT"), None)
try:
    exec(compile(job["code"], "script", "exec"), {"__builtins__": safe, "__name__": "script",
                                                    "render": render, "export": export, "image": image})
    bpy.ops.wm.save_as_mainfile(filepath=job["out"], check_existing=False)
except BaseException as e:
    line = next((f.lineno for f in reversed(traceback.extract_tb(e.__traceback__)) if f.filename == "script"), None)
    ans = {"ok": False, "error": f"{type(e).__name__}: {e}"[:400], "line": line}
def look(o):
    d = {"name": o.name, "type": o.type, "at": [round(v, 2) for v in o.location], "size": [round(v, 2) for v in o.dimensions]}
    mats = []
    for m in (s.material for s in o.material_slots if s.material):
        b = next((n for n in (m.node_tree.nodes if m.node_tree else []) if n.type == "BSDF_PRINCIPLED"), None)
        mats.append(m.name + (" color " + str([round(v, 2) for v in b.inputs["Base Color"].default_value[:3]]) if b else ""))
    return {**d, "materials": mats} if mats else d
ans.update(said=said[-20:], made=made, cut=cut[:12], objects=[look(o) for o in list(bpy.context.scene.objects)[:25]],
           count=len(bpy.context.scene.objects))
json.dump(ans, open(job["answer"], "w", encoding="utf-8"))
'''


def find_blender() -> str | None:
    found = []
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            found += Path(base).glob("Blender Foundation/Blender*/blender.exe")

    def version(p: Path):
        return [int(x) for x in re.findall(r"\d+", p.parent.name)]

    return str(max(found, key=version)) if found else shutil.which("blender")


def _blender(start: str, out: str, code: str) -> str:
    used = check_blender(code)
    exe = find_blender()
    if exe is None:
        raise FileToolError("Blender is not installed on this PC")
    src = None if start.strip().lower() in ("", "new") else _old_file(start, ".blend")
    dst = _new_file(out, ".blend")
    paths = {h: {raw: str((_old_file if h == "image" else _new_file)(raw, *_HELPERS[h])) for raw in raws} for h, raws in used.items()}
    with tempfile.TemporaryDirectory(prefix="echo-blender-") as tmp:
        t = Path(tmp)
        job = {"code": code, "paths": paths, "out": str(dst), "answer": str(t / "answer.json"), "new": src is None, "builtins": _BUILTINS,
               "imports": sorted(_IMPORTS)}
        (t / "job.json").write_text(json.dumps(job), encoding="utf-8")
        (t / "run.py").write_text(_BLENDER_RUNNER, encoding="utf-8")
        cmd = [exe, "--background", "--factory-startup", "--disable-autoexec", *([str(src)] if src else []),
               "--python", str(t / "run.py"), "--", str(t / "job.json")]
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=BLENDER_S, creationflags=_NO_WINDOW if sys.platform == "win32" else 0)
        except subprocess.TimeoutExpired:
            raise FileToolError(f"the Blender script took over {BLENDER_S} s and was stopped: make it simpler") from None
        try:
            ans = json.loads((t / "answer.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            tail = (p.stderr or p.stdout or b"").decode("utf-8", "replace").strip()[-200:]
            raise FileToolError(f"Blender gave no answer: {tail}") from None
    _ours.update(str(x).lower() for x in ([dst] if ans["ok"] else []) + ans["made"])
    if not ans["ok"]:
        names = ", ".join(o["name"] for o in ans["objects"])
        raise FileToolError(f"line {ans['line']}: {ans['error']}. Nothing was saved. Objects there: {names}")
    made = "".join(f", {_short(Path(x))}" for x in ans["made"])
    said = f" It printed: {' / '.join(ans['said'])}." if ans["said"] else ""
    if ans.get("cut"):
        said += (f" NOT whole in the picture (cut off or out of the camera's view): {', '.join(ans['cut'])}: run it again under a new "
                 "name without a camera of your own, it is then placed to show everything.")
    return (f"saved {_short(dst)}{made}. The scene now has {ans['count']} object(s): {json.dumps(ans['objects'], ensure_ascii=False)}."
            f'{said} Show it with open "{_short(dst)}"')


# -------------------------------------------------------------- Photoshop

PS_FILES = {"savePng": (".png",), "saveJpg": (".jpg", ".jpeg"), "savePsd": (".psd",), "openImage": (*PICTURES, ".psd", ".tif", ".tiff", ".webp")}
_PS_NO = set("""File Folder eval Function constructor prototype system BridgeTalk Socket ExternalObject XML XMLList XMP XMPMeta XMPFile
 load open doAction executeAction executeActionGet ActionDescriptor ActionReference ActionList playbackParameters save saveAs
 exportDocument close quit include includepath target engine preferences scriptPreferences toSource reflect watch unwatch callee caller
 runMenuItem apply call bind this global with prompt alert confirm notifiers notifiersEnabled deleteFiles getFiles path fullName
 freeMemory fsName execute beep bringToFront changeColorSettings showColorPicker openDialog openDialogs Window ScriptUI
 import export importVariables importAnnotations place embed relink createThumbnail suspendHistory batch makeContactSheet
 Object defineProperty getPrototypeOf fromCharCode makePDFPresentation makePhotoshopPhotoGallery makePhotomerge takeScreenshot stringIDToTypeID charIDToTypeID""".split())
_JS_BEFORE_REGEX = {"return", "typeof", "in", "case", "do", "else", "void", "delete", "new", "instanceof", "throw"}


def _js_path(p: Path) -> str:
    return p.as_posix().replace("%", "%25")  # File() would read %2F as /


def check_photoshop(code: str) -> str:
    """The script without comments and with its helper paths checked and written out in full."""
    return _check_jsx(code, PS_FILES, _PS_NO, "not allowed in a Photoshop script: {}. Change only documents and layers; "
                      "files only through openImage('...'), savePng('...'), saveJpg('...'), savePsd('...')")[0]


def _check_jsx(code: str, helpers: dict[str, tuple], banned: set[str], hint: str) -> tuple[str, list[Path]]:
    """ExtendScript that names nothing in banned and gives helpers only paths in quotes; also the new files it will make."""
    out, i, plain = [], 0, ""  # plain: the code so far without what strings hold

    def no(what: str):
        raise FileToolError(hint.replace("{}", what, 1))

    while i < len(code):
        ch = code[i]
        if ch in "'\"":
            j = i + 1
            while j < len(code) and code[j] != ch:
                if code[j] in "\r\n":
                    no("a string over several lines")
                j += 2 if code[j] == "\\" else 1
            if j >= len(code):
                no("a string without its end")
            out.append(("s", code[i:j + 1]))
            plain += '""'
            i = j + 1
        elif code.startswith("//", i):
            m = re.compile(r"[\r\n]").search(code, i)
            i = m.start() if m else len(code)
        elif code.startswith("/*", i):
            end = code.find("*/", i + 2)
            if end < 0:
                no("a comment without its end")
            out.append(("c", " "))
            plain += " "
            i = end + 2
        elif ch.isalpha() or ch == "_":
            m = re.compile(r"\w+").match(code, i)
            word = m.group(0)
            if word in banned or word.startswith(("_", "ECHO_")) or not word.isascii():
                no(word)
            if word == "app" and not re.match(r"\s*\.", code[m.end():]):  # app = {...} would give the helpers a false app
                no("app without a . after it")
            out.append(("w", word))
            plain += word
            i = m.end()
        else:
            before = plain.rstrip()
            last = re.search(r"\w+$", before)
            if ch in "\\#@$`" or not (ch.isascii() or ch.isspace()) or code.startswith("</", i):
                no(ch)
            if ch == "/" and (not re.search(r"[\w)\]]$", before) or (last and last.group(0) in _JS_BEFORE_REGEX)):
                no("a regular expression")
            if ch == "[" and re.search(r"[\w)\]\"]$", before) and not (last and last.group(0) in _JS_BEFORE_REGEX) \
                    and not re.match(r"\[\s*\d+\s*\]", code[i:]):
                no("[...] with anything but a number (use at(list, i) for the item number i)")
            out.append(("p", ch))
            plain += ch
            i += 1
    text, new = [], []
    for k, (kind, tok) in enumerate(out):
        if kind == "w" and tok in helpers:
            rest = [(a, b) for a, b in out[k + 1:] if b.strip()][:3]
            end = ")" if helpers[tok] else ","
            if len(rest) < 3 or rest[0][1] != "(" or rest[1][0] != "s" or rest[2][1] != end:
                no(f"{tok}() with anything but " + ("one path written out in quotes" if helpers[tok] else "a text in quotes, then the property"))
        if kind == "s":
            prev = [b for _, b in out[:k] if b.strip()][-2:]
            if len(prev) == 2 and prev[1] == "(" and prev[0] in helpers:
                if not helpers[prev[0]]:
                    if "\\" in tok:
                        no("a backslash in an expression")
                    _check_jsx(tok[1:-1], {}, banned, hint)
                    text.append(tok)
                    continue
                raw = _unescape(tok[1:-1]) if "\\\\" in tok else tok[1:-1]
                old = prev[0].startswith(("open", "import"))
                full = (_old_file if old else _new_file)(raw, *helpers[prev[0]])
                new += [] if old else [full]
                tok = json.dumps(_js_path(full))
        text.append(tok)
    names = "|".join(helpers)
    taken = names + "|at|fill|text" if helpers is PS_FILES else names
    if names and (re.search(rf"\b(?:function|var|catch)\s*\(?\s*(?:{taken})\b", plain) or re.search(rf"(?<![\w.])(?:{names})\s*=", plain)):
        no("a new meaning for a helper")
    return "".join(text), new


# Trusted: the helpers the script may call, and what Photoshop shows afterwards.
_PS_FRAME = r'''
var ECHO_MADE = [];
function savePng(p) { app.activeDocument.saveAs(new File(p), new PNGSaveOptions(), true, Extension.LOWERCASE); ECHO_MADE.push(p); }
function saveJpg(p) { var o = new JPEGSaveOptions(); o.quality = 11; app.activeDocument.saveAs(new File(p), o, true, Extension.LOWERCASE); ECHO_MADE.push(p); }
function savePsd(p) { app.activeDocument.saveAs(new File(p), new PhotoshopSaveOptions(), false, Extension.LOWERCASE); ECHO_MADE.push(p); }
function openImage(p) { return app.open(new File(p)); }
function at(list, i) { return list[+i]; }
function rgb(r, g, b) { var c = new SolidColor(); c.rgb.red = r; c.rgb.green = g; c.rgb.blue = b; return c; }
function fill(r, g, b) { app.activeDocument.selection.fill(rgb(r, g, b)); }
function fillAll(r, g, b) { app.activeDocument.selection.selectAll(); fill(r, g, b); app.activeDocument.selection.deselect(); }
function box(x, y, w, h, r, g, b) { var s = app.activeDocument.selection; s.select([[x, y], [x + w, y], [x + w, y + h], [x, y + h]]); fill(r, g, b); s.deselect(); }
function text(t, x, y, size, r, g, b) { var l = app.activeDocument.artLayers.add(); l.kind = LayerKind.TEXT; var i = l.textItem; i.contents = t; i.size = new UnitValue(size, "px"); i.position = [x, y]; i.color = rgb(r || 0, g || 0, b || 0); return l; }
function headline(t, y, size, r, g, b) {
  var d = app.activeDocument, l = text(t, 0, y, size, r, g, b), i = l.textItem, room = d.width.as("px") * 0.88, w, z;
  try { i.font = "Arial-Black"; } catch (e) { }
  i.justification = Justification.CENTER; i.position = [d.width.as("px") / 2, y];
  z = l.bounds; w = z[2].as("px") - z[0].as("px");
  if (w > room) i.size = new UnitValue(size * room / w, "px");
  return l;
}
function ECHO_RING(x, y, n) { var a = [], k; for (k = 0; k < 180; k++) a.push([x + n * Math.cos(k * Math.PI / 90), y + n * Math.sin(k * Math.PI / 90)]); return a; }
function circle(x, y, n, r, g, b, r2, g2, b2) {
  var s = app.activeDocument.selection, k, m = 60, f, top;
  s.select(ECHO_RING(x, y, n)); fill(r, g, b);
  for (k = 1; r2 !== undefined && k < m; k++) {
    f = k / (m - 1); top = y - n + 2 * n * k / m;
    s.select(ECHO_RING(x, y, n)); s.select([[x - n, top], [x + n, top], [x + n, y + n], [x - n, y + n]], SelectionType.INTERSECT);
    try { fill(r + (r2 - r) * f, g + (g2 - g) * f, b + (b2 - b) * f); } catch (e) { }
  }
  s.deselect(); return app.activeDocument.activeLayer;
}
function gradient(r, g, b, r2, g2, b2) {
  var d = app.activeDocument, w = d.width.as("px"), h = d.height.as("px"), k, m = 64, f;
  for (k = 0; k < m; k++) { f = k / (m - 1); box(0, Math.floor(h * k / m), w, Math.ceil(h / m) + 1, r + (r2 - r) * f, g + (g2 - g) * f, b + (b2 - b) * f); }
  d.selection.selectAll(); d.activeLayer.applyGaussianBlur(h / m); d.selection.deselect(); return d.activeLayer;
}
function glow(l, size) {
  var d = app.activeDocument, c = l.duplicate(), e;
  if (c.kind == LayerKind.TEXT) c.rasterize(RasterizeType.ENTIRELAYER);
  c.move(l, ElementPlacement.PLACEAFTER); c.applyGaussianBlur(size || 12); c.name = "Glow";
  e = c.duplicate(); e.applyGaussianBlur((size || 12) * 2); d.activeLayer = l; return l;
}
function undo() { var h = app.activeDocument.historyStates; app.activeDocument.activeHistoryState = h[h.length - 2]; }
(function () {
  var units = app.preferences.rulerUnits, dialogs = app.displayDialogs, res = "ok";
  app.preferences.rulerUnits = Units.PIXELS; app.displayDialogs = DialogModes.NO;
  try { (function () {
/*CODE*/
  })(); } catch (e) { res = "ERR " + e + " (line " + (e.line ? e.line - /*FIRST*/ : "?") + ")"; }
  var now = "no document is open";
  if (app.documents.length) { var d = app.activeDocument, n = []; for (var i = 0; i < d.layers.length && i < 20; i++) { var z = d.layers[i].bounds; n.push(d.layers[i].name + " (" + Math.round(z[0].as("px")) + "," + Math.round(z[1].as("px")) + " to " + Math.round(z[2].as("px")) + "," + Math.round(z[3].as("px")) + ")"); }
    now = d.name + ", " + Math.round(d.width.as("px")) + " x " + Math.round(d.height.as("px")) + " px, layers: " + n.join(", "); }
  app.preferences.rulerUnits = units; app.displayDialogs = dialogs;
  return res + "\n" + now + "\n" + ECHO_MADE.join("|");
})();
'''
_PS_RUN = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
           "$a=New-Object -ComObject Photoshop.Application; $a.DoJavaScript([IO.File]::ReadAllText($env:ECHO_JSX))")


def photoshop_script(code: str) -> str:
    head, tail = _PS_FRAME.split("/*CODE*/")
    return head + check_photoshop(code) + tail.replace("/*FIRST*/", str(head.count("\n")))


def _photoshop(code: str) -> str:
    js = photoshop_script(code)
    with tempfile.TemporaryDirectory(prefix="echo-ps-") as tmp:
        f = Path(tmp) / "run.jsx"
        f.write_text(js, encoding="utf-8")
        try:
            p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_RUN], capture_output=True,
                               timeout=PHOTOSHOP_S, creationflags=_NO_WINDOW if sys.platform == "win32" else 0,
                               env={**os.environ, "ECHO_JSX": str(f)})
        except subprocess.TimeoutExpired:
            raise FileToolError("Photoshop did not answer: it may be starting, or a window is open in it. Look at the screen") from None
    said = p.stdout.decode("utf-8", "replace").strip().replace("\r", "")
    if p.returncode or not said:
        err = p.stderr.decode("utf-8", "replace").strip().split("\n")[0][:200]
        raise FileToolError(f"Photoshop did not run it: {err or 'no answer'} (is it installed, or is a window open in it?)")
    res, now, made = [*said.split("\n"), "", ""][:3]
    files = [Path(x.replace("%25", "%")) for x in made.split("|") if x]
    _ours.update(str(x).lower() for x in files)
    if res != "ok":
        raise FileToolError(f"{res[4:][:300]}. Photoshop now: {now}")
    missing = [x for x in files if not x.is_file()]
    if missing:
        raise FileToolError(f"Photoshop saved no file at {_short(missing[0])}")
    return "Photoshop ran it. Now: " + now + ("; saved " + ", ".join(_short(x) for x in files) if files else "")


# ---------------------------------------------------------- After Effects

AE_FILES = {"importMedia": (*PICTURES, ".psd", ".tif", ".tiff", ".gif", ".mp4", ".mov", ".avi", ".wav", ".mp3"), "saveFrame": (".png",),
            "express": ()}  # an expression is code too: plain text in quotes that passes the same check
_AE_NO = _PS_NO | set("""expression expressionEngine autoFixExpressions applyPreset executeCommand findMenuCommandId scheduleTask
 cancelTask file importFile ImportOptions setDefaultImportFolder replace replaceWithSequence setProxy setProxyWithSequence renderQueue
 saveFrameToPng exportAsMotionGraphicsTemplate openInEssentialGraphics openFast openTemplate newProject settings onError exitCode
 exitAfterLaunchAndEval setSavePreferencesOnQuit saveProjectOnCrash setMemoryUsageLimits setMultiFrameRenderingConfig parseSwatchFile
 synchronizeSettings showWindow CSXSEvent importFileWithDialog importPlaceholderWithDialog replaceWithDialog saveWithDialog
 watchFolder endWatchFolder pauseWatchFolder newTeamProject openTeamProject shareTeamProject syncTeamProject closeTeamProject
 convertTeamProject listTeamProjects isTeamProjectOpen isAnyTeamProjectOpen isTeamProjectEnabled isLoggedInToTeamProject
 resolveConflict""".split())
_AE_HINT = ("not allowed in an After Effects script: {}. Change only comps and layers; files only through importMedia('...') and "
            "saveFrame('...png'), expressions only with express('wiggle(2, 30)', layer.position), the .aep is saved for you")


# Trusted: runs the checked code in a second After Effects without windows and tells what is in the project then.
_AE_FRAME = r"""
var ECHO_JOB = /*JOB*/, ECHO_COMP = null;
function ECHO_NOW() {
  for (var i = 1; !ECHO_COMP && i <= app.project.numItems; i++) if (app.project.item(i) instanceof CompItem) ECHO_COMP = app.project.item(i);
  if (!ECHO_COMP) throw new Error("there is no comp yet: newComp('Name', 1920, 1080, 5, 30)");
  return ECHO_COMP;
}
function newComp(name, w, h, seconds, fps) { return ECHO_COMP = app.project.items.addComp(name, w || 1920, h || 1080, 1, seconds || 10, fps || 30); }
function useComp(name) {
  for (var i = 1; i <= app.project.numItems; i++) { var c = app.project.item(i); if (c instanceof CompItem && c.name == name) return ECHO_COMP = c; }
  throw new Error("no comp has the name " + name);
}
function at(list, i) { return list[+i]; }
function addBox(x, y, w, h, r, g, b) {
  var c = ECHO_NOW(), l = c.layers.addSolid([r / 255, g / 255, b / 255], "Box", w, h, 1, c.duration);
  l.position.setValue([x + w / 2, y + h / 2]); return l;
}
function fillAll(r, g, b) { var c = ECHO_NOW(), l = addBox(0, 0, c.width, c.height, r, g, b); l.name = "Background"; l.moveToEnd(); return l; }
function addText(words, x, y, size, r, g, b) {
  var c = ECHO_NOW(), l = c.layers.addText(words), p = l.property("Source Text"), d = p.value;
  d.resetCharStyle(); d.font = "ArialMT"; d.fontSize = size || 120; d.applyFill = true;
  d.fillColor = r === undefined ? [1, 1, 1] : [r / 255, g / 255, b / 255];
  d.justification = x === undefined ? ParagraphJustification.CENTER_JUSTIFY : ParagraphJustification.LEFT_JUSTIFY;
  p.setValue(d);
  var s = l.sourceRectAtTime(0, false);
  if (x === undefined) { l.anchorPoint.setValue([s.left + s.width / 2, s.top + s.height / 2]); l.position.setValue([c.width / 2, c.height / 2]); }
  else l.position.setValue([x, y]);
  return l;
}
function importMedia(p) {
  var f = app.project.importFile(new ImportOptions(new File(p)));
  try { ECHO_NOW(); } catch (e) { newComp(f.name.replace(/\.\w+$/, ""), f.width, f.height, f.duration || 5, f.frameRate || 30); }
  return ECHO_COMP.layers.add(f);
}
// saveFrameToPng writes only now and then without a window, so the render queue makes a TIFF and Python the PNG.
function saveFrame(p) {
  var c = ECHO_NOW(), q = app.project.renderQueue, off = [], n = 0, i;
  for (i = 1; i <= q.numItems; i++) if (q.item(i).render) { off.push(q.item(i)); q.item(i).render = false; }
  while (ECHO_JOB.frames[n] != p) n++;
  var r = q.items.add(c), o = r.outputModule(1), all = o.templates, kind = null;
  try {
    for (i = 0; i < all.length; i++) if (/^TIFF/.test(all[i])) kind = all[i];
    if (!kind) throw new Error("After Effects has no TIFF output template");
    o.applyTemplate(kind);
    r.timeSpanStart = c.time; r.timeSpanDuration = c.frameDuration;
    o.file = new File(ECHO_JOB.dir + "/shot" + n + "_[#####].tif");
    q.render();
  } finally {
    r.remove();
    for (i = 0; i < off.length; i++) off[i].render = true;
  }
}
function express(code, prop) { prop.expression = code; if (prop.expressionError) throw new Error("expression: " + prop.expressionError); }
function ECHO_LOOK() {
  var out = [];
  for (var i = 1; i <= app.project.numItems && out.length < 40; i++) {
    var c = app.project.item(i);
    if (!(c instanceof CompItem)) continue;
    out.push("comp " + c.name + ": " + c.width + " x " + c.height + ", " + c.duration + " s, " + c.frameRate + " fps, " + c.numLayers + " layer(s)");
    for (var k = 1; k <= c.numLayers && k <= 20; k++) {
      var l = c.layer(k), say = "layer " + k + " " + l.name;
      if (l instanceof TextLayer) say += ", says " + l.property("Source Text").value.text;
      if (l.property("Position") && !l.threeDLayer) say += ", at " + Math.round(l.position.value[0]) + "," + Math.round(l.position.value[1]) + ", rotation " + l.rotation.value + ", opacity " + l.opacity.value;
      out.push(say);
    }
  }
  return out.length ? out.join("; ") : "no comp in the project";
}
(function () {
  var res = "ok", now = "";
  app.beginSuppressDialogs(); app.setSavePreferencesOnQuit(false);
  try {
    if (ECHO_JOB.start) app.open(new File(ECHO_JOB.start));
    eval(ECHO_JOB.code);
    app.project.save(new File(ECHO_JOB.out));
  } catch (e) { res = "ERR " + (e.message || typeof e); if (e.line > 1000) res += " (line " + (e.line - 1000) + ")"; }  // "" + e would end After Effects here
  try { now = ECHO_LOOK(); } catch (e) { now = "?"; }
  var f = new File(ECHO_JOB.dir + "/answer.txt"); f.encoding = "UTF-8"; f.open("w"); f.write(res.replace(/\s+/g, " ") + "\n" + now); f.close();
  app.quit();
})();
"""


def find_aftereffects() -> str | None:
    found = list(Path(os.environ.get("ProgramFiles") or "C:/Program Files").glob("Adobe/Adobe After Effects*/Support Files/AfterFX.com"))
    return str(max(found, key=lambda p: [int(x) for x in re.findall(r"\d+", p.parts[-3])])) if found else None


def _stamp(p: Path) -> tuple[int, int] | None:
    return (p.stat().st_mtime_ns, p.stat().st_size) if p.is_file() else None


def _aftereffects(start: str, out: str, code: str) -> str:
    from PIL import Image

    code, frames = check_aftereffects(code)
    exe = find_aftereffects()
    if exe is None:
        raise FileToolError("After Effects is not installed on this PC")
    src = None if start.strip().lower() in ("", "new") else _old_file(start, ".aep")
    dst = _new_file(out, ".aep")
    before = {p: _stamp(p) for p in (dst, *frames)}
    with tempfile.TemporaryDirectory(prefix="echo-ae-", ignore_cleanup_errors=True) as tmp:
        t = Path(tmp)
        job = {"start": _js_path(src) if src else "", "out": _js_path(dst), "dir": _js_path(t), "frames": [_js_path(p) for p in frames],
               "code": "\n" * 1000 + f"(function () {{{code}\n}})()"}  # its lines start at 1001, the helpers' end before
        (t / "run.jsx").write_text(_AE_FRAME.replace("/*JOB*/", json.dumps(job)), encoding="utf-8")
        # -m: a second After Effects, so one the user has open keeps its project.
        ae = subprocess.Popen([exe, "-m", "-noui", "-r", str(t / "run.jsx")], cwd=tmp, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW if sys.platform == "win32" else 0)
        answer, end = t / "answer.txt", time.monotonic() + AFTEREFFECTS_S
        while ae.poll() is None and time.monotonic() < end:
            if answer.exists():  # all is written: a plug-in may keep it from closing, so it gets 5 s for that
                end = min(end, time.monotonic() + 5)
            time.sleep(0.1)
        if slow := ae.poll() is None:
            # Its own helpers (extension panels) outlive it otherwise.
            subprocess.run(["taskkill", "/PID", str(ae.pid), "/T", "/F"], capture_output=True, creationflags=_NO_WINDOW)
            ae.wait(10)
        if not answer.exists():
            raise FileToolError(f"the After Effects script took over {AFTEREFFECTS_S} s and was stopped: make it simpler" if slow else
                                "After Effects gave no answer (is it signed in and able to start?)")
        res, _, now = answer.read_text(encoding="utf-8-sig").partition("\n")
        for n, p in enumerate(frames if res == "ok" else []):
            shots = sorted(t.glob(f"shot{n}_*.tif"), key=lambda x: x.stat().st_mtime_ns)
            if shots:
                with Image.open(shots[-1]) as im:
                    im.save(p)
    made = [p for p in before if _stamp(p) not in (None, before[p])]
    _ours.update(str(p).lower() for p in made)
    if res != "ok":
        raise FileToolError(f"{res[4:][:300]}. The project was not saved. In it: {now[:600]}")
    missing = [p for p in before if p not in made]
    if missing:
        raise FileToolError(f"After Effects saved no file at {_short(missing[0])}")
    return f'saved {", ".join(_short(p) for p in made)}. The project now has {now[:1500]}. Show it with open "{_short(dst)}"'


def check_aftereffects(code: str) -> tuple[str, list[Path]]:
    """The script with its paths and expressions checked, and the pictures it will make."""
    return _check_jsx(code, AE_FILES, _AE_NO, _AE_HINT)
