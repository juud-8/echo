"""Echo: the Windows Settings page a request is about, as its direct ms-settings: link.

The planner knows a few links by heart and guesses the rest; a wrong one opens the Settings
home page. This gives it the right one, only for requests that name such a page (one or two
short lines, no cost otherwise). Links from Microsoft's own list (learn.microsoft.com, "Launch
Windows Settings", read 2026-12-22); the ones it marks as gone from Windows 11 are left out.
"""

from __future__ import annotations

import re

PAGES: tuple[tuple[str, str], ...] = (
    # screen, sound, system
    ("nightlight", r"night light|blue light"),
    ("display", r"(?:screen|display|monitor)(?:'s)? (?:resolution|scal\w+|brightness|orientation|settings?)|resolution of (?:my|the) (?:screen|display|monitor)|"
                r"rotate (?:my |the )?(?:screen|display)|refresh rate|\bhdr\b|(?:second|two|dual|external|multiple) (?:monitors?|displays?|screens?)|extend (?:my |the )?(?:screen|display)"),
    ("display-advancedgraphics", r"graphics settings|\bgpu\b.{0,20}\bapps?\b|graphics (?:preference|performance)"),
    ("apps-volume", r"volume mixer|volume (?:of|for) (?:each|every|one|an?|the) (?:app|program)"),
    ("sound", r"(?:sound|audio) (?:output|input|device|settings?)|(?:default|output|input|choose|switch|change).{0,15}(?:speakers?|headphones|headset)|mono audio"),
    ("notifications", r"notifications?|do not disturb"),
    ("powersleep", r"(?:sleep|power) (?:settings?|mode|timer|plan)|(?:go(?:es|ing)?|going|falls?) to sleep|screen (?:turns?|off|timeout)|turn off the screen after|never sleep"),
    ("batterysaver", r"battery saver|energy saver|battery (?:settings?|usage)"),
    ("storagesense", r"storage (?:settings?|sense|space|usage)|free up (?:disk )?space|(?:disk|drive) space|temporary files"),
    ("multitasking", r"multitasking|snap (?:windows|layouts?|settings?)|alt ?\+ ?tab"),
    ("clipboard", r"clipboard (?:history|settings?|sync)"),
    ("remotedesktop", r"remote desktop"),
    ("project", r"project(?:ing)? to this pc|wireless display"),
    ("about", r"(?:pc|computer|laptop|device|system)(?:'s)? (?:name|specs?|specifications?|info\w*)|rename (?:my|this|the) (?:pc|computer|laptop)|"
              r"how much ram|which windows|windows version|what processor"),
    ("activation", r"activat\w+ (?:of )?windows|windows (?:is )?activat\w+"),
    ("troubleshoot", r"troubleshoot\w*"),
    ("recovery", r"(?:reset|recover) (?:my|this|the) (?:pc|computer|laptop)|advanced startup|recovery (?:settings?|options?)"),
    # devices
    ("bluetooth", r"bluetooth|pair (?:my|a|the)"),
    ("printers", r"printers?|scanners?"),
    ("mousetouchpad", r"mouse (?:speed|sensitivity|settings?|buttons?|wheel)|(?:primary|left|right) mouse button|(?:pointer|cursor|scroll\w*) speed|pointer precision"),
    ("devices-touchpad", r"touchpad|trackpad"),
    ("typing", r"autocorrect|text suggestions|typing settings?"),
    ("usb", r"usb settings?"),
    ("autoplay", r"auto ?play (?:settings?|for|when)"),
    # network
    ("network-wifi", r"wi-?fi"),
    ("network-ethernet", r"ethernet"),
    ("network-vpn", r"\bvpn\b"),
    ("network-mobilehotspot", r"hotspot"),
    ("network-airplanemode", r"air?plane mode|flight mode"),
    ("network-proxy", r"\bproxy\b"),
    ("network-status", r"network settings?|ip address|network status"),
    # looks
    ("personalization-background", r"wallpaper|(?:desktop|windows) background"),
    ("personalization-colors", r"(?:windows|system|pc|computer|my|the)\b.{0,20}(?:dark|light) (?:mode|theme)|(?:dark|light) (?:mode|theme).{0,15}(?:windows|system|pc|computer)|"
                               r"^\W*(?:please )?(?:turn on|turn off|switch to|enable|use|set) (?:the )?(?:dark|light) (?:mode|theme)\W*$|accent colou?r|transparency effects?"),
    ("themes", r"(?:windows|desktop|pc) themes?|desktop icons?"),
    ("lockscreen", r"lock ?screen|screen ?saver"),
    ("taskbar", r"task ?bar"),
    ("personalization-start", r"start menu"),
    ("fonts", r"install(?:ed)? (?:a |the )?fonts?|fonts? (?:settings?|installed)"),
    # apps
    ("appsfeatures", r"uninstall|installed (?:apps|programs)|(?:apps|programs) (?:installed|list)"),
    ("defaultapps", r"default (?:app|apps|browser|program|programs|pdf|mail|email|player|video player|music player)\b"),
    ("startupapps", r"start ?up (?:apps?|programs?)|(?:apps?|programs?|start\w*).{0,25}(?:at startup|when (?:windows|the pc|my pc|the computer|my computer) starts)|"
                    r"(?:open|start|launch)\w*.{0,20}(?:at|on) start ?up"),
    ("optionalfeatures", r"optional features?"),
    # accounts, time, language
    ("signinoptions", r"sign-?in options|windows hello|fingerprint|face recognition"),
    ("yourinfo", r"account picture|profile picture (?:of|on|in) (?:windows|my pc)|my windows account"),
    ("otherusers", r"(?:add|another|other|new|second) (?:windows )?(?:user|users|family member)\b.{0,20}(?:pc|computer|windows|account)"),
    ("dateandtime", r"time ?zone|(?:date and time|clock|time) settings?|(?:set|change|sync) the (?:system |pc |windows )?(?:clock|date|time)\b(?! of)"),
    ("regionlanguage", r"(?:windows|display|system|keyboard) (?:language|layout)|language settings?|add (?:a |the )?\w+ (?:language|keyboard)"),
    ("regionformatting", r"(?:region|regional) (?:settings?|format)|date format of windows"),
    # accessibility
    ("easeofaccess-display", r"text size (?:of|in|on) (?:windows|my pc|the pc)|(?:bigger|larger) text (?:in|on|everywhere)|text bigger (?:in|on|everywhere)"),
    ("easeofaccess-mousepointer", r"(?:pointer|cursor) (?:size|bigger|larger|colou?r)|(?:bigger|larger|change).{0,12}(?:mouse )?(?:pointer|cursor)\b(?! speed)"),
    ("easeofaccess-magnifier", r"magnifier"),
    ("easeofaccess-narrator", r"narrator"),
    ("easeofaccess-closedcaptioning", r"live captions|caption (?:style|settings?)"),
    ("easeofaccess-colorfilter", r"colou?r filters?|colou?r ?blind"),
    ("easeofaccess-highcontrast", r"(?:high )?contrast themes?|high contrast"),
    ("easeofaccess-keyboard", r"sticky keys|on-?screen keyboard|filter keys"),
    # privacy, security, updates, games
    ("privacy-microphone", r"(?:microphone|mic) (?:access|permissions?|privacy)|(?:access|use) (?:to )?(?:my |the )?(?:microphone|mic)\b"),
    ("privacy-webcam", r"(?:camera|webcam) (?:access|permissions?|privacy)|(?:access|use) (?:to )?(?:my |the )?(?:camera|webcam)\b"),
    ("privacy-location", r"location (?:services?|access|permissions?|settings?)"),
    ("windowsdefender", r"windows (?:security|defender)|antivirus|virus (?:scan|protection)|firewall"),
    ("windowsupdate-history", r"update history"),
    ("windowsupdate", r"windows updates?|update windows|pause updates"),
    ("gaming-gamemode", r"game mode"),
    ("gaming-gamebar", r"game bar"),
)
_COMPILED = tuple((uri, re.compile(rx, re.I)) for uri, rx in PAGES)
# Asking for or changing a setting; "send the photo over bluetooth" or "write about wifi" is not.
_WANTS = re.compile(r"settings?\b|\b(?:turn|switch|enable|disable|activate|deactivate|toggle|change|set|make|adjust|increase|decrease|raise|lower|"
                    r"connect|disconnect|pair|check|show|see|open|go to|add|remove|uninstall|update|pause|reset|rotate|extend|hide|move|stop|keep|"
                    r"mute|rename|where|choose|pick|use|allow|block|free up|what|which|how|is|why)\b", re.I)
_OTHER_WORK = re.compile(r"\b(?:write|draft|email|e-mail|message|tweet|post|google|search (?:for|the web|online)|look up|essay|document|slides?|"
                         r"presentation|spreadsheet|song|video about|buy|price)\b", re.I)


def links(goal: str, *, limit: int = 2) -> list[str]:
    """['Settings page: open "ms-settings:nightlight"'] for a request about that page, else []."""
    goal = goal or ""
    if len(goal) > 400 or not _WANTS.search(goal) or _OTHER_WORK.search(goal):
        return []
    found = [uri for uri, rx in _COMPILED if rx.search(goal)][:limit]
    return ["Windows Settings page for this: " + " or ".join(f'open "ms-settings:{u}"' for u in found)] if found else []
