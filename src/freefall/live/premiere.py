"""Echo: a rough cut for Premiere Pro (or DaVinci Resolve) as a timeline file, no dragging.

Premiere 2026 takes no script from outside: its command line needs a file put in Program Files,
UXP and CEP need a plug-in the user installs. It does import Final Cut Pro 7 XML (File > Import),
so the planner writes one line

    premiere.timeline "Videos\\Trip.xml" "Videos\\beach.mp4 | 2.5 | 10" "Videos\\city.mp4" "Music\\song.mp3 | 0 | 30"

(file | from second | to second; no times = the whole clip) and then imports Trip.xml. Videos follow
each other on V1 with their sound; sound files follow each other below, from the start. It reads
only what Windows says about the clips and writes one new .xml, in the user's folders
(live/files.py rules: nothing overwritten).

Format: Apple's "Final Cut Pro XML Interchange Format"; the premiere* attributes are the ones
Premiere's own importer (FCPXProjectConverter.prm) reads.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path
from urllib.parse import quote

from .files import _ARG, FileToolError, _short, _unescape
from .scripts import _NO_WINDOW, _new_file, _old_file, _ours

VERB = re.compile(r"^\s*premiere\.timeline\b\s*(.*)$", re.I | re.S)
VIDEO = (".mp4", ".mov", ".m4v", ".avi", ".wmv", ".mpg", ".mpeg", ".mts", ".m2ts")
SOUND = (".mp3", ".wav", ".m4a", ".aac", ".wma")
MAX_CLIPS = 100
_RATES = [Fraction(24000, 1001), Fraction(24), Fraction(25), Fraction(30000, 1001), Fraction(30), Fraction(50),
          Fraction(60000, 1001), Fraction(60)]

# What Explorer shows under Properties > Details; works for every format Windows can play.
_PROBE = r"""$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8
$sh=New-Object -ComObject Shell.Application
$out=foreach($p in (ConvertFrom-Json $env:ECHO_MEDIA)){
  $i=$sh.Namespace([IO.Path]::GetDirectoryName($p)).ParseName([IO.Path]::GetFileName($p))
  $g={param($k) $v=$i.ExtendedProperty($k); if($v -eq $null){0}else{[double]$v}}
  [pscustomobject]@{seconds=(& $g 'System.Media.Duration')/1e7; fps=(& $g 'System.Video.FrameRate')/1000
    width=(& $g 'System.Video.FrameWidth'); height=(& $g 'System.Video.FrameHeight'); turn=(& $g 'System.Video.Orientation')
    channels=(& $g 'System.Audio.ChannelCount'); hz=(& $g 'System.Audio.SampleRate')}
}
ConvertTo-Json -Compress @($out)"""


def probe(paths: list[Path]) -> list[dict]:
    """seconds, fps, width, height, turn (degrees), channels, hz of each file, as Windows reads them."""
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PROBE], capture_output=True, timeout=60,
                           creationflags=_NO_WINDOW if sys.platform == "win32" else 0,
                           env={**os.environ, "ECHO_MEDIA": json.dumps([str(x) for x in paths])})
        found = json.loads(p.stdout.decode("utf-8", "replace"))
    except (subprocess.TimeoutExpired, ValueError):
        raise FileToolError("Windows could not read the clips' length and size") from None
    return found if isinstance(found, list) else [found]


def _seconds(raw: str) -> float:
    m = re.fullmatch(r"(?:(\d+):)?(?:(\d+):)?(\d+(?:\.\d+)?)\s*s?", raw.strip(), re.I)
    if not m:
        raise FileToolError(f"{raw.strip()!r} is not a time: write seconds (12.5) or minutes:seconds (1:05)")
    a, b, c = m.groups()
    return (int(a) * 3600 + int(b) * 60 if b else int(a or 0) * 60) + float(c)


def _rate(fps: float) -> Fraction:
    near = min(_RATES, key=lambda r: abs(float(r) - fps))
    return near if abs(float(near) - fps) < 0.02 else Fraction(max(1, round(fps)))


def _sub(parent: ET.Element, tag: str, value=None, **attrs) -> ET.Element:
    e = ET.SubElement(parent, tag, attrs)
    if value is not None:
        e.text = str(value)
    return e


def _add_rate(parent: ET.Element, rate: Fraction) -> None:
    r = _sub(parent, "rate")
    _sub(r, "timebase", round(rate))
    _sub(r, "ntsc", "FALSE" if rate.denominator == 1 else "TRUE")


def build(name: str, clips: list[dict]) -> tuple[str, float]:
    """The XML and its length in seconds. A clip: path, start, end (seconds, end None = to the
    end) and what probe() found."""
    videos = [c for c in clips if c["fps"]]
    first = videos[0] if videos else None
    rate = _rate(first["fps"]) if first else Fraction(30)
    size = (1920, 1080)
    if first:
        size = (int(first["width"]), int(first["height"]))
        size = size[::-1] if int(first["turn"]) % 180 == 90 else size
    stereo = all(c["channels"] >= 2 for c in clips if c["channels"])  # one kind for all: Premiere's importer trips over a mix
    root = ET.Element("xmeml", version="4")
    seq = _sub(root, "sequence", id="sequence-1")
    _sub(seq, "name", name)
    length = _sub(seq, "duration")
    _add_rate(seq, rate)
    tc = _sub(seq, "timecode")
    _add_rate(tc, rate)
    for tag, v in (("string", "00:00:00:00"), ("frame", 0), ("displayformat", "NDF")):
        _sub(tc, tag, v)
    media = _sub(seq, "media")
    video, audio = _sub(media, "video"), _sub(media, "audio")
    sc = _sub(_sub(video, "format"), "samplecharacteristics")
    _add_rate(sc, rate)
    for tag, v in (("width", size[0]), ("height", size[1]), ("anamorphic", "FALSE"), ("pixelaspectratio", "square"),
                   ("fielddominance", "none")):
        _sub(sc, tag, v)
    v1 = _sub(video, "track")
    _sub(audio, "numOutputChannels", 2)
    sc = _sub(_sub(audio, "format"), "samplecharacteristics")
    _sub(sc, "depth", 16)
    _sub(sc, "samplerate", 48000)
    tracks: dict[int, ET.Element] = {}
    for k in range(1, 5 if any(not c["fps"] for c in clips) else 3):
        extra = {"currentExplodedTrackIndex": str((k - 1) % 2), "totalExplodedTrackCount": "2", "premiereTrackType": "Stereo"} if stereo else {}
        tracks[k] = _sub(audio, "track", **extra)
    files: dict[str, str] = {}
    at = {"video": 0, "sound": 0}
    count: dict[int, int] = {}  # clips on each track so far (0 = V1)
    n = 0

    def add_file(item: ET.Element, c: dict) -> str:
        key = str(c["path"]).lower()
        known = key in files
        fid = files.setdefault(key, f"file-{len(files) + 1}")
        f = _sub(item, "file", id=fid)
        if known:
            return fid
        own = _rate(c["fps"]) if c["fps"] else rate
        _sub(f, "name", c["path"].name)
        _sub(f, "pathurl", "file://localhost/" + quote(c["path"].as_posix().lstrip("/")))
        _add_rate(f, own)
        _sub(f, "duration", int(c["seconds"] * own))
        m = _sub(f, "media")
        if c["fps"]:
            s = _sub(_sub(m, "video"), "samplecharacteristics")
            _add_rate(s, own)
            _sub(s, "width", int(c["width"]))
            _sub(s, "height", int(c["height"]))
        if c["channels"]:
            a = _sub(m, "audio")
            s = _sub(a, "samplecharacteristics")
            _sub(s, "depth", 16)
            _sub(s, "samplerate", int(c["hz"]) or 48000)
            _sub(a, "channelcount", int(c["channels"]))
        return fid

    for c in clips:
        whole = int(c["seconds"] * rate)
        a = min(round(Fraction(str(c["start"])) * rate), whole)
        b = whole if c["end"] is None else min(round(Fraction(str(c["end"])) * rate), whole)
        if b <= a:
            raise FileToolError(f"{c['path'].name} is {c['seconds']:.1f} s long: nothing between {c['start']} and {c['end']}")
        lane = "video" if c["fps"] else "sound"
        start, at[lane] = at[lane], at[lane] + b - a
        base = 1 if c["fps"] else 3
        places = ([(0, "video", 1)] if c["fps"] else []) + [(base + ch, "audio", ch + 1) for ch in range(min(2, int(c["channels"])))]
        links = []
        for track, kind, _ in places:
            n += 1
            count[track] = count.get(track, 0) + 1
            links.append((f"clipitem-{n}", kind, track or 1, count[track]))
        for (track, kind, source), (cid, *_rest) in zip(places, links):
            extra = {"premiereChannelType": "stereo"} if stereo and kind == "audio" else {}
            item = _sub(v1 if track == 0 else tracks[track], "clipitem", id=cid, **extra)
            _sub(item, "name", c["path"].name)
            _sub(item, "enabled", "TRUE")
            _sub(item, "duration", whole)
            _add_rate(item, rate)
            for tag, v in (("start", start), ("end", start + b - a), ("in", a), ("out", b)):
                _sub(item, tag, v)
            add_file(item, c)
            st = _sub(item, "sourcetrack")
            _sub(st, "mediatype", kind)
            _sub(st, "trackindex", source)
            for lid, lkind, ltrack, lclip in links if len(links) > 1 else []:
                ln = _sub(item, "link")
                for tag, v in (("linkclipref", lid), ("mediatype", lkind), ("trackindex", ltrack), ("clipindex", lclip)):
                    _sub(ln, tag, v)
                if lkind == "audio":
                    _sub(ln, "groupindex", 1)
    for k, t in tracks.items():
        _sub(t, "outputchannelindex", (k - 1) % 2 + 1)
    total = max(at.values())
    length.text = str(total)
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(root, encoding="unicode") + "\n", float(total / rate)


def run(line: str) -> str:
    """Do one premiere.timeline line. Returns what was made and how to import it; raises FileToolError."""
    m = VERB.match(line)
    args = [_unescape(a) for a in _ARG.findall(m.group(1))] if m else []
    if len(args) < 2 or _ARG.sub("", m.group(1)).strip():
        raise FileToolError('premiere.timeline needs the new .xml, then the clips, each in quotes: "Videos\\\\Trip.xml" '
                            '"Videos\\\\a.mp4 | 2.5 | 10" "Videos\\\\b.mp4"')
    if len(args) > MAX_CLIPS + 1:
        raise FileToolError(f"too many clips: at most {MAX_CLIPS}")
    clips = []
    for raw in args[1:]:
        path, *times = [x.strip() for x in raw.split("|")]
        if len(times) > 2:
            raise FileToolError(f"{raw}: write file | from | to")
        span = [_seconds(t) if t else None for t in times] + [None, None]
        clips.append({"path": _old_file(path, *VIDEO, *SOUND), "start": span[0] or 0, "end": span[1]})
    for c, info in zip(clips, probe([c["path"] for c in clips]), strict=True):
        c.update(info)
        c["fps"] = c["fps"] if c["path"].suffix.lower() in VIDEO else 0  # a cover picture is not a video
        if not c["seconds"] or not (c["fps"] and c["width"] or c["channels"]):
            raise FileToolError(f"Windows cannot read the length of {c['path'].name}")
    # Checked last, so a mistake above leaves nothing behind.
    text, seconds = build(Path(args[0].replace("\\", "/")).stem, clips)
    dst = _new_file(args[0], ".xml")
    dst.write_text(text, encoding="utf-8")
    _ours.add(str(dst).lower())
    rates = {_rate(c["fps"]) for c in clips if c["fps"]}
    mixed = " The clips have different frame rates: check the cuts." if len(rates) > 1 else ""
    return (f"wrote {_short(dst)}: {len(clips)} clip(s), {seconds:.1f} s.{mixed} Import it in Premiere with a project open: ctrl+i, alt+n, "
            f'type "{dst}", click @"Open"; then double the sequence "{dst.stem}" in Project (shift+1)')
