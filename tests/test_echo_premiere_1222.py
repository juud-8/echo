"""Echo: premiere.timeline writes a cut Premiere can import, only in the user's folders."""

import re
import xml.etree.ElementTree as ET

import pytest

from freefall.live import files, owl_plan, premiere, scripts
from freefall.live import agent as agent_mod

VID = {"seconds": 10.0, "fps": 29.97, "width": 1920, "height": 1080, "turn": 0, "channels": 2, "hz": 48000}
MP3 = {"seconds": 60.0, "fps": 0, "width": 0, "height": 0, "turn": 0, "channels": 2, "hz": 44100}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_known_folder", lambda name: tmp_path / name.capitalize())
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(scripts, "_ours", set())
    monkeypatch.setattr(premiere, "_ours", scripts._ours)
    (tmp_path / "Videos").mkdir()
    for n in ("a.mp4", "b & c.mp4", "song.mp3", "x.txt"):
        (tmp_path / "Videos" / n).write_bytes(b"x")
    monkeypatch.setattr(premiere, "probe", lambda ps: [dict(MP3 if p.suffix == ".mp3" else VID) for p in ps])
    return tmp_path


def items(root, kind):
    return [[(c.findtext("name"), *(int(c.findtext(t)) for t in ("start", "end", "in", "out"))) for c in t.findall("clipitem")]
            for t in root.findall(f"sequence/media/{kind}/track")]


def test_clips_follow_each_other_with_their_sound_and_music_below(home):
    said = premiere.run(r'premiere.timeline "Videos\\Trip.xml" "Videos\\a.mp4 | 2 | 0:05" "Videos\\b & c.mp4" "Videos\\song.mp3 | 0 | 8"')
    text = (home / "Videos" / "Trip.xml").read_text("utf-8")
    assert text.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>')
    root = ET.fromstring(text)
    v1 = [("a.mp4", 0, 90, 60, 150), ("b & c.mp4", 90, 389, 0, 299)]
    song = [("song.mp3", 0, 240, 0, 240)]
    assert items(root, "video") == [v1] and items(root, "audio") == [v1, v1, song, song]
    assert root.get("version") == "4" and root.findtext("sequence/duration") == "389" and root.findtext("sequence/rate/ntsc") == "TRUE"
    urls = [e.text for e in root.iter("pathurl")]
    assert len(urls) == 3 and urls[1].endswith("/Videos/b%20%26%20c.mp4") and all(u.startswith("file://localhost/") and "\\" not in u for u in urls)
    ids = [e.get("id") for e in root.iter("clipitem")]
    assert len(ids) == len(set(ids)) and {e.text for e in root.iter("linkclipref")} <= set(ids)
    assert "3 clip(s), 13.0 s" in said and str(home / "Videos" / "Trip.xml") in said


def test_the_size_and_rate_come_from_the_first_video():
    text, _ = premiere.build("x", [{**VID, "fps": 25, "turn": 90, "path": premiere.Path("C:/v/a.mp4"), "start": 0, "end": None}])
    root = ET.fromstring(text)
    sc = root.find("sequence/media/video/format/samplecharacteristics")
    assert (sc.findtext("width"), sc.findtext("height"), sc.findtext("rate/timebase"), sc.findtext("rate/ntsc")) == ("1080", "1920", "25", "FALSE")


@pytest.mark.parametrize("args", [
    r'"Videos\\T.xml"', r'"Videos\\T.prproj" "Videos\\a.mp4"', r'"C:\\Windows\\T.xml" "Videos\\a.mp4"', r'"Videos\\T.xml" "C:\\Windows\\a.mp4"',
    r'"Videos\\T.xml" "Videos\\none.mp4"', r'"Videos\\T.xml" "Videos\\x.txt"', r'"Videos\\T.xml" "Videos\\a.mp4 | 8 | 3"',
    r'"Videos\\T.xml" "Videos\\a.mp4 | 20"', r'"Videos\\T.xml" "Videos\\a.mp4 | soon"', r'"Videos\\T.xml" "Videos\\a.mp4 | 1 | 2 | 3"',
    r'"AppData\\T.xml" "Videos\\a.mp4"', r'"Videos\\T.xml" Videos\\a.mp4',
])
def test_what_it_refuses_leaves_nothing_behind(home, args):
    with pytest.raises(files.FileToolError):
        premiere.run("premiere.timeline " + args)
    assert not list(home.rglob("T.*"))


def test_it_never_replaces_a_file_of_the_user(home):
    mine = home / "Videos" / "Trip.xml"
    mine.write_text("mine")
    line = r'premiere.timeline "Videos\\Trip.xml" "Videos\\a.mp4"'
    with pytest.raises(files.FileToolError, match="already exists"):
        premiere.run(line)
    assert mine.read_text() == "mine"
    mine.unlink()
    premiere.run(line)
    premiere.run(line)  # its own may be made again


def test_the_planner_line_is_known_and_taught_only_for_premiere():
    line = r'premiere.timeline "Videos\\Trip.xml" "Videos\\a.mp4 | 2.5 | 10"'
    assert owl_plan.parse(line)[0] == [line]
    assert "premiere.timeline" in owl_plan.system_for("join my clips in Premiere")
    assert "premiere.timeline" not in owl_plan.system_for("open notepad")
    assert agent_mod._NOTED.match(line) and re.match(r"Making", agent_mod._human_step_label(line))
