"""Echo: scripts for After Effects: only the project, never the PC. After Effects itself is not started here."""

import json
import re
from pathlib import Path

import pytest
from PIL import Image

from freefall.live import agent, files, owl_plan, scripts


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_known_folder", lambda name: tmp_path / name.capitalize())
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(scripts, "_ours", set())
    (tmp_path / "Pictures").mkdir()
    (tmp_path / "Pictures" / "logo.png").write_bytes(b"x")
    return tmp_path


GOOD = """var c = newComp('Logo', 1920, 1080, 5, 30); // the comp
var l = importMedia('Pictures\\\\logo.png');
l.rotation.setValue(45); l.position.setValue([c.width / 2, 540]);
express('wiggle(2, 30)', l.position);
at(c.layers, 1).name = 'File'; c.time = 1;
saveFrame('Pictures\\\\frame.png');"""


def test_a_normal_script_passes(home):
    code, new = scripts.check_aftereffects(GOOD)
    assert new == [home / "Pictures" / "frame.png"]
    assert (home / "Pictures" / "logo.png").as_posix() in code and "// the comp" not in code


@pytest.mark.parametrize("bad", [
    "new File('C:/x').remove()", "system.callSystem('calc')", "eval('1')", "app.project.file", "app.project.importFile('x')",
    "new ImportOptions()", "app.project.renderQueue.items.add(c)", "app.executeCommand(2)", "app.scheduleTask('x', 1, false)",
    "app.preferences.x", "app.settings.saveSetting('a', 'b', 'c')", "app.watchFolder('x')", "app.open()", "app.project.save()",
    "app.project.saveWithDialog()", "app.newProject()", "app.quit()", "c.saveFrameToPng(0, 'x')", "c.exportAsMotionGraphicsTemplate(true)",
    "l.applyPreset('x')", "app.onError = f", "app.project.expressionEngine = 'extendscript'", "app.project.autoFixExpressions('a', 'b')",
    "l.position.expression = 'x'", "l['expression'] = 'x'", "express(x, l.position)", "express('a' + b, l.position)", "express('a')",
    "express('$.evalFile(1)', l.position)", "express('\\x65val(1)', l.position)", "express('new File(1)', p)", "var express = 1",
    "saveFrame(p)", "saveFrame('Pictures\\\\' + x)", "saveFrame('C:\\\\Windows\\\\x.png')", "saveFrame('Pictures\\\\x.exe')",
    "importMedia('AppData\\\\x.png')", "importMedia('Pictures\\\\none.png')", "ECHO_JOB.out = 'x'", "var a = app; a.name", "$.sleep(1)",
])
def test_scripts_cannot_leave_the_project(home, bad):
    with pytest.raises(files.FileToolError):
        scripts.check_aftereffects(bad)


def test_an_expression_may_hold_ordinary_code(home):
    code = "express('var t = time * 2; [value[0], value[1] + Math.sin(t) * 50]', l.position)"
    assert scripts.check_aftereffects(code) == (code, [])


def test_a_percent_sign_in_a_name_cannot_lead_elsewhere(home):
    code, _ = scripts.check_aftereffects("saveFrame('Pictures\\\\a%2F..%2Fb.png')")
    assert "a%252F..%252Fb.png" in code


@pytest.mark.parametrize("bad", ["ECHO_MADE.push('x')", "app = 1", "(app) = 1"])
def test_photoshop_scripts_cannot_fool_the_helpers(home, bad):
    with pytest.raises(files.FileToolError):
        scripts.check_photoshop(bad)


class FakeAE:
    """Stands in for After Effects: writes what the job asks for, then closes or keeps hanging."""
    pid = 4

    def __init__(self, answer, make, hangs):
        self.answer, self.make, self.hangs, self.seen, self.killed = answer, make, hangs, [], []

    def start(self, cmd, cwd=None, **kw):
        job = json.loads(re.search(r"var ECHO_JOB = (\{.*\}), ECHO_COMP", Path(cmd[-1]).read_text(encoding="utf-8"))[1])
        self.seen.append((cmd, job))
        if self.make:
            Path(job["out"]).write_bytes(b"RIFX")
            for n, _ in enumerate(job["frames"]):
                Image.new("RGB", (8, 8), (255, 0, 0)).save(Path(job["dir"]) / f"shot{n}_00030.tif")
        if self.answer is not None:
            (Path(job["dir"]) / "answer.txt").write_text(self.answer, encoding="utf-8")
        return self

    def poll(self):
        return None if self.hangs and not self.killed else 0

    def wait(self, s):
        return 0


