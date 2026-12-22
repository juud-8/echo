"""Echo's safe file tool: folders and files without clicking.

The planner writes lines like

    file.mkdir "Desktop\\Echo Test"
    file.write "Documents\\Trip\\list.txt" "milk\\neggs"
    file.copy "Downloads\\photo.png" "Pictures"
    file.move "Desktop\\notes.txt" "Documents\\Notes"
    file.rename "Desktop\\a.txt" "b.txt"
    file.list "Downloads"

Everything stays inside the user's own folders (Desktop, Documents, Downloads,
Pictures, Music, Videos, the rest of the user profile except AppData). Nothing
is ever deleted or overwritten: a name that exists already is an error, and the
planner picks another name or asks. Plain Python file calls, no shell.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

VERB = re.compile(r"^\s*file\.(mkdir|write|copy|move|rename|list)\b\s*(.*)$", re.I)
_ARG = re.compile(r'"((?:[^"\\]|\\.)*)"')
MAX_WRITE = 200_000
MAX_LIST = 60

# Windows known folders (they may live in OneDrive).
_KNOWN = {
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}


class FileToolError(Exception):
    pass


def _known_folder(name: str) -> Path:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    if sys.platform == "win32":
        try:
            import ctypes
            import uuid
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

            u = uuid.UUID(_KNOWN[name])
            g = GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
                out = Path(p.value)
                ctypes.windll.ole32.CoTaskMemFree(p)
                return out
        except Exception:  # noqa: BLE001 - fall back to the usual place
            pass
    return home / name.capitalize()


def roots() -> list[Path]:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    return [home] + [_known_folder(n) for n in _KNOWN]


def resolve(raw: str) -> Path:
    """A user path ("Desktop\\X", "%USERPROFILE%\\Documents\\Y", "C:\\Users\\me\\Z") inside the
    user's folders, or FileToolError."""
    s = re.sub(r"\\+", r"\\", os.path.expandvars(raw.strip().strip('"').replace("/", "\\")))
    if not s:
        raise FileToolError("empty path")
    first, _, rest = s.partition("\\")
    if first.lower() in _KNOWN:
        p = _known_folder(first.lower()) / rest if rest else _known_folder(first.lower())
    elif first.lower() in ("~", "home") or (not os.path.isabs(s) and not re.match(r"^[a-z]:", s, re.I)):
        home = Path(os.environ.get("USERPROFILE") or Path.home())
        p = home / (rest if first.lower() in ("~", "home") else s)
    else:
        p = Path(s)
    p = Path(os.path.abspath(p))
    _check_allowed(raw, p, os.path.abspath)
    # Where it really leads: "Start Menu" in the user's folder is a link into AppData.
    _check_allowed(raw, Path(os.path.realpath(p)), os.path.realpath)
    return p


def _check_allowed(raw: str, p: Path, real) -> None:
    for r in roots():
        try:
            rel = p.relative_to(Path(real(r)))
        except ValueError:
            continue
        parts = [x.lower() for x in rel.parts]
        if parts and parts[0] in ("appdata", "ntuser.dat") or any(x.startswith(".") for x in parts):
            raise FileToolError(f"not allowed: {raw} (app data and hidden folders are off limits)")
        return
    raise FileToolError(f"not allowed: {raw} (only your own folders: Desktop, Documents, Downloads, Pictures, Music, Videos)")


def _unescape(t: str) -> str:
    plain = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}
    return re.sub(r"\\(.)", lambda m: plain.get(m[1], m[0]), t)


# Files that run something: Echo does not make them, nor turn another file into one.
_RUNS = (".exe", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".hta", ".com", ".pif", ".lnk", ".url", ".scf",
         ".reg", ".msi", ".scr", ".dll")


def _short(p: Path) -> str:
    for name in _KNOWN:
        r = _known_folder(name)
        try:
            return str(Path(name.capitalize()) / p.relative_to(r))
        except ValueError:
            continue
    return str(p)


def run(line: str) -> str:
    """Do one file.* line. Returns what happened (the planner reads it); raises FileToolError."""
    m = VERB.match(line)
    if not m:
        raise FileToolError("not a file line")
    verb, rest = m.group(1).lower(), m.group(2)
    args = [a for a in _ARG.findall(rest)]
    need = {"mkdir": 1, "list": 1, "write": 2, "copy": 2, "move": 2, "rename": 2}[verb]
    if len(args) < need:
        raise FileToolError(f"file.{verb} needs {need} quoted argument(s)")
    if verb == "mkdir":
        p = resolve(args[0])
        if p.exists():
            return f"already there: {_short(p)}" if p.is_dir() else _fail(f"a file has that name: {_short(p)}")
        p.mkdir(parents=True)
        return f"made folder {_short(p)}"
    if verb == "list":
        p = resolve(args[0])
        if not p.is_dir():
            raise FileToolError(f"no such folder: {_short(p)}")
        items = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        items = [x for x in items if not x.name.startswith(".") and x.name.lower() != "desktop.ini"]
        names = [x.name + ("\\" if x.is_dir() else "") for x in items[:MAX_LIST]]
        more = f" (+{len(items) - MAX_LIST} more)" if len(items) > MAX_LIST else ""
        return f"{_short(p)} has {len(items)} item(s): " + (", ".join(names) or "(empty)") + more
    if verb == "write":
        p = resolve(args[0])
        text = _unescape(args[1])
        if len(text) > MAX_WRITE:
            raise FileToolError("text too long")
        if p.exists():
            raise FileToolError(f"already exists, not overwritten: {_short(p)}")
        if p.suffix.lower() in _RUNS:
            raise FileToolError(f"won't make a {p.suffix} file")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return f"wrote {_short(p)} ({len(text)} characters)"
    src = resolve(args[0])
    if not src.exists():
        raise FileToolError(f"not found: {_short(src)}")
    if verb == "rename":
        new = args[1].strip()
        if not new.strip(". ") or re.search(r'[\\/:*?"<>|]', new):
            raise FileToolError("rename takes a plain new name")
        dst = src.with_name(new)
    else:
        dst = resolve(args[1])
        if dst.is_dir():
            dst = dst / src.name
    if dst.exists() and not (verb == "rename" and dst.name.lower() == src.name.lower() and dst.name != src.name):
        raise FileToolError(f"already exists, not overwritten: {_short(dst)}")
    if verb != "copy" and any(r == src or src in r.parents for r in (Path(os.path.abspath(r)) for r in roots())):
        raise FileToolError("won't move or rename a main user folder")
    if src.is_dir() and src in dst.parents:
        raise FileToolError("can't put a folder inside itself")
    if src.is_file() and dst.suffix.lower() in _RUNS and dst.suffix.lower() != src.suffix.lower():
        raise FileToolError(f"won't make a {dst.suffix} file")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if verb == "copy":
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, dst)
        return f"copied {_short(src)} to {_short(dst)}"
    shutil.move(str(src), str(dst))
    return f"{'renamed' if verb == 'rename' else 'moved'} {_short(src)} to {_short(dst)}"


def _fail(msg: str):
    raise FileToolError(msg)
