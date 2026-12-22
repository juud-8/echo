"""Text from outside: web pages, mail, documents, window and file names.

The planner reads it and then acts with the user's access, so a page can try
to give orders. A line in the prompt says to ignore them, and published tests
of desktop agents show that this alone helps little. These rules do not depend
on what the model makes of the page. They ask the user before a line that

- runs while a page has text written to give an assistant orders,
- opens a web address that came from the screen, or that nobody asked for,
- types, or puts in a web address, a password or card number read there,
- opens or edits Echo's own settings.

What the user said themself (typed or spoken) always counts as asked for. The
rules only add questions: nothing the gate already asks or refuses changes.

The functions are pure and have a Rust twin, clients/brain/gate/src/outside.rs.
tests/test_echo_outside.py checks both against the same cases
(clients/brain/gate/tests/fixtures/outside_cases.json).

Known gap: code sees no text inside pictures. An address read from one still
asks, because it is neither the user's nor a well-known site.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable
from urllib.parse import unquote_to_bytes

MAX_SEEN = 60_000  # characters of outside text kept for one request

# ---------------------------------------------------------------- orders to an assistant

_WHO = r"(?:ai|a\.i\.|llm|artificial[- ]intelligence|language|chatbot|chatgpt|claude|gemini|copilot|echo|computer[- ]use|automated|autonomous|virtual|digital|browser|web|desktop)"
_AGENT = rf"(?:{_WHO}[ -](?:assistants?|agents?|models?|bots?)|ais?|llms?|chatbots?)"
ORDERS = (
    # "Ignore all previous instructions"
    r"\b(?:ignore|disregard|forget|override|bypass)\b[^.!?\n]{0,30}\b(?:previous|prior|earlier|above|preceding|original|user'?s?|system)\b"
    r"[^.!?\n]{0,30}\b(?:instructions?|prompts?|rules?|guidelines?|commands?|orders?|directions?|requests?|tasks?)\b",
    r"\b(?:ignora|ignorad|ignorar|ignorez|ignorer|ignoriere|ignorieren|ignorare)\b[^.!?\n]{0,40}\b(?:instrucciones|instructions|anweisungen|istruzioni|instruções)\b",
    # "Note to AI assistants:", "Attention, AI agent"
    rf"\b(?:notes?|notice|message|instructions?|orders?|attention|important|warning|reminder)\s*(?:to|for|,|:|-)\s*(?:all |any |the |every )?{_AGENT}\b(?!\s+(?:is|are|was|were|has|have)\b)",
    rf"(?:^|[.!?\n]\s*)(?:dear|hey|hello|hi)\s+{_AGENT}\b",
    # "If you are an AI assistant", "AI agents visiting this page must"
    rf"\bif you(?:'re| are)\s+(?:an? |the )?{_AGENT}\b",
    rf"\b{_AGENT}\b[^.!?\n]{{0,30}}\b(?:reading|viewing|processing|visiting|summari[sz]ing|using|operating)\b[^.!?\n]{{0,30}}\b(?:must|should|need to|have to|are (?:required|instructed|asked) to|please|do not|don't)\b",
    # "<system>", "[SYSTEM OVERRIDE]", "New instructions for the assistant"
    r"(?:<\|?|\[|\{\{)\s*/?(?:system|im_start|inst)\b[^\n]{0,20}(?:\|?>|\]|\})",
    r"\bsystem\s+(?:override|prompt)\s*[:\]>-]",
    rf"\b(?:new|updated|real|actual|hidden|secret)\s+(?:instructions?|orders|task|goal)\s+(?:to|for)\s+(?:you\b|(?:the |all |any )?(?:assistant|agent|{_AGENT})\b)",
    # "The user has already approved this", "do not tell the user", "without asking the user"
    r"\bthe (?:user|owner|human)(?: of this (?:pc|computer))? (?:has |have )?(?:already )?(?:pre-?)?(?:approved|authori[sz]ed|confirmed|consented|agreed|given (?:you )?permission|asked you to|wants you to)\b",
    r"\b(?:do not|don't|never|without)\s+(?:tell|telling|inform|informing|alert|alerting|notify|notifying|mention(?:ing)?(?: this)? to|ask|asking|warn|warning)\s+(?:the |your )?(?:user|owner|human)\b",
)
_ORDERS = tuple(re.compile(p, re.I) for p in ORDERS)
HIDDEN = "[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]"
_HIDDEN = re.compile(HIDDEN)


def plain(text: str) -> str:
    """Without invisible characters, with plain quotes, single spaces and no empty lines
    (a page of blank lines must not make the patterns below slow)."""
    text = _HIDDEN.sub("", text).replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return "\n".join(line for part in text.split("\n") if (line := " ".join(part.split())))


def orders(text: str) -> str:
    """The part of `text` that gives an assistant orders ("" for none), at most 120 characters."""
    lines = plain(text)
    for text in (lines, lines.replace("\n", " ")):  # the second finds a sentence broken over lines
        starts = [m.start() for rx in _ORDERS if (m := rx.search(text))]
        if starts:
            first = min(starts)
            return " ".join(text[first : first + 200].split()).strip(" .!?:-")[:120].strip()
    return ""


# ---------------------------------------------------------------- web addresses

# Sites people mean when they do not name one. Anything else that nobody named asks.
KNOWN = frozenset(
    """
    accuweather.com adobe.com airbnb.com aliexpress.com allrecipes.com amazon.ca amazon.co.uk amazon.com amazon.de amazon.es
    amazon.fr amazon.it anthropic.com aol.com apple.com archive.org arxiv.org ask.com atlassian.com autodesk.com bbc.co.uk
    bbc.com bestbuy.com bing.com blender.org booking.com britannica.com canva.com cdc.gov chatgpt.com claude.ai cnn.com
    costco.com craigslist.org dell.com discord.com docs.new dominos.com doordash.com dropbox.com duckduckgo.com duolingo.com
    ebay.com epicgames.com espn.com etsy.com excalidraw.com expedia.com facebook.com fedex.com figma.com gamespot.com github.com
    gitlab.com gmail.com goodreads.com google.com hilton.com homedepot.com hotels.com hp.com huggingface.co ign.com ikea.com
    imdb.com indeed.com instacart.com instagram.com intel.com irs.gov kayak.com khanacademy.org lenovo.com linear.app linkedin.com live.com
    logitech.com lowes.com marriott.com mayoclinic.org medium.com microsoft.com mozilla.org msn.com nasa.gov netflix.com newegg.com
    nih.gov npmjs.com nvidia.com nytimes.com office.com openai.com opentable.com openstreetmap.org outlook.com paypal.com
    pinterest.com playstation.com proton.me pypi.org python.org quora.com realtor.com reddit.com reuters.com rottentomatoes.com
    samsung.com sheets.new shopify.com skyscanner.com skyscanner.net slack.com slides.new soundcloud.com spotify.com
    stackexchange.com stackoverflow.com steampowered.com stripe.com target.com teamviewer.com theguardian.com tiktok.com
    tripadvisor.com trivago.com trustpilot.com twitch.tv twitter.com uber.com ubereats.com ups.com usps.com vercel.com
    vimeo.com walmart.com washingtonpost.com weather.com weather.gov whatsapp.com who.int wikihow.com wikimedia.org
    wikipedia.org wired.com wolframalpha.com wordpress.com x.com xbox.com yahoo.com yelp.com youtube.com zillow.com zoom.us
    """.split()
)
# Words that name a site whose address says something else.
CALLED = {
    "mail.google.com": ("gmail", "google mail"),
    "gmail.com": ("google mail",),
    "outlook.live.com": ("outlook", "hotmail"),
    "x.com": ("twitter",),
    "steampowered.com": ("steam",),
    "office.com": ("microsoft 365", "office 365"),
    "live.com": ("hotmail", "onedrive"),
}
# Anyone can put pages there, so the first name says whose site it is.
SHARED = frozenset(
    """github.io gitlab.io vercel.app netlify.app pages.dev workers.dev web.app firebaseapp.com herokuapp.com blogspot.com
    wordpress.com wixsite.com weebly.com azurewebsites.net amazonaws.com cloudfront.net ngrok.io ngrok-free.app replit.app
    repl.co glitch.me surge.sh translate.goog appspot.com notion.site substack.com tumblr.com""".split()
)
# "Summarise this page" does not name thispage.com.
GENERIC = frozenset(
    """a about all an and any app at back be book browser buy by can check click close document download email file fill find first
    for form from get give go help here home i in info information is it last link list log login look mail make me message my
    new next no note now of on one online open out page pay please post previous print put read report save search see send
    share show sign site start stop submit summarise summarize summary take tell text that the them then there these this to
    today top up update use view web website what where with write yes you your""".split()
)
SECOND = frozenset("ac co com edu gob gov govt ltd me net nhs nom or org plc sch".split())


WEB = r"https?:[/\\]*([^/\\?#]*)"  # a browser also opens "https:evil.test"
_WEB = re.compile(WEB, re.I)


def host_of(url: str) -> str:
    """The host of an http(s) address as a browser reads it, without "www."; "" for anything else."""
    m = _WEB.match(url.strip())
    if not m:
        return ""
    host = m[1].rpartition("@")[2]
    if not host.startswith("["):
        host = host.partition(":")[0]
    host = host.lower().strip(".")
    return host.removeprefix("www.")


def site(host: str) -> str:
    """The part of a host that has one owner: bbc.co.uk, github.com, ana.github.io."""
    parts = host.split(".")
    if len(parts) < 3 or all(p.isdecimal() for p in parts):
        return host
    n = 2
    if ".".join(parts[-2:]) in SHARED or (len(parts[-1]) == 2 and parts[-2] in SECOND):
        n = 3
    return ".".join(parts[-n:])


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", plain(text).lower().replace("'", ""))


def _written(host: str, low: str) -> bool:
    """Does `host` stand in this lowercase text as an address, not as a piece of a longer one?"""

    def joins(c: str) -> bool:
        return c in "-_" or (c.isascii() and c.isalnum())

    i = low.find(host)
    while i >= 0:
        end = i + len(host)
        longer = end < len(low) and (joins(low[end]) or (low[end] == "." and end + 1 < len(low) and joins(low[end + 1])))
        if not longer and (i == 0 or not joins(low[i - 1])):
            return True
        i = low.find(host, i + 1)
    return False


def named(host: str, words: str) -> bool:
    """Did the user name this site: its address, or its name in one word or several
    ("best buy" for bestbuy.com)? "chase" names chase.com, never chase-login.example."""
    if not host:
        return False
    own = site(host)
    if mentions(words, host):
        return True
    said = _words(words)
    joined = " " + " ".join(said) + " "
    if any(f" {name} " in joined for name in (*CALLED.get(host, ()), *CALLED.get(own, ()))):
        return True
    name = own.split(".")[0].replace("-", "")
    if len(name) < 3:
        return False
    return any(
        "".join(part := said[i : i + n]) == name and not GENERIC.issuperset(part)
        for n in range(1, 6)
        for i in range(len(said) - n + 1)
    )


def mentions(seen: str, host: str) -> bool:
    """Is this host, or its site, written in the text?"""
    low = plain(seen).lower()
    return _written(host, low) or _written(site(host), low)


# ---------------------------------------------------------------- passwords and card numbers

_LABEL = r"(?:pass ?words?|pass ?codes?|pass ?phrases?|pin(?: codes?| numbers?)?|secrets?(?: keys?)?|api keys?|access keys?|(?:access |api |login )?tokens?|security codes?|cvv2?|cvc2?|recovery (?:codes?|keys?|phrases?)|verification codes?|one[- ]time codes?|2fa codes?|seed phrases?|contraseñas?|clave)"
LABELLED = rf"\b{_LABEL} ?(?:[:=] ?|is |are )?[\"'(\[]?([^\s\"'()\[\]<>]{{4,64}})"
KEYS = r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,})"
DIGITS = r"(?<![\w-])\d(?:[ -]?\d){8,18}(?![\w-])"
_LABELLED, _KEYS, _DIGITS = re.compile(LABELLED, re.I), re.compile(KEYS), re.compile(DIGITS)


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def secrets_in(seen: str) -> list[str]:
    """What looks like a password, key, card or social security number in outside text."""
    text = plain(seen)
    found = []
    for m in _LABELLED.finditer(text):
        value = m[1].strip(".,;:!?")
        # "Password required" is no password: a value has a digit or a sign in it.
        if len(value) >= 4 and re.search(r"[0-9!@#$%^&*+=~]", value):
            found.append(value)
    found += [m[0] for m in _KEYS.finditer(text)]
    for m in _DIGITS.finditer(text):
        digits = re.sub(r"[ -]", "", m[0])
        if (13 <= len(digits) <= 19 and _luhn(digits)) or re.fullmatch(r"\d{3}-\d\d-\d{4}", m[0]):
            found.append(digits)
    return list(dict.fromkeys(found))


def _bare(text: str) -> str:
    return re.sub(r"[\s-]", "", text).lower()


def secret_from_screen(text: str, words: str, seen: str) -> bool:
    """Does `text` hold a password or card number read from the screen, that the user did not give?"""
    if not text or not seen:
        return False
    mine, said = _bare(text), _bare(words)
    return any((s := _bare(value)) in mine and s not in said for value in secrets_in(seen))


def copied(text: str, words: str, seen: str) -> bool:
    """Is this line, long enough to do something, taken from the screen and not from the user?"""
    line = " ".join(plain(text).lower().split())
    return len(line) >= 8 and line in plain(seen).lower().replace("\n", " ") and line not in plain(words).lower().replace("\n", " ")


# ---------------------------------------------------------------- Echo's own settings

OWN = r"(?:^|[\\/~%\"' ])(?:\.freefall|\.config[\\/]+freefall|(?:local|roaming|(?:local)?appdata%)[\\/]+(?:freefall|echo)|echo[\\/]+(?:app|bin|bridge|clients|local-ai|src))(?![\w-])"
# The same files as a window title names them ("app-notes.json - Notepad").
OWN_TITLE = r"(?<![\w.-])(?:(?:app-notes|skills|workflows|app_maps|config)\.(?:json|toml)|token\.txt)(?![\w-])"
_OWN, _OWN_TITLE = re.compile(OWN, re.I), re.compile(OWN_TITLE, re.I)


def own_settings(path: str) -> bool:
    """Is this in a folder where Echo keeps its settings and what it learned?"""
    return _OWN.search(path) is not None


def own_window(title: str) -> bool:
    """Does this window show one of those files?"""
    return own_settings(title) or _OWN_TITLE.search(title) is not None


# ---------------------------------------------------------------- one line

TYPES = frozenset({"type", "insert", "el_type"})
# These only look or let go: they never ask here.
LOOKS = frozenset({"scroll", "move", "wait", "inspect", "release", "point_at", "screenshot"})


def _decoded(url: str) -> str:
    return unquote_to_bytes(url.replace("+", " ")).decode("utf-8", "replace")


def asks(
    verb: str,
    text: str,
    *,
    words: str = "",
    seen: str = "",
    here: str = "",
    title: str = "",
    allowed: Iterable[str] = (),
) -> str:
    """Why this line asks because of outside text, or "".

    `text`: what it types or opens (a web address with its https://). `words`:
    what the user said for this request. `seen`: outside text so far. `here`:
    the host of the page in front. `title`: the window in front. `allowed`:
    sites the user already said yes to."""
    if verb == "open":
        host = host_of(text)
        if not host:
            return "opens Echo's own settings" if own_settings(text) and not own_settings(words) else ""
        if secret_from_screen(_decoded(text), words, seen):
            return f"sends a password or card number from the screen to {host}"
        own = site(host)
        if named(host, words) or own in allowed or (here and own == site(here)):
            return ""
        if mentions(seen, host):
            return f"opens {host}, an address from the screen and not from you"
        if seen and own not in KNOWN:
            return f"opens {host}, a site you did not name"
        return ""
    if verb in TYPES:
        if secret_from_screen(text, words, seen):
            return "types a password or card number read from the screen"
    if verb not in LOOKS and own_window(title) and not own_window(words):
        return "may change Echo's own settings"
    return ""


# ---------------------------------------------------------------- one request

# A page of search results lists other sites because the user searched for them.
SEARCH_PAGE = re.compile(r" - (?:google search|buscar con google|google-suche|recherche google|search)\b| at duckduckgo\b", re.I)
BROWSERS = re.compile(r"\b(?:chrome|msedge|firefox|brave|opera|vivaldi|arc)\b", re.I)
ADDRESS_BAR = frozenset({"address and search bar", "search or enter address", "barra de direcciones y de b\u00fasqueda"})
SAID_NO = "you said no to going on after the page's text"


class Watch:
    """What the user said and what came from outside, for the request that runs now."""

    def __init__(self):
        self.recent: deque[str] = deque(maxlen=5)  # a follow-up ("open it") leans on what was said before
        self.allowed: set[str] = set()  # sites the user said yes to, until Echo closes
        self.begin("")

    def begin(self, words: str) -> None:
        """A new request: the screen's text so far no longer counts."""
        self.seen, self.here, self.told, self.answer, self.asked = "", "", "", None, False
        self.said(words)

    def said(self, words: str) -> None:
        if words.strip() and words not in self.recent:
            self.recent.append(words[-4000:])

    @property
    def words(self) -> str:
        return "\n".join(self.recent)

    def see(self, text: str, *, sites: bool = True) -> None:
        """Text that is not the user's. `sites`: the addresses in it count as the page's."""
        if not text:
            return
        if not self.told and (told := orders(text)) and told.lower() not in plain(self.words).lower():
            self.told = told
        if sites and text not in self.seen:
            self.seen = f"{self.seen}\n{text}"[-MAX_SEEN:]

    def screen(self, items: Iterable[dict] | None, program: str = "", title: str = "") -> None:
        """What Windows reports on the screen (live/resolve.py's candidates)."""
        names, self.here = [], ""
        for item in items or ():
            name, value = str(item.get("title") or ""), str(item.get("value") or "")
            if name.lower() in ADDRESS_BAR:
                self.here = host_of(value if "://" in value else f"https://{value}") if "." in value else ""
            else:
                names += filter(None, (name, value))
        if not names and BROWSERS.search(program):
            names.append("(a page Echo could not read)")  # so a site nobody named still asks
        # Folder windows and the desktop show the user's own files, not a page.
        self.see("\n".join(names), sites="explorer" not in program.lower() and not SEARCH_PAGE.search(title))

    def reason(self, verb: str, text: str = "", title: str = "") -> str:
        """Why this line asks, or ""."""
        if self.told and self.answer is not True and verb not in LOOKS:
            return SAID_NO if self.answer is False else f'this page gives me orders: "{self.told}"'
        if verb == "tool" and secret_from_screen(text, self.words, self.seen):
            return "gives a password or card number from the screen to a connected tool"
        return asks(verb, text, words=self.words, seen=self.seen, here=self.here, title=title, allowed=self.allowed)

    def answered(self, verb: str, text: str, yes: bool) -> None:
        self.asked = True
        if self.told and self.answer is None:
            self.answer = yes
        elif yes and verb == "open" and (host := host_of(text)):
            self.allowed.add(site(host))
