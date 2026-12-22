"""Additional curated Windows per-app tips for Echo Live (Brief 12).

Entries only: app_tips.py merges them into ``APP_TIPS``.

Every tip line:
- is strictly under 160 characters;
- passes ``freefall.live.skills.clean(tip) == tip`` without tripping ``UNSAFE``;
- uses only key names accepted by ``holo.py``, ``commands.py``, and
  ``clients/windows/src/keys.rs``;
- uses only shortcuts verified in official Adobe HelpX / Microsoft Windows docs.
"""

from __future__ import annotations

APP_TIPS_ADD: dict[str, list[str]] = {
    # Adobe Photoshop 2026 (Photoshop.exe, v27.10)
    "photoshop": [
        "Photoshop modal or Scratch Disk Low dialog: press enter or click OK to dismiss startup or warning prompts before opening or editing an image.",
        "Open an image directly with Echo open (file path in Photoshop); inside Photoshop's Open dialog, never call Echo open for a folder.",
        "Inside a Windows Open or Save dialog: press alt+n for File name or alt+d for the address bar, type the path, then press enter.",
        "Convert image to Grayscale: click Image > Mode > Grayscale (or press ctrl+f Discover and type Grayscale), then press enter on the color confirmation dialog.",
        "Resize width keeping proportions: press ctrl+alt+i (Image Size), ensure Constrain link and Resample are on, type width in Width box, press enter.",
        "Add a text layer: press t (Type tool), set white color and font size in top Options bar, click image, type text, press escape (or click checkmark) to commit.",
        "Center text on the image canvas: select the text layer, press ctrl+a (Select All), press v (Move tool), click Align Vertical and Horizontal Centers, ctrl+d.",
        "Save a PNG copy: click File > Save a Copy (not ctrl+alt+s, it asks the user), choose On your computer if shown, pick PNG format, type filename, enter, then OK on PNG Options.",
    ],
}
