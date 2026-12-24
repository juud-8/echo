"""Projects: work that takes many steps, done in stages, checked, and kept across restarts.

"Start a project: a 1,500 word guide to home batteries, with a table as a CSV."
The results are files in Documents\\Echo Projects\\<name>. What Echo knows about
the project (the stages, the files it wrote, every version of them) is in a
folder of its own, that the planner cannot write to.

Whoever hears a request about a project (the brain for a spoken one, the bridge
for a typed one) only puts it in the inbox. The bridge (bridge/project_jobs.py)
and the program that does the work (project_work.py) write the project, never
at the same time: the bridge leaves it alone while the program runs.
"""

from __future__ import annotations

import csv
import fnmatch
import hashlib
import io
import itertools
import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .activity import clean

MOST = 40  # projects
STAGES = 12
BUDGET = 1.0  # dollars before Echo asks to go on
MAX_FILE = 200_000  # characters in one text file
KEEP_FILES, KEEP_BYTES = 500, 200_000_000  # what one version holds at most
_COUNT = itertools.count()
STATES = ("waiting", "working", "screen", "stopped", "failed", "done")
# What the planner may write itself. No scripts, no programs.
TEXT = (".md", ".txt", ".csv", ".tsv", ".json", ".html", ".htm", ".xml", ".yaml", ".yml", ".srt", ".vtt", ".ics", ".svg", ".css", ".tex")


class ProjectError(Exception):
    """Its text is for the planner."""


@dataclass
class Stage:
    do: str
    where: str = "background"  # or "screen"
    checks: list[dict] = field(default_factory=list)
    done: bool = False
    tries: int = 0
    did: list[str] = field(default_factory=list)  # lines that changed something, so nothing is done twice
    result: str = ""
    own: bool = False  # written after files were read, not from the user's words: it never goes to the screen


@dataclass
class Project:
    text: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    name: str = ""
    made: float = field(default_factory=time.time)
    state: str = "waiting"
    said: str = ""  # how the last run ended
    change: str = ""  # what the user wants different now
    asked: list[str] = field(default_factory=list)  # earlier changes: their words count as the user's
    stages: list[Stage] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    wrote: dict[str, str] = field(default_factory=dict)  # file: what it was when Echo last wrote it
    versions: list[dict] = field(default_factory=list)
    reviewed: bool = False
    usd: float = 0.0
    budget: float = BUDGET
    restarts: int = 0
    denied: list[str] = field(default_factory=list)  # what the user said no to: it stands
    outside: dict = field(default_factory=dict)  # orders found in a file or an answer, and what the user said about them

    @property
    def at(self) -> int:
        """The stage it is on, from 0; len(stages) when all are done."""
        return next((i for i, s in enumerate(self.stages) if not s.done), len(self.stages))

    @property
    def words(self) -> str:
        return "\n".join([self.text, *self.asked, self.change])


# --- the files ------------------------------------------------------------------------
def folder() -> Path | None:
    """Nothing is kept unless Echo says where."""
    d = os.environ.get("ECHO_PROJECTS_DIR", "").strip()
    return Path(d) if d else None


