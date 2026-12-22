"""Echo: Kokoro-82M speech on ONNX Runtime, without a GPL dependency.

The `kokoro-onnx` package needs phonemizer and espeak-ng, and Piper is GPL too, so
this module runs the model file itself. Pronunciation comes from the two American
English word lists in the `misaki` package (Apache-2.0). Only its data files are
read: its code would need spaCy. A word in neither list is taken apart (note+pad),
spelled (URL) or read by simple letter rules, so a reply is never refused.
"""

from __future__ import annotations

import importlib.util
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

RATE = 24_000
MAX_PHONEMES = 500  # the model takes 510 with its padding
PAUSE_S = 0.18  # between the pieces of a long text

# The model's own symbols (Kokoro v1.0 config.json).
_VOCAB = {
    ";": 1, ":": 2, ",": 3, ".": 4, "!": 5, "?": 6, "—": 9, "…": 10, '"': 11, "(": 12, ")": 13, "“": 14, "”": 15,
    " ": 16, "ʣ": 18, "ʥ": 19, "ʦ": 20, "ʨ": 21, "ᵝ": 22, "A": 24, "I": 25, "O": 31, "Q": 33, "S": 35, "T": 36,
    "W": 39, "Y": 41, "ᵊ": 42, "a": 43, "b": 44, "c": 45, "d": 46, "e": 47, "f": 48, "h": 50, "i": 51, "j": 52,
    "k": 53, "l": 54, "m": 55, "n": 56, "o": 57, "p": 58, "q": 59, "r": 60, "s": 61, "t": 62, "u": 63, "v": 64,
    "w": 65, "x": 66, "y": 67, "z": 68, "ɑ": 69, "ɐ": 70, "ɒ": 71, "æ": 72, "β": 75, "ɔ": 76, "ɕ": 77, "ç": 78,
    "ɖ": 80, "ð": 81, "ʤ": 82, "ə": 83, "ɚ": 85, "ɛ": 86, "ɜ": 87, "ɟ": 90, "ɡ": 92, "ɥ": 99, "ɨ": 101, "ɪ": 102,
    "ʝ": 103, "ɯ": 110, "ɰ": 111, "ŋ": 112, "ɳ": 113, "ɲ": 114, "ɴ": 115, "ø": 116, "ɸ": 118, "θ": 119, "œ": 120,
    "ɹ": 123, "ɾ": 125, "ɻ": 126, "ʁ": 128, "ɽ": 129, "ʂ": 130, "ʃ": 131, "ʈ": 132, "ʧ": 133, "ʊ": 135, "ʋ": 136,
    "ʌ": 138, "ɣ": 139, "ɤ": 140, "χ": 142, "ʎ": 143, "ʒ": 147, "ʔ": 148, "ˈ": 156, "ˌ": 157, "ː": 158, "ʰ": 162,
    "ʲ": 164, "↓": 169, "→": 171, "↗": 172, "↘": 173, "ᵻ": 177,
}
_VOWELS = frozenset("AIOQWYaiuæɑɒɔəɛɜɪʊʌᵻ")
_PUNCT = frozenset(";:,.!?—…()“”")

# Names people hear from Echo that neither list has, written as words it has.
_SAID = {
    "gmail": "gee mail", "github": "git hub", "chatgpt": "chat G P T", "vscode": "V S code", "wifi": "why fie",
    "obs": "O B S", "whatsapp": "what's app", "excel": "ex cell", "onedrive": "one drive", "paypal": "pay pal",
    "tiktok": "tick tock", "ios": "I O S", "macos": "mac O S", "pdf": "P D F", "png": "P N G", "jpg": "jay peg",
    "jpeg": "jay peg", "exe": "E X E", "csv": "C S V", "docx": "doc X", "xlsx": "X L S X", "url": "U R L",
    "vs": "versus", "etc": "et cetera", "ok": "okay", "mr": "mister", "mrs": "missus", "dr": "doctor", "ctrl": "control",
    "esc": "escape", "excalidraw": "ex cali draw", "linkedin": "linked in", "huggingface": "hugging face",
    "localhost": "local host",
}
_SYMBOLS = {"%": " percent ", "&": " and ", "+": " plus ", "@": " at ", "=": " equals ", "#": " number ",
            "°": " degrees ", "\\": " ", "/": " ", "_": " ", "*": " ", "|": " ", "~": " ", "<": " ", ">": " "}

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
         "seventeen eighteen nineteen").split()
