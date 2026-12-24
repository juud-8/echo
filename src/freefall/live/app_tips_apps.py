"""Echo: know-how for the apps people use most, one short list per program (2026-12-22).

Keys are what ``skills.program()`` gives for the Windows process (or, for a web app in a
browser, what ``skills.site()`` reads from the window title). The FIRST line of a list is
sent on every request in that app: keep it for what trips an agent up. The others are sent
only when they share words with the request, so start each with the words people say.

Shortcuts are the Windows defaults, checked on 2026-12-22 against: Premiere's own files on
disk (Adobe Premiere Pro Defaults.kys and its en_US texts), capcut.com, Blackmagic's shortcut
guide and manual, and the help pages of Microsoft, Google, Slack, Zoom, Spotify, Notion,
Figma, Canva, Mozilla, Telegram and VideoLAN. What no source confirmed is left out. Keys that
make Echo stop and ask (ctrl+w, alt+f4, ctrl+enter, shift+delete, alt+s) are avoided.
"""

from __future__ import annotations

_CHAT = "Enter SENDS the message (new line: shift+enter). Check the name at the top first, and press enter only if the user asked to send; else leave the draft."

APPS: dict[str, list[str]] = {
    # ---------------------------------------------------------------- video
    "adobe premiere pro": [
        "Keys act on the focused panel: press shift+3 (Timeline) before editing keys, shift+1 for Project. If a text box is active press escape first.",
        "New project: ctrl+alt+n, type the Project name, set Location, tick \"Skip import mode\", click @\"Create\", wait for the Timeline. In this and the Import dialog type paths after alt+n or alt+d, never use open for a folder.",
        "Import video, audio or pictures: ctrl+i, alt+n, type the full path, click @\"Open\". New sequence: in Project, click @\"clip name\" right, click @\"New Sequence From Clip\".",
        "Cut / split at the playhead: ctrl+k (all tracks: ctrl+shift+k). Move the playhead: home = start, end = end, up/down = previous/next cut; to a time: click the blue timecode, type 500 for 5 seconds, enter.",
        "Trim, remove the first or last part: with the playhead at the spot press q (removes back to the previous cut) or w (removes up to the next cut). Both close the gap.",
        "Delete / remove a clip: press d to select the one under the playhead, then alt+backspace closes the gap (ripple delete), backspace leaves it. ctrl+z undoes.",
        "Add text / title: ctrl+t; if typing does not change the new text, double it in the Program Monitor, ctrl+a, type; then escape. Captions / subtitles: Window > Text > Captions > \"Create captions from transcript\".",
        "Transition / fade: click the cut between two clips, press ctrl+d (video) or ctrl+shift+d (audio). Speed, faster, slow motion: select the clip, ctrl+r, type the percent (200 = twice as fast), tick \"Ripple edit (shift trailing clips)\", OK.",
        "Volume / audio louder: select the clip, press g, type the dB, OK. Color: Window > Lumetri Color. Size or position: shift+5, click the blue number, type, enter. Lost panels: alt+shift+0 resets the layout.",
        "Export / render the video: shift+3, ctrl+m, set File Name, Location and Format (H.264 = mp4), click @\"Export\"; done only when the progress window has closed. One frame as a picture: ctrl+shift+e.",
    ],
    "capcut": [
        "If keys do nothing a text or caption box is active: press escape, click the clip on the timeline, try again. Close update and offer popups; never buy or start a trial.",
        "New project: click @\"New project\" (or \"Create project\") on the home screen.",
        "Import video, audio or pictures: ctrl+i, alt+n, type the full path, click @\"Open\", then drag the clip from the media list onto the timeline.",
        "Cut / split at the playhead: select the clip, ctrl+b (all tracks: ctrl+shift+b). home = start, end = end. Do not press b: it turns on Split mode (a leaves it).",
        "Trim, remove the first or last part: q removes left of the playhead, w right of it. Delete / remove a clip: select it, press delete; ctrl+shift+d also closes the gap.",
        "Add text / title: ctrl+t (or Text > Add text), then edit the words in the text panel, escape when done.",
        "Auto captions / subtitles: Captions (older versions: Text) > \"Auto captions\", pick the spoken language, click @\"Generate\", wait until they show on the timeline.",
        "Speed, faster, slow motion: select the clip, ctrl+r opens the Speed panel, type the value; the clip's length on the timeline changes.",
        "Export / save the video: ctrl+e, set name, folder, resolution (1080p) and mp4, click @\"Export\". A Pro warning means a paid item is on the timeline: tell the user which one.",
    ],
    "resolve": [
        "It opens on the Project Manager: double the project or click @\"New Project\". Keys depend on the page: shift+4 = Edit, shift+8 = Deliver.",
        "Import video, audio or pictures: File > Import > Media (ctrl+i), alt+n, type the full path, click @\"Open\", then drag the clip from the Media Pool onto the timeline.",
        "Cut / split at the playhead: shift+4, ctrl+b (home = start, end = end).",
        "Delete / remove a clip: select it, Edit > \"Ripple Delete\" (shift+backspace) closes the gap; backspace leaves it.",
        "Transition: select the cut, ctrl+t. Speed, faster, slow motion: click the clip right, \"Change Clip Speed\", type the percent.",
        "Export / render the video: File > \"Quick Export\", pick a preset such as H.264, click @\"Export\", choose the folder. On the Deliver page nothing renders until \"Add to Render Queue\" and then \"Render All\".",
        "Import a timeline (XML, EDL, AAF): File > \"Import Timeline\".",
    ],
    # ---------------------------------------------------------------- office
    "winword": [
        "On the start screen click @\"Blank document\" (or the file). A yellow bar \"Protected View\" blocks typing: click @\"Enable Editing\" only if the task needs changes.",
        "Save as a new file: f12, type the full path in File name, click @\"Save\" (ctrl+s on a new file opens a small cloud dialog instead). For a PDF choose PDF in \"Save as type\".",
        "Headings: ctrl+alt+1, 2 or 3; normal text: ctrl+shift+n. Bold ctrl+b, center ctrl+e, bullets ctrl+shift+l, double line spacing ctrl+2.",
        "Any other command: alt+q, type its name (table, margins, word count), pick it from the list. Insert a table: Insert > Table.",
        "Find: ctrl+f. Replace: ctrl+h, fill both boxes, click @\"Replace All\". Start / end of the document: ctrl+home, ctrl+end. Page break: Insert > \"Page Break\".",
        "Comment: ctrl+alt+m. Track changes on or off: ctrl+shift+e. Link: ctrl+k. Print: ctrl+p.",
    ],
    "excel": [
        "On the start screen click @\"Blank workbook\". Shortcuts do nothing while a cell is being edited: press enter or escape first. After typing, tab goes right and enter goes down.",
        "Go to a cell or range: f5, type B2 or A1:D20, enter. Whole block of data: ctrl+a. Column: ctrl+space, row: shift+space. New line inside a cell: alt+enter.",
        "Sum, average, formula: type it in the cell, e.g. =SUM(B2:B10), enter. Copy it down: select the cells with the formula on top, ctrl+d.",
        "Chart / graph: select the data with its headers, alt+f1. Table with filters: ctrl+t, enter. Filter on or off: ctrl+shift+l, or Data > Filter. Sort: Data > Sort.",
        "Format numbers, currency, percent, date: select, ctrl+1, pick the category, click @\"OK\". Insert rows or columns: select them, then Home > Insert.",
        "Save as a new file: f12, type the full path in File name, click @\"Save\". New sheet: shift+f11; next / previous sheet: ctrl+pagedown, ctrl+pageup.",
    ],
    "powerpnt": [
        "On the start screen click @\"Blank Presentation\". Click inside a box such as \"Click to add title\" before typing; escape leaves the text box.",
        "New slide: ctrl+m. Duplicate slide: ctrl+shift+d. Change its layout: Home > Layout. Delete a slide only if asked: click it in the left list, press delete.",
        "Theme / design / colors: Design tab, click a theme. Picture: Insert > Pictures > This Device, alt+n, full path, click @\"Insert\". Text box: Insert > Text Box, then drag on the slide.",
        "Present / start the slide show: f5; escape ends it. Save as a new file or PDF: ctrl+shift+s, type the full path, click @\"Save\".",
    ],
    "google docs": [
        "Changes save by themselves (\"Saved to Drive\" by the title). New document: open \"https://docs.new\". Menus by name: alt+slash, type the command, enter.",
        "Rename: click the title at the top left, ctrl+a, type the name, enter. Headings: ctrl+alt+1, 2 or 3; normal text ctrl+alt+0. Center ctrl+shift+e, bullets ctrl+shift+8.",
        "Find and replace: ctrl+h. Link: ctrl+k. Comment: ctrl+alt+m. Word count: ctrl+shift+c. Table: Insert > Table. Download as Word or PDF: File > Download.",
    ],
    "google sheets": [
        "Changes save by themselves. New spreadsheet: open \"https://sheets.new\". After typing, tab goes right, enter goes down. Menus by name: alt+slash, type the command, enter.",
        "Go to a cell: click the name box at the top left, type B2, enter. Start of the sheet: ctrl+home. Copy a formula down: select the cells with it on top, ctrl+d.",
        "Sort: select the range, Data > \"Sort range\" > \"Advanced range sorting options\", tick \"Data has header row\". Filter: Data > \"Create a filter\". Chart: select the data, Insert > Chart.",
        "Currency: ctrl+shift+4, percent ctrl+shift+5, two decimals ctrl+shift+1. New sheet tab: shift+f11. Download as Excel or PDF: File > Download.",
    ],
    "google slides": [
        "Changes save by themselves. New presentation: open \"https://slides.new\". Click inside a box before typing, escape leaves it. Menus by name: alt+slash, type the command, enter.",
        "New slide: ctrl+m. Duplicate slide: click it in the left list, ctrl+d. Layout: Slide > \"Apply layout\". Theme: Slide > \"Change theme\". Picture: Insert > Image.",
        "Present / slide show: ctrl+f5, escape ends it. Download as PowerPoint or PDF: File > Download.",
    ],
    "outlook": [
        "Never send unless the user asked. New mail: ctrl+n (in the Mail view), type the address in To, tab to Subject, tab to the text. An unsent mail stays in Drafts.",
        "Mail view ctrl+1, calendar ctrl+2. New event / meeting: ctrl+2, then ctrl+n, fill it in, click @\"Save\" (inviting people sends mail: only if asked).",
        "Reply ctrl+r, reply all ctrl+shift+r, forward ctrl+f (it does NOT search). Search: click the search box at the top, type, enter.",
        "Mark as unread: ctrl+u. Attach a file: Insert > \"Attach file\". Delete only if asked: it goes to Deleted Items.",
    ],
    # ------------------------------------------------------------------ chat
    "discord": [
        _CHAT,
        "Go to a channel, server or person: ctrl+k, type the name, enter. Search in the current channel: ctrl+f. All shortcuts: ctrl+slash.",
        "In a call: mute ctrl+shift+m, deafen ctrl+shift+d. Joining a voice channel happens on one click: only if asked.",
    ],
    "whatsapp": [
        _CHAT,
        "Open a chat: ctrl+f, type the person or group, click the row under Chats. New chat: ctrl+n. If a QR code shows, the user must link the phone: ask.",
        "Send a file or photo: the attach button beside the message box, pick the kind, alt+n, full path, click @\"Open\"; a preview opens, its send button sends.",
    ],
    "telegram": [
        _CHAT,
        "Open a chat: click @\"Search\" above the chat list, type the name, enter. Search inside the chat: ctrl+f. Saved Messages (notes to yourself): ctrl+0.",
        "Attach a file: ctrl+o, alt+n, full path, click @\"Open\". The up arrow in an empty box EDITS your last message. Do not press ctrl+l (locks) or ctrl+r in the box (records).",
    ],
    "slack": [
        _CHAT,
        "Go to a channel or person: ctrl+k, type the name, enter. Search in the open conversation: ctrl+f. New message: ctrl+n. Unread: ctrl+shift+a, threads ctrl+shift+t.",
        "Attach / upload a file: ctrl+o, alt+n, full path, click @\"Open\". Status: ctrl+shift+y.",
    ],
    "ms-teams": [
        _CHAT,
        "Search: ctrl+e. Go to a chat or channel: ctrl+g, type the name, enter. New chat: ctrl+n. Message box: ctrl+r. Attach a file: alt+shift+o. Calendar: ctrl+3.",
        "In a meeting: mute ctrl+shift+m, camera ctrl+shift+o, share the screen ctrl+shift+e, leave ctrl+shift+h. Join, share or leave only if asked.",
    ],
    "zoom": [
        "Starting or joining a meeting turns to other people at once: only if asked, and check the preview (microphone, camera) before Join. Chat: enter SENDS.",
        "In a meeting: mute alt+a, camera / video alt+v, chat alt+h, participants alt+u, raise hand alt+y, record on this PC alt+r, leave alt+q. If keys do nothing, click the meeting window first.",
        "Share the screen: click @\"Share\" in the bottom bar, pick the screen or window, click @\"Share\". The bar hides: move over the bottom of the window to show it.",
    ],
    # ------------------------------------------------------------ music, media
    "spotify": [
        "Search: ctrl+k, type the song, artist or playlist, enter. space pauses only when no text box is active. Play: use the round Play button of the result; done when the bottom bar shows the title and a Pause button.",
        "Shuffle ctrl+s, repeat ctrl+r, like the song alt+shift+b, queue alt+shift+q, liked songs alt+shift+s, home alt+shift+h.",
    ],
    "vlc": [
        "Open a file: ctrl+o, alt+n, full path, click @\"Open\". Keys need the main window in front: space = play / pause, s = stop, f = full screen (escape leaves it).",
        "Jump to a time: ctrl+t, type it, click @\"Go\". Skip: alt+right 10 seconds, ctrl+right 1 minute. Volume ctrl+up / ctrl+down, mute m. Speed: Playback > Speed.",
        "Subtitles: v changes the track; load a file: Subtitle > \"Add Subtitle File...\". Audio track: b. Picture of the frame: shift+s. Playlist: ctrl+l.",
        "Convert / save a video as another format: ctrl+r, click @\"Add\", pick the file, click @\"Convert / Save\", choose profile and destination, click @\"Start\"; the time bar runs until it is finished.",
    ],
    # ----------------------------------------------------------- notes, design
    "notion": [
        "Pages save by themselves. Blocks: type \"/\" and the block name (/table, /to-do, /heading), then enter. New line inside a block: shift+enter. Escape closes a menu.",
        "Find or go to a page: ctrl+p, type the name, enter. New page: ctrl+n. Find in the page: ctrl+f. Back: ctrl+[",
        "Heading: ctrl+shift+1, 2 or 3; to-do checkbox ctrl+shift+4. Turn a block into another: type /turn.",
    ],
    "obsidian": [
        "Notes save by themselves. Any command: ctrl+p, type its name, enter (the list shows its shortcut). On the start window open the vault first.",
        "New note: ctrl+n, then type the title. Open or find a note: ctrl+o, type the name, enter. Search in all notes: ctrl+shift+f. Reading / editing view: ctrl+e.",
    ],
    "figma": [
        "Files save by themselves. Any command: ctrl+k, type its name, enter. One-letter tools need the canvas: press escape first when a text is being edited.",
        "Draw: press f (frame), r (rectangle) or t (text), then drag or click on the canvas. Exact size, position and color: type in the right panel. See everything: shift+1.",
        "Export: select the layer, add a setting under Export in the right panel, pick PNG or PDF, click the \"Export ...\" button there. ctrl+shift+e exports all layers that have settings.",
    ],
    "canva": [
        "Designs save by themselves. Press escape until nothing is being typed before using keys. Items with a crown or price are paid: never buy, pick a free one.",
        "Add text: t. Rectangle r, circle c. Find anything (photos, elements, pages): type \"/\" on the canvas, then the name.",
        "Download / export: Share > Download, pick the file type (PNG, \"PDF Standard\", \"MP4 Video\") and the pages, click @\"Download\"; the file lands in Downloads.",
    ],
    # ------------------------------------------------------------------ games
    "steam": [
        "Tabs at the top: Store, Library, Community. Buying, adding to the cart, trading or accepting an agreement: only the user. Steam's buttons often have no names: go by the screenshot.",
        "Play or install an owned game: Library, type the name in the search box at the left, click the game, then Play or Install. Progress: Downloads at the bottom.",
    ],
    # --------------------------------------------------------------- browsers
    "chrome": [
        "Go to a known site: open \"https://...\". The tab in front may hold the user's work: open a new tab (ctrl+t) instead of replacing it. Escape closes popups and suggestion lists.",
        "Find a word on the page: ctrl+f, type, enter = next match; the box shows how many (0/0 = none). Escape closes it.",
        "Tabs: new ctrl+t, next ctrl+tab, first to eighth ctrl+1 to ctrl+8, last ctrl+9, reopen the closed one ctrl+shift+t. Private / incognito window: ctrl+shift+n.",
        "Downloads: ctrl+j. History: ctrl+h. Bookmark this page: ctrl+d; bookmark manager ctrl+shift+o. Print or save as PDF: ctrl+p. Zoom: ctrl+0 = normal. Reload: f5.",
    ],
    "firefox": [
        "Go to a known site: open \"https://...\". The tab in front may hold the user's work: open a new tab (ctrl+t) instead of replacing it. Escape closes popups and suggestion lists.",
        "Find a word on the page: ctrl+f, type, enter = next match; the bar shows how many. Escape closes it.",
        "Tabs: new ctrl+t, next ctrl+tab, reopen the closed one ctrl+shift+t. Private window: ctrl+shift+p. Screenshot of the page: ctrl+shift+s.",
        "Downloads: ctrl+j. History: ctrl+h (a panel at the side). Bookmark this page: ctrl+d. Print or save as PDF: ctrl+p. Reload: f5.",
    ],
    # ---------------------------------------------------------------- Windows
    "explorer": [
        "Act in the file list, not the search box: click @\"file name\" once, then the key. Go to a folder: open \"Documents\\Folder\". Up one level: alt+up, back: alt+left.",
        "Rename: click @\"file name\", f2, type the full new name with its extension, enter. Undo a rename, move or delete: ctrl+z.",
        "New folder: ctrl+shift+n, type the name, enter (makes folders only; for a text file use Notepad and save it there). Delete only if asked: press delete (Recycle Bin), never shift+delete.",
        "Zip: click @\"folder\" right, then 7-Zip > \"Add to <folder>.zip\" if shown, else \"Compress to\" > \"ZIP file\". Unzip: click the zip right, \"Extract All...\".",
        "Size, date and details of a file or folder: click it, alt+enter opens Properties; escape closes it. Preview pane: alt+p. Hidden files: View > Show > Hidden items.",
        "Find a file by name when the folder is unknown: ctrl+f, type part of the name, enter, wait for the bar to finish. Sort by date or size: Sort button. Copy the path: ctrl+shift+c.",
    ],
    "settings": [
        "Prefer a direct page (open \"ms-settings:...\") or the search box to clicking through. Then look: the switch or value on the page itself shows whether it is done. No Save button: changes count at once.",
        "Page not known: click @\"Find a setting\", type a word, pick a result.",
    ],
    "clock": [
        "Pick Timer, Alarm, Stopwatch or World clock at the left. They work with the app closed or the PC locked, not while it sleeps: say so if the time is long.",
        "Timer / countdown: Timer, use a preset or the + button at the bottom right, set hours, minutes, seconds, save, then press its start button; done when the time counts down.",
        "Alarm: the + button at the bottom right, set the hour and minutes (check AM / PM), name, days, save; done when the new alarm is in the list and its switch is on.",
    ],
    "snippingtool": [
        "Screenshot of a part: press win+shift+s, drag on the screen; it goes to the clipboard. A mode at the top of the overlay takes the whole screen or a window without dragging.",
        "Save the screenshot: in Snipping Tool ctrl+s, alt+n, full path, click @\"Save\". New one: ctrl+n. Copy the text in a picture: win+shift+t.",
        "Record the screen: win+shift+r, choose the part, Start; stop with the button in the bar at the top. The mp4 is in Videos\\Screen Recordings.",
    ],
    "calculator": [
        "Type the whole sum on the keyboard and press enter, then read the display. Standard mode counts from left to right (2+3*4 gives 20): use Scientific (alt+2) for mixed sums.",
        "Change mode: alt+1 Standard, alt+2 Scientific. Graphing, Programmer, Date calculation, currency, length, weight...: click @\"Open Navigation\", pick it; then read which mode the title shows.",
    ],
    "mspaint": [
        "Open Windows Paint with `open \"Paint\"` (never web Paint clones). Draw/paint pictures on the canvas with `paint.draw '{\"ops\":[...]}'` (0-100 coords: color, poly with fill:true, circle, ellipse, arc, line; or `paint.draw \"rocket\"` for a rocket ship).",
        "Resize or canvas size: click @\"Resize and skew\", pick Pixels, untick Maintain aspect ratio when both sizes are given, type Horizontal and Vertical, click @\"OK\".",
        "Open a picture: ctrl+o, alt+n, full path, click @\"Open\". Save: ctrl+s; as a new picture: File > \"Save as\", alt+n, full path, click @\"Save\".",
        "Write text: click @\"Text\", drag a box on the canvas, type, then click outside the box.",
    ],
    "notepad": [
        "It reopens the last tabs: press ctrl+n for an empty one before typing, never overwrite what is there.",
        "Save: ctrl+s, alt+n, full path ending in .txt, click @\"Save\"; done when the dot on the tab is gone. Find ctrl+f, replace ctrl+h.",
    ],
}