def _replace(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_bytes(data)
    for left in range(20, -1, -1):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # somebody reads it right now
            if not left:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def save(p: Project, d: Path) -> None:
    _replace(d / p.id / "project.json", json.dumps(asdict(p), ensure_ascii=False, indent=1).encode("utf-8"))


def load(pid: str, d: Path) -> Project | None:
    if not re.fullmatch(r"[0-9a-f]{10}", pid):
        return None
    try:
        raw = json.loads((d / pid / "project.json").read_text(encoding="utf-8"))
        known = {f.name for f in fields(Project)}
        raw = {k: v for k, v in raw.items() if k in known}
        stage = {f.name for f in fields(Stage)}
        raw["stages"] = [Stage(**{k: v for k, v in s.items() if k in stage}) for s in raw.get("stages", [])]
        p = Project(**raw)
        return p if p.id == pid and p.state in STATES else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def every(d: Path) -> list[Project]:
    """Newest first. One that cannot be read is left alone and out."""
    try:
        found = [p for x in d.iterdir() if x.is_dir() and (p := load(x.name, d)) is not None]
    except OSError:
        return []
    return sorted(found, key=lambda p: -p.made)


def place(p: Project) -> Path:
    """The folder with the results."""
    from .live import files  # slow to load, and the bridge needs it for little

    return Path(os.environ.get("ECHO_PROJECTS_OUT") or files.resolve("Documents\\Echo Projects")) / (p.name or p.id)


def named(want: str, d: Path) -> str:
    """A folder name that is free."""
    want = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", want)
    want = " ".join(want.split())[:50].strip(" .") or "Project"
    if re.fullmatch(r"(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", want, re.I):
        want = f"Project {want}"
    taken = {q.name.lower() for q in every(d)}
    for n in range(1, 1000):
        name = want if n == 1 else f"{want} {n}"
        if name.lower() not in taken and not place(Project("", name=name)).exists():
            return name
    raise ProjectError("no free name")


def inside(p: Project, raw: str, *, text: bool = False) -> tuple[str, Path]:
    """("chapters/one.md", its path) for a file in the project's own folder."""
    s = str(raw).strip().replace("\\", "/")
    parts = s.split("/")
    if not s or len(s) > 150 or any(not x.strip(". ") or x.startswith(".") or x != x.strip() or re.search(r'[:*?"<>|\x00-\x1f]', x) for x in parts):
        raise ProjectError(f"not a file name in this project: {raw[:80]} (write it like guide.md or tables/prices.csv)")
    if text and not s.lower().endswith(TEXT):
        raise ProjectError(f"can only write text files here ({', '.join(TEXT)}), not {parts[-1][:60]}")
    root = place(p)
    path = root.joinpath(*parts)
    if not Path(os.path.realpath(path)).is_relative_to(os.path.realpath(root)):
        raise ProjectError(f"that is not in this project: {raw[:80]}")
    return "/".join(parts), path


def listing(p: Project) -> list[tuple[str, Path]]:
    root = place(p)
    out = []
    for path in sorted(root.rglob("*")) if root.is_dir() else ():
        rel = path.relative_to(root)
        if path.is_file() and not path.is_symlink() and not any(x.startswith(".") for x in rel.parts) and path.name.lower() != "desktop.ini":
            out.append((rel.as_posix(), path))
            if len(out) >= KEEP_FILES:
                break
    return out


def digest(path: Path) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except OSError:
        return ""


def read_text(path: Path) -> str:
    """As the user wrote it, whatever Windows made of it."""
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        if b"\0" in data[:4000]:
            raise ProjectError(f"{path.name} is not a text file") from None
        return data.decode("cp1252", "replace")


def write_text(p: Project, d: Path, rel: str, path: Path, text: str, seen: str) -> None:
    """`seen`: what the file was when the planner last read or wrote it. The user's own work is never lost:
    Echo replaces only what it wrote, and keeps a version first when the user changed that."""
    if len(text) > MAX_FILE:
        raise ProjectError(f"too long for one file ({len(text)} characters)")
    if path.exists():
        now = digest(path)
        if rel not in p.wrote:
            raise ProjectError(f"{rel} is the user's own file: read it if you need it, and write yours under another name")
        if now != p.wrote[rel]:
            if seen != now:
                raise ProjectError(f"the user changed {rel} since you wrote it. Read it first (work.read), and keep what they changed")
            keep(p, d, f"your own changes to {rel}")
            if p.versions[-1]["files"].get(rel) != now:
                raise ProjectError(f"{rel} is too big to keep the user's version of it: write yours under another name")
    text = text.replace("\r\n", "\n")
    # Excel reads a CSV without this mark as ANSI and breaks every accent.
    data = text.encode("utf-8-sig" if path.suffix.lower() in (".csv", ".tsv") else "utf-8")
    p.wrote[rel] = hashlib.sha256(data).hexdigest()  # first: a crash in between must not make it look like the user's
    save(p, d)
    _replace(path, data)


# --- versions -------------------------------------------------------------------------
def keep(p: Project, d: Path, why: str) -> int:
    """The project's files as they are now, as a version. Its number."""
    store, now, left = d / p.id / "kept", {}, KEEP_BYTES
    for rel, path in listing(p):
        try:
            size = path.stat().st_size
            if size > left:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        left -= size
        sha = hashlib.sha256(data).hexdigest()
        if not (store / sha).exists():
            _replace(store / sha, data)
        now[rel] = sha
    if p.versions and p.versions[-1]["files"] == now:
        return p.versions[-1]["n"]
    n = p.versions[-1]["n"] + 1 if p.versions else 1
    p.versions.append({"n": n, "t": time.time(), "why": why[:120], "files": now})
    save(p, d)
    return n


def go_back(p: Project, d: Path, n: int) -> str:
    """Echo's files as they were in version `n`. What is there now is a version too, so this can be taken back."""
    then = next((v for v in p.versions if v["n"] == n), None)
    if then is None:
        have = f"I have {p.versions[0]['n']} to {p.versions[-1]['n']}" if p.versions else "there is none yet"
        return f"“{p.name}” has no version {n}: {have}."
    store, was = d / p.id / "kept", {r: s for r, s in then["files"].items() if r in p.wrote}
    if missing := [r for r, s in was.items() if not (store / s).is_file()]:
        return f"I can't go back to version {n}: my copy of {missing[0]} is gone."
    keep(p, d, f"before going back to version {n}")
    last = p.versions[-1]["files"]
    for rel, sha in was.items():
        path = inside(p, rel)[1]
        if path.exists() and digest(path) not in (sha, last.get(rel)):
            return f"I can't go back to version {n}: {rel} is too big for me to keep as it is now. Move it away first."
    for rel, sha in was.items():
        path = inside(p, rel)[1]
        if digest(path) != sha:
            _replace(path, (store / sha).read_bytes())
        p.wrote[rel] = sha
    for rel in [r for r in p.wrote if r not in was]:
        path = inside(p, rel)[1]
        if path.is_file() and last.get(rel) == digest(path):  # only what the version just made still has
            path.unlink()
    save(p, d)
    keep(p, d, f"version {n} again")
    return f"“{p.name}” is as it was in version {n}. Your files from before that are version {p.versions[-1]['n'] - 1}."


# --- checks: "done" is decided here, not by the model that did the work -------------------
_LEFT = re.compile(r"lorem ipsum|\bTBD\b|\bTODO:|\[(?:insert|placeholder|your text|add (?:text|content|details))\b[^\]\n]{0,60}\]|<(?:insert|placeholder)[^>\n]{0,60}>", re.I)


def _whole(x: object) -> bool:
    return type(x) is int and 0 <= x <= 10_000_000


def broken(check: object) -> str:
    """Why this is not a check, for the planner that wrote it, or ""."""
    if not isinstance(check, dict):
        return "a check is an object"
    kind = check.get("check")
    if kind not in ("exists", "words", "contains", "lacks", "rows", "files", "json"):
        return f"unknown check {str(kind)[:40]!r}"
    if kind == "files":
        if not isinstance(check.get("pattern"), str) or not check["pattern"] or not _whole(check.get("min")):
            return 'files needs "pattern" and "min"'
        return ""
    if not isinstance(check.get("file"), str):
        return f'{kind} needs "file"'
    try:
        inside(Project("", name="x"), check["file"])
    except ProjectError as e:
        return str(e)
    if kind in ("words", "rows"):
        ends = [check[k] for k in ("min", "max") if k in check]
        if not ends or not all(map(_whole, ends)) or ends != sorted(ends):
            return f'{kind} needs "min" or "max" as whole numbers'
        if kind == "rows" and not (isinstance(check.get("columns", []), list) and all(isinstance(c, str) for c in check.get("columns", []))):
            return 'rows takes "columns" as a list of names'
    if kind in ("contains", "lacks"):
        text = check.get("text")
        if not isinstance(text, list) or not text or not all(isinstance(t, str) and t.strip() for t in text):
            return f'{kind} needs "text": a list of phrases'
    return ""


def _flat(text: str) -> str:
    return " ".join(re.sub(r"[*_`#]", "", text).split()).lower()


def _range(what: str, n: int, check: dict) -> str:
    if n < check.get("min", 0):
        return f"{what}: {n}, and it must be at least {check['min']}"
    if "max" in check and n > check["max"]:
        return f"{what}: {n}, and it must be at most {check['max']}"
    return ""


def problem(p: Project, check: dict) -> str:
    """What is wrong, for the planner, or "" when the check passes."""
    if why := broken(check):
        return why
    kind = check["check"]
    if kind == "files":
        n = sum(fnmatch.fnmatch(rel.lower(), check["pattern"].lower().replace("\\", "/")) for rel, _ in listing(p))
        return _range(f"files like {check['pattern']}", n, check)
    rel, path = inside(p, check["file"])
    if not path.is_file():
        return f"{rel} is not there"
    if not path.stat().st_size:
        return f"{rel} is empty"
    if kind == "exists":
        return ""
    try:
        text = read_text(path)
    except (ProjectError, UnicodeError, OSError) as e:
        return f"{rel} can't be read: {e}"
    if kind == "words":
        return _range(f"words in {rel}", len(re.findall(r"\w[\w'’.,-]*", text)), check)
    if kind == "json":
        try:
            json.loads(text)
        except ValueError as e:
            return f"{rel} is not valid JSON: {e}"
        return ""
    if kind == "rows":
        try:
            rows = [r for r in csv.reader(io.StringIO(text), delimiter="\t" if rel.lower().endswith(".tsv") else ",", strict=True) if any(c.strip() for c in r)]
        except csv.Error as e:
            return f"{rel} is not a valid table: {e}"
        if odd := next((i for i, r in enumerate(rows, 1) if len(r) != len(rows[0])), 0):
            return f"{rel}: line {odd} has {len(rows[odd - 1])} columns and the first line has {len(rows[0])} (put a value with a comma in quotes)"
        have = {_flat(c) for c in rows[0]} if rows else set()
        if gone := [c for c in check.get("columns", []) if _flat(c) not in have]:
            return f"{rel} has no column {', '.join(gone)[:120]}"
        return _range(f"rows in {rel} (without the first line)", max(0, len(rows) - 1), check)
    flat = _flat(text)
    if kind == "contains":
        gone = [t for t in check["text"] if _flat(t) not in flat]
        return f"{rel} does not have: {'; '.join(gone)[:300]}" if gone else ""
    there = [t for t in check["text"] if _flat(t) in flat]
    return f"{rel} still has: {'; '.join(there)[:300]}" if there else ""


def problems(p: Project, checks: list[dict]) -> list[str]:
    """Every failed check, and Echo's own: nothing half-finished in a file it wrote."""
    out = [w for c in checks if (w := problem(p, c))]
    for rel, path in listing(p):
        if rel in p.wrote and rel.lower().endswith(TEXT):
            try:
                left = _LEFT.search(read_text(path))
            except (ProjectError, UnicodeError, OSError):
                continue
            if left and left[0].lower() not in p.words.lower():
                out.append(f"{rel} still has a placeholder: {left[0][:60]}")
    return list(dict.fromkeys(out))


# --- what the user says ---------------------------------------------------------------
_PLEASE = r"^\s*(?:(?:hey|hi|ok|okay)[ ,]+)?(?:echo[ ,]+)?(?:(?:can|could|would) you )?(?:please )?"
_START = re.compile(_PLEASE + r"(?:(?:start|begin) (?:a |an |the )?(?:new |big )*project(?:\s*[:,-]\s*|\s+to\s+(?=\S))"
                    r"|(?:new|make (?:a|this a)|create a)(?: new)? project\s*:\s*"
                    r"|(?:work on|do) (?:this|it|the following) (?:in the background|as a project)\s*[:,-]\s*)(?P<what>\S.*)$", re.I | re.S)
_WHICH = r"(?:my|the|that|this) (?:(?P<name>\S.{0,58}?) )?project"
_HOW = re.compile(_PLEASE + rf"(?:how(?:'s| is| are| did)|what(?:'s| is) (?:the )?(?:status|progress) (?:of|on|with)|how far (?:along )?(?:is|are you (?:with|on))) {_WHICH}s?"
                  r"(?: (?:going|doing|coming along|coming on|getting on|go|looking))?\s*[?.!]*$", re.I)
_STOP = re.compile(_PLEASE + rf"(?:stop|pause|halt) (?:working on )?{_WHICH}\s*[.!]*$", re.I)
_GO = re.compile(_PLEASE + rf"(?:(?:go on|carry on|continue) (?:with|working on) |(?:continue|resume|restart) ){_WHICH}\s*[.!]*$", re.I)
_BACK = re.compile(_PLEASE + rf"(?:go|change|put|set) (?:{_WHICH} )?back to version (?P<n>\d{{1,4}})(?: (?:of|in|for|on) (?:my|the|that|this) (?:(?P<name2>\S.{{0,58}}?) )?project)?\s*[.!]*$", re.I)
_DOING = r"(?:make|change|add|remove|shorten|lengthen|rewrite|replace|fix|update|translate|drop|cut|move|rename|include|use|write|turn|split|merge|put|correct)"
_CHANGE = re.compile(_PLEASE + rf"(?:in|for|on|to) {_WHICH}(?:\s*[,:-]\s*|\s+(?={_DOING}\b))(?P<what>\S.*)$", re.I | re.S)


def find(name: str | None, d: Path) -> list[Project]:
    """The one meant: the newest without a name, else those whose name or request has these words."""
    have = every(d)
    if not name:
        return have[:1]
    want = [w for w in re.findall(r"\w+", name.lower()) if w not in ("the", "a", "an", "last", "latest", "current", "new")]
    if not want:
        return have[:1]
    if same := [p for p in have if p.name.lower() == name.lower().strip()]:
        return same[:1]
    for where in (lambda p: p.name, lambda p: f"{p.name} {p.text}"):
        if hit := [p for p in have if set(want) <= set(re.findall(r"\w+", where(p).lower()))]:
            return hit
    return []


def status(p: Project) -> str:
    n, total = p.at, len(p.stages)
    now = f"stage {n + 1} of {total}: {_short(p.stages[n].do)}" if n < total else ""
    if p.state == "working":
        return f"I'm on {now}" if now else "I'm checking the result" if total else "I'm planning it"
    if p.state == "waiting":
        return f"next is {now}" if now else "it starts in a moment"
    if p.state == "screen":
        return f"{now or 'a stage'} needs the screen. Tap Do it now under Projects when you're not using the PC"
    if p.state == "stopped":
        return f"it is stopped{f' at {now}' if now else ''}. Say “go on with my project” to continue"
    if p.state == "failed":
        return f"it is stuck{f' at {now}' if now else ''}: {p.said}"
    return p.said or "it is done"


def _short(text: str, n: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def title(p: Project) -> str:
    return p.name or _short(p.text, 50)


def post(d: Path, **what) -> None:
    """For the bridge, which reads these in the order they came."""
    # Windows' clock stands still for up to 16 ms: the count keeps two in a row in order.
    _replace(d / "inbox" / f"{time.time_ns():020d}-{next(_COUNT):06d}-{uuid.uuid4().hex[:6]}.json", json.dumps(what, ensure_ascii=False).encode("utf-8"))


def take(text: str, d: Path | None = None) -> str | None:
    """What to answer when this is about a project, else None. Typed and spoken requests both come here."""
    d = d or folder()
    if d is None or not text or len(text) > 8000:
        return None
    if m := _START.match(text):
        what = m["what"].strip()
        if len(re.findall(r"\w+", what)) < 3:
            return "Tell me a bit more: what should the project make?"
        if clean(what, 10_000) != " ".join(what.split()):
            return "I didn't start it: there is a password or a number like a card's in it. Say it again without that."
        if len(every(d)) >= MOST:
            return f"You have {MOST} projects. Remove one under Projects first."
        post(d, do="start", text=what)
        return "Started. I'll work on it in the background and you can go on with what you're doing. Ask “how is my project going?” any time."
    for kind, rx in (("how", _HOW), ("stop", _STOP), ("go", _GO), ("back", _BACK), ("change", _CHANGE)):
        if not (m := rx.match(text)):
            continue
        if any(p.state == "screen" and p.at < len(p.stages) and p.stages[p.at].do.strip() == text.strip() for p in every(d)):
            return None  # not the user talking: a stage that Echo does on the screen now
        said = m.groupdict()
        name = said.get("name") or said.get("name2")
        hit = find(name, d)
        if not hit:
            return None  # "my Unity project" is not one of ours
        if len(hit) > 1:
            return "Which one? " + ", ".join(f"“{title(p)}”" for p in hit[:4])
        p = hit[0]
        if kind == "how":
            return f"“{title(p)}”: {status(p).rstrip('.')}."
        if kind == "stop":
            if p.state not in ("working", "waiting", "screen"):
                return f"“{title(p)}” isn't running."
            post(d, do="stop", id=p.id)
            return f"Stopping “{title(p)}”. What is finished stays."
        if kind == "go":
            if p.state in ("working", "waiting"):
                return f"I'm already on it: {status(p)}."
            if p.state == "done":
                return f"“{title(p)}” is done. Say what to change, like “in my project, make the introduction shorter”."
            post(d, do="go", id=p.id)
            return f"Going on with “{title(p)}”."
        if kind == "back":
            if not any(v["n"] == int(m["n"]) for v in p.versions):
                return go_back(p, d, int(m["n"]))  # it only says why not
            if p.state in ("working", "waiting"):
                return f"I'm still working on “{title(p)}”. Stop it first, or ask again when it's done."
            post(d, do="back", id=p.id, n=int(m["n"]))
            return f"Putting “{title(p)}” back to version {m['n']}. What you have now is kept as a version too."
        post(d, do="change", id=p.id, text=m["what"].strip())
        return f"I'll change that in “{title(p)}”" + (" as soon as the work that runs now is done." if p.state in ("working", "waiting") else ".")
    return None
