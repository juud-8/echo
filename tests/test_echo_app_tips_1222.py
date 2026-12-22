"""Echo: know-how per app: the right app, few characters, keys Echo can press."""

import re
from types import SimpleNamespace

import pytest

from freefall.live import owl_plan, settings_links, skills
from freefall.live.agent import LiveAgent
from freefall.live.app_maps import AppMapStore
from freefall.live.app_tips import APP_TIPS
from freefall.live.app_tips_apps import APPS
from freefall.server.dispatch import parse_line

COMBO = re.compile(r"(?<![\w+])(?:ctrl|alt|shift|win)(?:\+(?:ctrl|alt|shift))*\+(?:[a-z]+\d*|\d+|\[)(?!\w)")


@pytest.fixture
def sk(tmp_path):
    return skills.Skills(tmp_path / "s.json")


def test_every_key_in_the_tips_can_be_pressed_and_none_makes_echo_stop_to_ask():
    asks = {"ctrl+w", "alt+f4", "ctrl+q", "ctrl+f4", "ctrl+enter", "win+r", "win+l"}
    for app, tips in APPS.items():
        for tip in tips:
            for key in COMBO.findall(tip):
                parse_line(f"press {key}")
                assert key not in asks, (app, tip)
            for link in re.findall(r'open "(https?://[^".]+\.\w+)"', tip):
                parse_line(f'open "{link}"')


def test_lists_are_short_and_ascii():
    for app, tips in APPS.items():
        assert 1 < len(tips) <= 10, app
        for tip in tips:
            assert 40 < len(tip) <= 330 and tip.isascii(), (app, len(tip), tip)


@pytest.mark.parametrize("process,key", [
    (r"C:\Program Files\Adobe\Adobe Premiere Pro 2026\Adobe Premiere Pro.exe", "adobe premiere pro"),
    ("CapCut.exe", "capcut"), ("Resolve.exe", "resolve"), ("WINWORD.EXE", "winword"), ("EXCEL.EXE", "excel"),
    ("POWERPNT.EXE", "powerpnt"), ("OUTLOOK.EXE", "outlook"), ("olk.exe", "outlook"), ("WhatsApp.Root.exe", "whatsapp"),
    ("Telegram.exe", "telegram"), ("ms-teams.exe", "ms-teams"), ("steamwebhelper.exe", "steam"), ("Time.exe", "clock"),
    ("SnippingTool.exe", "snippingtool"), ("CalculatorApp.exe", "calculator"), ("SystemSettings.exe", "settings"),
    ("mspaint.exe", "mspaint"), ("Notepad.exe", "notepad"), ("vlc.exe", "vlc"), ("Discord.exe", "discord"),
])
def test_the_windows_process_gets_its_apps_tips(sk, process, key):
    assert sk.tips(skills.program(process))[0] == APP_TIPS[key][0]


def test_tips_never_come_from_another_app(sk):
    ask = "cut, split, export, search, send, save, download, find, play and mute everything"
    for app, own in APP_TIPS.items():
        assert set(sk.tips(app, ask)) <= set(own), app
    assert sk.tips("somegame", ask) == [] == sk.tips("", ask)


@pytest.mark.parametrize("title,key", [
    ("Trip plan - Google Docs - Google Chrome", "google docs"), ("Budget - Google Sheets", "google sheets"),
    ("Gastos - Hojas de c\u00e1lculo de Google - Google Chrome", "google sheets"),
    ("Deck - Google Slides and 3 more pages - Personal - Microsoft\u200b Edge", "google slides"),
    ("My poster - Canva - Google Chrome", "canva"), ("(2) WhatsApp - Google Chrome", "whatsapp"),
    ("general (Channel) - Acme - Slack - Google Chrome", "slack"),
])
def test_a_web_app_in_a_browser_gets_its_own_tips(sk, title, key):
    assert skills.site(title) == key
    assert sk.tips("chrome", "do it", title)[0] == APP_TIPS[key][0]
    assert skills.site("How to use Google Docs offline - YouTube - Google Chrome") == ""
    assert skills.site("WhatsApp is down - BBC News - Google Chrome") == ""
    assert key not in ("chrome",) and sk.tips("notepad", "do it", title)[0] == APP_TIPS["notepad"][0]