def _fake(monkeypatch, answer, make=True, hangs=False):
    ae = FakeAE(answer, make, hangs)
    monkeypatch.setattr(scripts, "find_aftereffects", lambda: "AfterFX.com")
    monkeypatch.setattr(scripts.subprocess, "Popen", ae.start)
    monkeypatch.setattr(scripts.subprocess, "run", lambda cmd, **kw: ae.killed.append(cmd))
    monkeypatch.setattr(scripts, "AFTEREFFECTS_S", 0.3)
    return ae


LINE = r'''aftereffects.run "new" "Documents\\t.aep" "newComp('A', 1920, 1080, 5, 30);\naddText('HI');"'''


def test_it_runs_without_a_window_and_tells_what_is_there(home, monkeypatch):
    ae = _fake(monkeypatch, "ok\ncomp A: 1920 x 1080")
    said = scripts.run(LINE)
    assert "comp A: 1920 x 1080" in said and "t.aep" in said
    cmd, job = ae.seen[0]
    assert "-noui" in cmd and "-m" in cmd and job["start"] == "" and "addText('HI')" in job["code"]
    scripts.run(LINE)  # its own file: a second try may replace it


def test_a_frame_becomes_the_png_that_was_asked_for(home, monkeypatch):
    _fake(monkeypatch, "ok\ncomp A")
    said = scripts.run(LINE.replace("addText('HI');", "saveFrame('Pictures\\\\f.png');"))
    assert "f.png" in said and Image.open(home / "Pictures" / "f.png").format == "PNG"


def test_a_path_with_single_backslashes_still_works(home, monkeypatch):
    _fake(monkeypatch, "ok\ncomp A")
    said = scripts.run(r'''aftereffects.run "new" "Documents\t.aep" "newComp('A');\nsaveFrame('Pictures\new\title.png');"''')
    assert (home / "Pictures" / "new" / "title.png").is_file() and "title.png" in said


def test_one_that_answered_but_does_not_close_is_stopped(home, monkeypatch):
    ae = _fake(monkeypatch, "ok\ncomp A", hangs=True)
    assert "t.aep" in scripts.run(LINE)
    assert ae.killed == [["taskkill", "/PID", "4", "/T", "/F"]]


def test_an_endless_script_is_stopped_and_told(home, monkeypatch):
    ae = _fake(monkeypatch, None, make=False, hangs=True)
    with pytest.raises(files.FileToolError, match="was stopped"):
        scripts.run(LINE)
    assert ae.killed


@pytest.mark.parametrize("answer, make, says", [
    ("ERR nope is undefined (line 2)\nno comp", False, "nope is undefined"), (None, False, "no answer"), ("ok\ncomp A", False, "saved no file"),
])
def test_a_failure_is_told_as_one(home, monkeypatch, answer, make, says):
    _fake(monkeypatch, answer, make)
    with pytest.raises(files.FileToolError, match=says):
        scripts.run(LINE)


def test_a_users_project_is_never_overwritten(home, monkeypatch):
    ae = _fake(monkeypatch, "ok\n")
    (home / "Documents").mkdir()
    (home / "Documents" / "t.aep").write_bytes(b"mine")
    with pytest.raises(files.FileToolError, match="not overwritten"):
        scripts.run(LINE)
    assert not ae.seen


def test_the_planner_knows_the_line():
    lines, end, _ = owl_plan.parse(LINE)
    assert lines == [LINE] and end is None
    assert "aftereffects.run" in owl_plan.system_for("make a title in After Effects")
    other = owl_plan.system_for("open Spotify")
    assert "aftereffects.run" not in other and "bpy" not in other
    assert agent._human_step_label(LINE) == "Working in After Effects"