_TENS = "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()
_ORDINAL = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth", "nine": "ninth",
            "twelve": "twelfth"}


def number(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + (f" {_ONES[n % 10]}" if n % 10 else "")
    if n < 1000:
        return f"{_ONES[n // 100]} hundred" + (f" {number(n % 100)}" if n % 100 else "")
    for size, name in ((10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand")):
        if n >= size:
            return f"{number(n // size)} {name}" + (f" {number(n % size)}" if n % size else "")
    raise AssertionError(n)


def _digits(s: str) -> str:
    return " ".join(_ONES[int(c)] for c in s)


def _year(n: int) -> str:
    high, low = divmod(n, 100)
    if low == 0:
        return number(n) if high % 10 == 0 else f"{number(high)} hundred"
    if 2000 <= n < 2010:
        return number(n)
    return f"{number(high)} {'oh ' if low < 10 else ''}{number(low)}"


def _ordinal(n: int) -> str:
    *head, last = number(n).split()
    last = _ORDINAL.get(last) or (last[:-1] + "ieth" if last.endswith("y") else last + "th")
    return " ".join([*head, last])


def _plain(s: str) -> str:
    """A written number (1,234.50) in words."""
    whole, _, part = s.replace(",", "").partition(".")
    if len(whole) > 15 or (len(whole) > 1 and whole[0] == "0"):
        words = _digits(whole)  # a code or phone number
    else:
        words = number(int(whole or 0))
    return words + (f" point {_digits(part)}" if part else "")


def _money(m: re.Match) -> str:
    one, many, cent = {"$": ("dollar", "dollars", "cents"), "£": ("pound", "pounds", "pence"),
                       "€": ("euro", "euros", "cents")}[m[1]]
    whole, _, part = m[2].replace(",", "").partition(".")
    if len(part) not in (0, 2):
        return f" {_plain(m[2])} {many} "
    out = [] if int(whole) == 0 and int(part or 0) else [f"{_plain(whole)} {one if int(whole) == 1 else many}"]
    if int(part or 0):
        out.append(f"{number(int(part))} {cent}")
    return f" {' and '.join(out)} "


def _time(m: re.Match) -> str:
    hour, minute = int(m[1]), int(m[2])
    said = "o'clock" if minute == 0 and not m[3] else "" if minute == 0 else f"{'oh ' if minute < 10 else ''}{number(minute)}"
    half = " ".join(m[3].replace(".", "").upper()) if m[3] else ""
    return f" {number(hour)} {said} {half} "


_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"


def words(text: str) -> str:
    """Numbers, symbols and file names as words the dictionary can look up."""
    text = re.sub(r"https?://(?:www\.)?|\bwww\.", "", text)
    text = text.replace("’", "'").replace("‘", "'").replace("–", "—").replace("...", "…")
    text = re.sub(r"\bwi-fi\b", "wifi", text, flags=re.I)
    text = re.sub(r"\b\d+(?:\.\d+){2,}\b", lambda m: " dot ".join(map(_plain, m[0].split("."))), text)  # 192.168.1.1
    text = re.sub(r"(?<=\w)\.(?=[A-Za-z]{2,5}\b)", " dot ", text)  # report.docx, example.com
    text = re.sub(rf"([$£€])({_NUM})", _money, text)
    text = re.sub(r"\b([01]?\d|2[0-3]):([0-5]\d)(?:\s*([ap]\.?m\b\.?))?", _time, text, flags=re.I)
    text = re.sub(r"\b(\d{1,2})\s*([ap])\.?m\b\.?", lambda m: f"{number(int(m[1]))} {m[2].upper()} M", text, flags=re.I)
    text = re.sub(r"\b(\d{1,4})(?:st|nd|rd|th)\b", lambda m: _ordinal(int(m[1])), text)
    text = re.sub(r"\b(1[1-9]\d\d|20\d\d)\b(?![.,]\d)", lambda m: _year(int(m[1])), text)
    text = re.sub(rf"(?<=\d)[x×](?=\d)", " by ", text)
    text = re.sub(rf"(?<![\w.])-(?=\d)", " minus ", text)
    text = re.sub(_NUM, lambda m: f" {_plain(m[0])} ", text)
    text = re.sub(r"(?<=\w)\.(?=\w)", " dot ", text)
    text = re.sub(r"(?<=\w)-(?=\w)", " ", text)
    text = re.sub(r"\s-+\s", " — ", text)
    return re.sub("|".join(map(re.escape, _SYMBOLS)), lambda m: _SYMBOLS[m[0]], text)


class NoVoice(RuntimeError):
    """Spoken replies cannot work; the text says what to do."""


def _dictionary() -> Path | None:
    spec = importlib.util.find_spec("misaki")  # finds the folder, runs none of its code
    places = list(spec.submodule_search_locations or ()) if spec else []
    folder = Path(places[0]) / "data" if places else None
    return folder if folder and (folder / "us_gold.json").is_file() else None


def dictionary_installed() -> bool:
    return _dictionary() is not None


@lru_cache(1)
def _lists() -> tuple[dict, dict]:
    folder = _dictionary()
    if folder is None:
        raise NoVoice("The pronunciation package misaki is not installed.")
    return tuple(json.loads((folder / f"us_{n}.json").read_text(encoding="utf-8")) for n in ("gold", "silver"))


# What the word before says about "read", "live", "record", "use" and the like.
_BEFORE_VERB = frozenset("to i you we they can can't could couldn't will won't would please didn't don't not".split())
_BEFORE_NOUN = frozenset("the a an my your this that its their our no".split())


def _listed(word: str, before: str = "", last: bool = False) -> str | None:
    gold, silver = _lists()
    for form in dict.fromkeys((word, word.lower(), word.capitalize())):
        hit = gold.get(form) or silver.get(form)
        if isinstance(hit, dict):
            kind = "None" if last and "None" in hit else (
                "VERB" if before in _BEFORE_VERB else "NOUN" if before in _BEFORE_NOUN else "DEFAULT")
            hit = hit.get(kind) or hit["DEFAULT"]
        if hit:
            return hit
    return None


def _ending(word: str, before: str) -> str | None:
    """opened, downloads, closing: the listed word plus its ending."""
    w = word.lower()
    if w.endswith("'s") or (w.endswith("s") and not w.endswith("ss") and len(w) > 3):
        stems = [w[:-2]] if w.endswith("'s") else [w[:-1], *([w[:-2]] if w.endswith("es") else []),
                                                   *([w[:-3] + "y"] if w.endswith("ies") else [])]
        for ps in filter(None, (_listed(s, before) for s in stems)):
            return ps + ("s" if ps[-1] in "ptkfθ" else "ᵻz" if ps[-1] in "szʃʒʧʤ" else "z")
    if w.endswith("ed") and len(w) > 4:
        for ps in filter(None, (_listed(s) for s in (w[:-1], w[:-2], w[:-3] if w[-3] == w[-4] else ""))):
            return ps + ("t" if ps[-1] in "pkfθʃsʧ" else "ᵻd" if ps[-1] in "td" else "d")
    if w.endswith("ing") and len(w) > 5:
        for ps in filter(None, (_listed(s) for s in (w[:-3], w[:-3] + "e", w[:-4] if w[-4] == w[-5] else ""))):
            return ps + "ɪŋ"
    return None


def _joined(word: str) -> str | None:
    """notepad, dropbox: two listed words, split where the shorter one is longest."""
    w = word.lower()
    for cut in sorted(range(3, len(w) - 2), key=lambda c: -min(c, len(w) - c)):
        a, b = _listed(w[:cut]), _listed(w[cut:]) or _ending(w[cut:], "")
        if a and b:
            return a + b.replace("ˈ", "ˌ")
    return None


_RULES = [(re.compile(p), s) for p, s in (
    ("tion", "ʃən"), ("sion", "ʒən"), ("ough", "O"), ("augh", "ɔ"), ("igh", "I"), ("tch", "ʧ"), ("dge", "ʤ"),
    ("eau", "O"), ("ch", "ʧ"), ("sh", "ʃ"), ("th", "θ"), ("ph", "f"), ("wh", "w"), ("ck", "k"), ("ng", "ŋ"),
    ("qu", "kw"), ("^kn", "n"), ("^wr", "ɹ"), ("ee|ea|ie(?!$)", "i"), ("oo", "u"), ("ou|ow", "W"), ("oi|oy", "Y"),
    ("ai|ay|ei|ey(?!$)", "A"), ("au|aw", "ɔ"), ("oa|oe", "O"), ("ew|ue|ui", "u"), ("ar", "ɑɹ"), ("er|ir|ur", "əɹ"),
    ("or", "ɔɹ"), ("(?<=.)e$", ""), ("a(?=[^aeiouy]e$)", "A"), ("i(?=[^aeiouy]e$)", "I"), ("o(?=[^aeiouy]e$)", "O"),
    ("u(?=[^aeiouy]e$)", "u"), ("c(?=[eiy])", "s"), ("(?<=.)(?:y|ey|ie)$", "i"), ("y(?=[aeiou])", "j"),
    ("([b-df-hj-np-tv-z])\\1", ""), ("a$", "ə"), ("o$", "O"), ("a", "æ"), ("b", "b"), ("c", "k"), ("d", "d"),
    ("e", "ɛ"), ("f", "f"), ("g", "ɡ"), ("h", "h"), ("i", "ɪ"), ("j", "ʤ"), ("k", "k"), ("l", "l"), ("m", "m"),
    ("n", "n"), ("o", "ɑ"), ("p", "p"), ("q", "k"), ("r", "ɹ"), ("s", "s"), ("t", "t"), ("u", "ʌ"), ("v", "v"),
    ("w", "w"), ("x", "ks"), ("y", "ɪ"), ("z", "z"))]


def _by_letters(word: str) -> str:
    """A guess for a name no list has."""
    w = unicodedata.normalize("NFKD", word.lower()).encode("ascii", "ignore").decode().replace("'", "")  # é is e
    i, out = 0, ""
    while i < len(w):
        for rule, sound in _RULES:
            m = rule.match(w, i)
            if m:
                if m.lastindex:  # a double letter sounds once: go on at the second one
                    i += 1
                else:
                    out += sound
                    i = m.end()
                break
        else:
            i += 1
    first = next((k for k, c in enumerate(out) if c in _VOWELS), None)
    return out if first is None else out[:first] + "ˈ" + out[first:]


def _spelled(word: str) -> str:
    gold = _lists()[0]
    sounds = [gold[c].replace("ˈ", "ˌ") if c != "A" else "ˌA" for c in word.upper() if c.isalpha() and c.isascii()]
    if sounds:
        sounds[-1] = sounds[-1].replace("ˌ", "ˈ")
    return "".join(sounds)


def _word(word: str, before: str, after: str) -> str:
    """One word's phonemes. `after` is the next word's ("" before a pause)."""
    low = word.lower()
    vowel = next((c in _VOWELS for c in after if c not in "ˈˌ"), None)
    if len(word) == 1 and word.isupper() and word not in "AI":
        return _spelled(word)
    if low == "a" and vowel is not None and word != "A":
        return "ɐ"
    if low == "the":
        return "ði" if vowel else "ðə"
    if low == "to" and vowel is not None:
        return "tʊ" if vowel else "tə"
    if word == "I":
        return "ˌI"
    if word.isupper() and 1 < len(word) <= 5 and not _lists()[0].get(low):
        return _spelled(word)
    return (_listed(word, before, last=not after) or _ending(word, before) or _joined(word)
            or (_spelled(word) if not re.search("[aeiouy]", low) else _by_letters(word)))


def _said(m: re.Match) -> str:
    return m[0] if m[0] == "VS" else _SAID.get(m[0].lower(), m[0])  # VS Code, but "red vs blue"


def phonemes(text: str) -> str:
    text = words(text)
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", re.sub(r"[A-Za-z]+", _said, text))
    parts = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?|[;:,.!?—…()“”]", text)
    out: list[str] = []
    after = ""
    for i in range(len(parts) - 1, -1, -1):  # backwards: "the" and "to" depend on the next sound
        if parts[i] in _PUNCT:
            after = ""
            out.append(parts[i])
            continue
        after = _word(parts[i], parts[i - 1].lower() if i else "", after)
        out.append(after)
    said = ""
    for p in reversed(out):
        said += p if not said or p in ";:,.!?…)”" else f" {p}"
    return "".join(c for c in said if c in _VOCAB).strip()


def pieces(ps: str) -> list[str]:
    """At most MAX_PHONEMES each, cut after a sentence, else a clause, else a word."""
    out = []
    while len(ps) > MAX_PHONEMES:
        head = ps[:MAX_PHONEMES]
        cut = max((head.rfind(c) for c in ".!?…"), default=-1)
        if cut < MAX_PHONEMES // 4:
            cut = max(head.rfind(c) for c in ",;:—")
        if cut < MAX_PHONEMES // 4:
            cut = head.rfind(" ")
        cut = cut if cut > 0 else MAX_PHONEMES - 1
        out.append(ps[: cut + 1].strip())
        ps = ps[cut + 1 :].strip()
    return [p for p in [*out, ps] if any(c in _VOWELS or c.isalpha() for c in p)]


class Kokoro:
    def __init__(self, folder: Path, threads: int = 0):
        model, voices = folder / "kokoro-v1.0.onnx", folder / "voices-v1.0.bin"
        for f in (model, voices):
            if not f.is_file():
                raise NoVoice(f"The voice file {f.name} is missing.")
        _lists()
        import numpy as np
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        if threads:
            opts.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])
        self.voices = np.load(voices)  # an npz of plain arrays: pickles stay refused
        self.tokens = self.session.get_inputs()[0].name  # "tokens" or "input_ids"

    def speak(self, text: str, voice: str = "af_heart", speed: float = 1.05) -> bytes:
        """Mono PCM16 at 24 kHz; empty when the text has nothing to say."""
        import numpy as np

        style = self.voices[voice if voice in self.voices else "af_heart"]
        out: list = []
        for ps in pieces(phonemes(text)):
            ids = [_VOCAB[c] for c in ps]
            audio = self.session.run(None, {
                self.tokens: np.array([[0, *ids, 0]], np.int64),
                "style": np.asarray(style[min(len(ids), len(style)) - 1], np.float32).reshape(1, -1),
                "speed": np.array([speed], np.float32),
            })[0].ravel()
            loud = np.flatnonzero(np.abs(audio) > 0.01)
            if loud.size:  # the model pads both ends with silence
                audio = audio[max(0, loud[0] - RATE // 40) : loud[-1] + RATE // 12]
            out += [audio, np.zeros(int(PAUSE_S * RATE), np.float32)]
        if not out:
            return b""
        return (np.clip(np.concatenate(out[:-1]), -1.0, 1.0) * 32767).astype("<i2").tobytes()