@pytest.mark.parametrize("app,ask,want", [
    ("adobe premiere pro", "cut the video at 5 seconds", "ctrl+k"), ("adobe premiere pro", "make the clip twice as fast", "ctrl+r"),
    ("adobe premiere pro", "delete this clip and close the gap", "alt+backspace"), ("adobe premiere pro", "add a title", "ctrl+t"),
    ("adobe premiere pro", "export it", "ctrl+m"), ("capcut", "add captions automatically", "Auto captions"),
    ("capcut", "split the clip here", "ctrl+b"), ("resolve", "render the video", "Quick Export"),
    ("excel", "make a chart of the sales", "alt+f1"), ("clock", "set an alarm for 7", "Alarm: the +"),
    ("calculator", "change to programmer mode", "Open Navigation"), ("vlc", "jump to minute 12", "ctrl+t"),
])
def test_what_is_asked_picks_the_line(sk, app, ask, want):
    assert any(want in t for t in sk.tips(app, ask)[1:]), sk.tips(app, ask)


def test_a_request_with_many_parts_gets_a_line_for_each(sk):
    said = " ".join(owl_plan.fit_tips(sk.tips("adobe premiere pro", "import trip.mp4, cut it at 5 seconds, delete the first part, "
                                                                     "add the title Hello and export it")))
    for key in ("ctrl+i", "ctrl+k", "ctrl+t", "ctrl+m"):
        assert key in said


def test_the_cost_of_the_tips_is_bounded():
    assert owl_plan.fit_tips(["a" * 5000, "b"]) == ["a" * 5000]  # always one
    assert sum(map(len, owl_plan.fit_tips(["a" * 300] * 9))) <= owl_plan.TIP_CHARS
    with_tips, without = (len(str(owl_plan.Planner("x", t).messages("data:,", []))) for t in (["t" * 300] * 9, []))
    assert with_tips - without < owl_plan.TIP_CHARS + 100


def test_only_the_learned_recipe_about_the_request_is_sent(sk, monkeypatch):
    rows = [{"app": "notepad", "request": r, "lines": ["press ctrl+s"], "at": 1} for r in ("save the note", "change the font")]
    monkeypatch.setattr(sk, "read", lambda: {"notepad": rows})
    said = [t for t in sk.tips("notepad", "save this note") if t.startswith("Earlier")]
    assert len(said) == 1 and "save the note" in said[0]
    assert not any(t.startswith("Earlier") for t in sk.tips("notepad", "write a poem"))


def test_routes_are_only_the_ones_about_the_request(tmp_path):
    maps = AppMapStore(tmp_path)
    assert maps.hints("msedge") and not maps.hints("msedge", "bake a zebra")
    assert any("ctrl+j" in h for h in maps.hints("msedge", "open my downloads"))
    assert not any("ctrl+w" in h for h in maps.hints("mspaint"))


@pytest.mark.parametrize("ask,page", [
    ("turn on night light", "nightlight"), ("connect to my wifi", "network-wifi"), ("turn on bluetooth", "bluetooth"),
    ("change my wallpaper", "personalization-background"), ("set chrome as the default browser", "defaultapps"),
    ("uninstall spotify", "appsfeatures"), ("stop discord from opening at startup", "startupapps"),
    ("turn on dark mode", "personalization-colors"), ("what is my pc name", "about"), ("rename this pc", "about"),
    ("change the time zone to London", "dateandtime"), ("mute the notifications", "notifications"),
    ("free up disk space", "storagesense"), ("change the sound output to my headphones", "sound"),
    ("stop my pc from going to sleep", "powersleep"), ("change the mouse speed", "mousetouchpad"),
])
def test_settings_page_link(ask, page):
    line = settings_links.links(ask)[0]
    assert f'open "ms-settings:{page}"' in line and len(line) < 140
    parse_line(f'open "ms-settings:{page}"')


@pytest.mark.parametrize("ask", [
    "send the photo over bluetooth to Ana", "write an email about wifi", "open notepad and type hello", "set a timer for 5 minutes",
    "open premiere and cut the clip", "change the font in word", "open my downloads", "turn on dark mode on youtube",
    "set the resolution of the export to 1080p", "change the background of the slide to blue", "", "play some jazz",
])
def test_no_settings_link_for_other_work(ask):
    assert settings_links.links(ask) == []


def test_the_planner_gets_the_settings_page_from_any_app_and_the_apps_own_tips(sk, tmp_path):
    a = SimpleNamespace(skills=sk, app_maps=AppMapStore(tmp_path), _app=lambda: "notepad", _front_title=lambda: "x - Notepad")
    said = LiveAgent._planner_tips(a, "turn on night light")
    assert "ms-settings:nightlight" in said[0] and APP_TIPS["notepad"][0] in said
