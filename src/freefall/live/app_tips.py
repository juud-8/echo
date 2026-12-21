"""Curated Windows per-app tips for Echo (Gemini Live and Holo4).

Keys match ``freefall.live.skills.program()`` outputs on Windows (lowercase
executable stem without ``.exe``). Every tip line is under 160 characters,
passes ``freefall.live.skills.clean()`` without tripping ``UNSAFE``, and uses
only key names accepted by ``holo.py``, ``commands.py``, and the Windows Rust
client ``clients/windows/src/keys.rs`` (notably ``forwarddelete`` for the
Windows Delete key, avoiding ``delete`` which maps to Backspace in ``keys.rs``).

Merge with existing seed tips via ``BUILTINS | APP_TIPS`` (or query
``APP_TIPS.get(skills.program(front_program), [])``).
"""

from __future__ import annotations

APP_TIPS: dict[str, list[str]] = {
    # Adobe Premiere Pro 2026 (Adobe Premiere Pro.exe, v26.2.2)
    "adobe premiere pro": [
        "Panels: shift+1 Project, shift+2 Source, shift+3 Timeline, shift+4 Program Monitor, shift+5 Effect Controls, shift+7 Effects.",
        "Undo: ctrl+z. Redo: ctrl+shift+z. Save project: ctrl+s. Confirm save when asterisk disappears from the top title bar.",
        "Fastest razor cut at playhead: focus Timeline (shift+3), press ctrl+k (targeted tracks) or ctrl+shift+k (all tracks). No click needed.",
        "Confirm cut: a vertical split line appears across the clip at the blue playhead in the Timeline.",
        "Tools: press v for Selection tool, c for Razor tool. Always press v again after using Razor so clicks select instead of cutting.",
        "Ripple delete (remove selected clip and close gap): press shift+forwarddelete or Edit > Ripple Delete. Confirm later clips shift left.",
        "Lift delete (leave gap): select clip and press forwarddelete or backspace. Confirm empty gap remains on track.",
        "Playback and frame step: space plays or pauses; j, k, l shuttle reverse, stop, forward; left or right steps 1 frame; shift+left or shift+right steps 5.",
        "Jump playhead: home goes to sequence start, end to sequence end, up and down jump to previous and next edit points.",
        "Exact timecode jump: click blue timecode at top-left of Timeline, type digits (e.g. 000500 for five seconds), press enter. Confirm playhead moves.",
        "Scale or Position: select clip in Timeline, press shift+5 (Effect Controls), expand Motion, click the blue number next to Scale or Position, type value, enter.",
        "Avoid dragging Effect Controls scrubbers: single-click the blue numeric readout, type the exact number, press enter, and verify change in Program Monitor.",
        "Lumetri Color (exposure and saturation): open Window > Lumetri Color (or Window > Workspaces > Color), then expand Basic Correction.",
        "Adjust Lumetri Exposure or Saturation: click the blue value to the right of the slider, type number (Saturation neutral is 100), press enter.",
        "Confirm color edit: verify the new number in Lumetri Color and visible brightness or color shift in Program Monitor.",
        "Add sequence marker: press ctrl+shift+a to deselect clips, then press m at playhead. Press m again on the marker to edit Name or Comments.",
        "Confirm marker: a small green marker icon appears in the Timeline ruler above the playhead.",
        "Export still frame (no default Windows hotkey): click the Camera icon (Export Frame) at bottom of Program Monitor, set Name, Format, Path, click OK.",
        "If Camera icon is hidden on Program Monitor: click the plus (+) Button Editor at bottom-right of Program Monitor and drag the Camera icon onto the bar.",
        "Render and export video: press ctrl+m (File > Export > Media) to open Export mode. Verify File Name, Location, Format, Preset, then click Export.",
        "Confirm export: watch the encoding progress bar reach completion and wait for the dialog to close before calling done.",
        "Reset a messed-up layout: Window > Workspaces > Reset to Saved Layout. Deselect all clips with ctrl+shift+a.",
    ],
    # Adobe Photoshop 2026 (Photoshop.exe, v27.10)
    "photoshop": [
        "Fastest universal search: press ctrl+f to open Discover panel. Type any menu command, tool, or Quick Action (like Select Subject) and click it.",
        "Undo and Redo: ctrl+z steps backward, ctrl+shift+z steps forward. Open Window > History to inspect or jump back multiple states.",
        "Save document: ctrl+s saves PSD; ctrl+alt+s opens Save a Copy (fastest way to save a PNG or JPEG copy). Confirm asterisk clears on document tab.",
        "Essential panels: f7 toggles Layers, Window > Properties shows active layer or adjustment controls, Window > Adjustments lists adjustment presets.",
        "Crop image: press c for Crop tool, adjust corner handles or set ratio in top Options bar, then press enter to commit (escape cancels).",
        "Confirm crop: crop overlay vanishes and canvas dimensions shrink; verify final pixels in Image > Image Size (ctrl+alt+i).",
        "Select Subject: open Select > Subject (or click Select Subject in top Options bar when a selection tool is active, or use ctrl+f Discover).",
        "Confirm selection: animated dashed marching-ants outline surrounds the subject. Press ctrl+d to Deselect or ctrl+shift+i to Invert Selection.",
        "Add adjustment layer (non-destructive): Layer > New Adjustment Layer > Hue & Saturation, Exposure, Brightness & Contrast, Curves, Levels, or Black & White.",
        "Alternative adjustment layer: click the half-filled circle icon at bottom of Layers panel (f7) and pick an adjustment, then edit values in Properties.",
        "Confirm adjustment layer: a new named adjustment layer with a white mask appears in Layers (f7) and the canvas updates immediately.",
        "Adjustment numbers: click numeric boxes in Properties (not sliders), press ctrl+a, type exact value, press enter for repeatable results.",
        "Text tool: press t, click canvas, type text, then press ctrl+enter to commit. Plain enter inserts a newline instead of committing.",
        "Resize image or canvas: ctrl+alt+i opens Image Size, ctrl+alt+c opens Canvas Size. Click Width or Height box, type value, click OK.",
        "Transform and layers: ctrl+t starts Free Transform (press enter to commit, escape to cancel); ctrl+j duplicates active layer; v selects Move tool.",
        "Quick edits: ctrl+i inverts colors; Image > Mode > Grayscale converts to grayscale; Image > Image Rotation > Flip Canvas Horizontal flips image.",
        "Export As: use File > Export > Export As (recent builds may omit default shortcut). Choose Format, Quality, Width, click Export, choose path, Save.",
        "Quick PNG export: File > Export > Quick Export as PNG opens a direct Save dialog with fewer clicks than Export As.",
        "Confirm export: wait for the Export dialog to close and verify the new file exists if a folder window is open.",
        "Fit canvas in view: ctrl+0 fits on screen, ctrl+1 shows actual size. Press escape to exit modal tool states.",
    ],
    # Adobe After Effects 2026 (AfterFX.exe, v26.3)
    "afterfx": [
        "Undo and Redo: ctrl+z undo, ctrl+shift+z redo. Save project: ctrl+s. Confirm save when asterisk disappears from the top window title.",
        "Compositions and media: ctrl+n New Composition, ctrl+k Composition Settings, ctrl+i Import File, ctrl+y New Solid, ctrl+alt+shift+t New Text Layer.",
        "Reveal layer transform properties: select layer in Timeline, press p Position, s Scale, r Rotation, t Opacity, a Anchor Point. Add shift to reveal multiple.",
        "Set keyframe at playhead (CTI): select layer, press alt+shift+p, alt+shift+s, alt+shift+r, alt+shift+t, or alt+shift+a (or click stopwatch once).",
        "Confirm keyframe: stopwatch icon turns blue and a diamond keyframe appears at the blue Current Time Indicator (CTI) in Timeline.",
        "Inspect and jump keyframes: press u to show all keyframed properties (press u twice for all modified properties); press j (previous) and k (next).",
        "Edit property values accurately: click the blue numeric value in Timeline or Effect Controls, type the exact number, press enter. Avoid dragging scrubbers.",
        "Pre-compose layers: select target layer(s) in Timeline, press ctrl+shift+c (or Layer > Pre-compose), type New composition name, press enter.",
        "In Pre-compose dialog: choose Move all attributes into the new composition when wrapping effects, then click OK. Confirm pre-comp icon replaces layers.",
        "Split layer at playhead: select layer and press ctrl+shift+d (Edit > Split Layer). Confirm two layer bars split cleanly at CTI.",
        "Delete selected layer or keyframe: press forwarddelete or backspace. Duplicate selected layer: ctrl+d.",
        "Playhead navigation: home jumps to comp start, end to comp end, pageup steps 1 frame back, pagedown steps 1 frame forward.",
        "Exact timecode jump: click the blue timecode readout at top-left of Timeline, type digits (e.g. 000300 for three seconds), press enter.",
        "Preview playback: press space to start or stop RAM preview. Press b to set Work Area start and n to set Work Area end at CTI.",
        "Save single still frame: press ctrl+alt+s (Composition > Save Frame As > File). This opens Render Queue with a single-frame item.",
        "Finish Save Frame As: in Render Queue click Output Module to confirm PNG or Photoshop format, click Output To to set path, then click Render.",
        "Render composition: press ctrl+m (Composition > Add to Render Queue), verify Output Module and Output To path, then click Render button.",
        "Confirm render finished: Render Queue status changes to Done and progress bar completes.",
        "Panel shortcuts: ctrl+0 Project, f3 Effect Controls, ctrl+5 Effects & Presets, ctrl+alt+0 Render Queue. Reset layout via Window > Workspace.",
        "If Effects & Presets is open (ctrl+5), click its search box and type the effect name instead of browsing folders.",
    ],
    # OBS Studio 31+ / 32.1.2 (obs64.exe, v32.1.2)
    "obs64": [
        "Start or Stop Recording has NO default hotkey: click Start Recording in the Controls dock (bottom-right). Never assume a keyboard shortcut exists.",
        "Confirm recording started: button changes to Stop Recording, a red dot appears at bottom-right status bar, and the REC timer counts up.",
        "Stop recording: click Stop Recording in Controls dock. Confirm button reverts to Start Recording and REC timer stops (status bar flashes output path).",
        "Never click Start Streaming unless the user explicitly asks to stream live; Start Recording is directly below Start Streaming in Controls.",
        "Switch active scene: click the scene name in the Scenes dock (bottom-left). Confirm highlight moves to that scene and preview canvas updates.",
        "Check Studio Mode first: if two canvases (Preview on left, Program on right) appear, clicking a scene only loads Preview; click Transition to take it live.",
        "Main docks on screen: Scenes, Sources, Audio Mixer, Scene Transitions, and Controls. Restore missing docks via Docks menu or Docks > Reset UI Layout.",
        "Add or remove a source: click plus (+) at bottom of Sources dock to add Display Capture, Window Capture, Image, or Text; forwarddelete removes selected.",
        "Toggle source visibility or lock: click the eye icon next to a source in Sources dock to hide or show it; padlock icon prevents accidental moves.",
        "Transform selected source cleanly: ctrl+f Fit to screen, ctrl+d Center to screen, ctrl+s Stretch to screen, ctrl+r Reset transform.",
        "Precise source position, size, or crop: select source and press ctrl+e to open Edit Transform dialog; type exact numbers instead of dragging handles.",
        "Reorder sources: select source in Sources dock and press ctrl+up or ctrl+down (or click up and down arrows below Sources). Arrow keys nudge on canvas.",
        "Audio Mixer: click the speaker icon under a source to mute or unmute (red X confirms muted). Click three-dots icon for Filters or Advanced Audio.",
        "Settings dialog: click Settings in Controls dock (or File > Settings). Key tabs: Output (Recording Path, Format), Video (Canvas, Scaled, FPS), Hotkeys.",
        "If OBS asks Run in Safe Mode or Run in Normal Mode (or Launch Normally) on startup, click Run in Normal Mode or Launch Normally first.",
        "Confirm Settings change: click Apply then OK. If only inspecting Settings, click Cancel (not escape) and write done with the values in the same reply.",
        "Undo and Redo scene or source edits: ctrl+z undo, ctrl+shift+z redo (supported in OBS 31 and 32).",
        "Open recorded files folder: click File > Show Recordings to verify newly created recordings in File Explorer.",
    ],
    # Microsoft Edge (msedge.exe, v159)
    "msedge": [
        "Fastest way to open a known website: use Echo open with the full URL instead of typing in the address bar.",
        "Focus address bar: press ctrl+l or alt+d, type URL or search query, press enter. Confirm address bar URL and tab title update.",
        "Tabs: ctrl+t opens a new tab, ctrl+w closes current tab, ctrl+shift+t reopens the last closed tab.",
        "Switch tabs: ctrl+tab next tab, ctrl+shift+tab previous tab, ctrl+1 through ctrl+8 jump to tab by position, ctrl+9 jumps to last tab.",
        "History navigation: alt+left goes Back, alt+right goes Forward, ctrl+r or f5 reloads page, escape stops page loading.",
        "Find text on page: press ctrl+f, type text, press enter for next match or shift+enter for previous, escape closes find bar. Confirm match count.",
        "Scroll reliably: click page body if needed, then press pagedown or space (down), pageup or shift+space (up), home (top), end (bottom).",
        "Cycle focus between web page, address bar, and toolbars: press f6 (shift+f6 reverses).",
        "Zoom controls: ctrl+0 resets zoom to default, ctrl+- zooms out. To zoom in, press alt+f (Settings and more menu) and click plus (+) on Zoom row.",
        "Useful Edge pages: ctrl+j opens Downloads, ctrl+h opens History, ctrl+shift+o opens Favorites. Press alt+f for Settings and more menu.",
        "Edit form fields cleanly: click field, ctrl+a selects all, type replacement text. Undo typing with ctrl+z, redo with ctrl+y.",
        "Dismiss popups or autocomplete dropdowns: press escape. Confirm page content matches target before calling done.",
        "New window or InPrivate window: ctrl+n opens a new window, ctrl+shift+n opens a new InPrivate window.",
    ],
    # Visual Studio Code (Code.exe, v1.149)
    "code": [
        "Fastest route for almost any action: press ctrl+shift+p or f1 to open Command Palette, type the command name, press enter. Avoid menu hunting.",
        "Open any workspace file quickly: press ctrl+p (Quick Open), type partial filename, press enter. Confirm matching file tab opens at top.",
        "Save file: press ctrl+s (ctrl+shift+s for Save As). Confirm the white unsaved dot on the editor tab disappears.",
        "After opening VS Code, wait until its window loads before pressing ctrl+n; save directly to the full path instead of running Open Folder first.",
        "Create a new file directly in VS Code (ctrl+n, type each line separated by press enter, ctrl+s, full path, click Save). Never put newline in type.",
        "Undo and Redo: ctrl+z undo, ctrl+y or ctrl+shift+z redo.",
        "Go to Line or Symbol: press ctrl+g, type line number, press enter. Press ctrl+shift+o to jump to a function or class symbol in current file.",
        "Find and Replace: ctrl+f find in file, ctrl+h replace in file, ctrl+shift+f Search across workspace. Press escape to close the find box.",
        "Sidebar views: ctrl+shift+e Explorer, ctrl+shift+f Search, ctrl+shift+g Source Control, ctrl+shift+d Run and Debug, ctrl+shift+x Extensions.",
        "Toggle primary sidebar visibility: press ctrl+b. Confirm file tree or panel appears on the left.",
        "Open or toggle Integrated Terminal: press ctrl+shift+p, type View: Toggle Terminal (or Terminal: Create New Terminal), press enter.",
        "Confirm terminal is open: look for TERMINAL tab and command prompt in the bottom panel (also reachable via Terminal > New Terminal menu).",
        "Run or Debug: press f5 (Start Debugging), ctrl+f5 (Run Without Debugging), shift+f5 (Stop). Confirm output appears in TERMINAL or DEBUG CONSOLE.",
        "Run Python without debugger picker: click Run Python File (play icon) or ctrl+shift+p then Python: Run Python File in Terminal. Never type in Terminal.",
        "Manage editor tabs: ctrl+n new untitled file, ctrl+w close active tab, ctrl+shift+t reopen closed tab, ctrl+tab switch open tabs.",
        "Navigate cursor history: alt+left goes Back to previous edit location, alt+right goes Forward.",
        "Open Settings safely: press ctrl+shift+p, type Preferences: Open User Settings, press enter (or File > Preferences > Settings).",
        "Check syntax or lint errors: press ctrl+shift+m to toggle the Problems panel at the bottom and confirm zero errors.",
    ],
}

# Convenience alias matching skills.py naming style.
TIPS = APP_TIPS

# Echo: Neon's Brief-12 additions (Photoshop dialogs, Premiere project setup,
# Explorer renames), verified against Adobe and Microsoft docs.
from .app_tips_add import APP_TIPS_ADD as _ADD  # noqa: E402

for _app, _tips in _ADD.items():
    APP_TIPS.setdefault(_app, [])
    APP_TIPS[_app] = list(APP_TIPS[_app]) + [t for t in _tips if t not in APP_TIPS[_app]]
