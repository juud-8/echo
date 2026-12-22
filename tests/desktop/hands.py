"""Plays the user at the PC: clicks a control by its name, types, presses keys.

The input has no mark of Echo's on it, so Echo's driver takes it for the user's own, as it must
for "watch me ..." and "show me how to ...". Uses PowerShell's UI Automation: nothing to install.
"""

import json
import re
import subprocess

_CODE = r"""
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing
Add-Type -Namespace T -Name U -MemberDefinition @'
[DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr c);
[DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
[DllImport("user32.dll")] public static extern void mouse_event(uint f, int x, int y, uint d, UIntPtr e);
[DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
'@
[void][T.U]::SetThreadDpiAwarenessContext([IntPtr](-4))
$A = [Windows.Automation.AutomationElement]
function Find-Control($root, $name) {
  $c = New-Object Windows.Automation.PropertyCondition($A::NameProperty, $name)
  for ($i = 0; $i -lt 20; $i++) {
    foreach ($e in $root.FindAll('Descendants', $c)) { if (-not $e.Current.BoundingRectangle.IsEmpty -and $e.Current.ControlType.ProgrammaticName -ne 'ControlType.Text') { return $e } }
    Start-Sleep -Milliseconds 150
  }
}
function Find-Window($part) {
  $A::RootElement.FindAll('Children', [Windows.Automation.Condition]::TrueCondition) | Where-Object { $_.Current.Name -like ('*' + $part + '*') } | Select-Object -First 1
}
# What a person sees: the control with that name, or one whose name has it, in this window or a menu of its program. Nowhere else.
function Find-Seen($win, $name) {
  $owner = $win.Current.ProcessId
  for ($i = 0; $i -lt 6; $i++) {
    $menus = $A::RootElement.FindAll('Children', [Windows.Automation.Condition]::TrueCondition) | Where-Object { $_.Current.ProcessId -eq $owner -and $_.Current.ClassName -match 'Popup|#32768|DropDown' }
    $near = $null
    foreach ($root in @($menus) + @($win)) {
      if (-not $root) { continue }
      foreach ($e in $root.FindAll('Descendants', [Windows.Automation.Condition]::TrueCondition)) {
        $c = $e.Current
        if (-not $c.Name -or $c.IsOffscreen -or $c.BoundingRectangle.IsEmpty -or $c.ControlType.ProgrammaticName -match 'Text$|Window$|Pane$') { continue }
        if ($c.Name -eq $name) { return $e }
        if (-not $near -and ($c.Name -like ('*' + $name + '*') -or ($c.Name.Length -gt 3 -and $name -like ('*' + $c.Name + '*')))) { $near = $e }
      }
    }
    if ($near) { return $near }
    Start-Sleep -Milliseconds 250
  }
}
function In-Front($win) {
  $f = $A::FromHandle([T.U]::GetForegroundWindow())
  $f.Current.ProcessId -eq $win.Current.ProcessId -and $f.Current.ClassName -ne 'Progman'
}
foreach ($step in ($input | Out-String | ConvertFrom-Json)) {
  $what, $arg = $step[0], $step[1]
  if ($what -eq 'wait') { Start-Sleep -Milliseconds ([int]$arg) }
  elseif ($what -eq 'keys') { [Windows.Forms.SendKeys]::SendWait($arg); Start-Sleep -Milliseconds 250 }
  elseif ($what -eq 'look') {
    $b = New-Object Drawing.Bitmap 3840, 2160; $g = [Drawing.Graphics]::FromImage($b); $g.CopyFromScreen(0, 0, 0, 0, $b.Size); $b.Save($arg); $g.Dispose(); $b.Dispose()
  }
  elseif ($what -eq 'write') {
    $win = Find-Window $step[2]
    if (-not $win -or -not (In-Front $win)) { "$($step[2]) is not in front, nothing typed"; exit 1 }
    [Windows.Forms.SendKeys]::SendWait($arg); Start-Sleep -Milliseconds 250
  }
  elseif ($what -eq 'point') {
    $win = Find-Window $step[2]; $how = $step[3]
    if (-not $win) { "no window $($step[2])"; exit 1 }
    $e = Find-Seen $win $arg
    if (-not $e) { "the user could not find $arg in $($step[2])"; exit 1 }
    $r = $e.Current.BoundingRectangle
    if ($how -eq 'type') {  # the cursor may be in it already, with the old name selected
      $f = $A::FocusedElement
      if ($f -and $f.Current.ProcessId -eq $win.Current.ProcessId -and $f.Current.ControlType.ProgrammaticName -match $(if ($e.Current.ControlType.ProgrammaticName -match 'Document$') { 'Edit$|Document$' } else { 'Edit$' }) -and $f.Current.BoundingRectangle.IntersectsWith($r)) { continue }
    }
    [void][T.U]::SetCursorPos([int]($r.X + $r.Width / 2), [int]($r.Y + $r.Height / 2)); Start-Sleep -Milliseconds 250
    $down, $up = $(if ($how -eq 'right') { 8, 16 } else { 2, 4 })
    foreach ($n in 1..$(if ($how -eq 'double') { 2 } else { 1 })) { [T.U]::mouse_event($down, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 60; [T.U]::mouse_event($up, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 60 }
    Start-Sleep -Milliseconds 350
  }
  elseif ($what -eq 'click') {
    $win = $A::RootElement.FindAll('Children', [Windows.Automation.Condition]::TrueCondition) | Where-Object { $_.Current.Name -like ('*' + $step[2] + '*') } | Select-Object -First 1
    $e = if ($win) { Find-Control $win $arg }
    if (-not $e) { "no $arg in $($step[2])"; exit 1 }
    $r = $e.Current.BoundingRectangle
    [void][T.U]::SetCursorPos([int]($r.X + $r.Width / 2), [int]($r.Y + $r.Height / 2)); Start-Sleep -Milliseconds 250  # as long as a hand takes
    [T.U]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 60; [T.U]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 350
  }
}
"""


def do(*steps) -> str:
    """("click", name, window), ("keys", SendKeys text), ("wait", ms), ("look", file.png). What went wrong, or ""."""
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _CODE], input=json.dumps([list(map(str, s)) for s in steps]),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=0x08000000)
    return (r.stdout.strip() or r.stderr.strip()[:300]) if r.returncode or r.stdout.strip() else ""


# --- a user who does what Echo's note says ---------------------------------------
_KEYS = {"enter": "{ENTER}", "return": "{ENTER}", "tab": "{TAB}", "esc": "{ESC}", "escape": "{ESC}", "delete": "{DEL}", "home": "{HOME}", "end": "{END}",
         "down": "{DOWN}", "up": "{UP}"} | {f"f{n}": f"{{F{n}}}" for n in range(1, 13)}
_HOLD = {"ctrl": "^", "control": "^", "shift": "+", "alt": "%"}
_PRESS = re.compile(r"\b(?:press|hit)\s+(?:the\s+)?((?:(?:ctrl|control|shift|alt)\s*\+\s*)*)([a-z0-9]+)\b", re.I)
# "Click Four to enter the second digit of 34" is a click: only a step that itself says to type is typing.
_TYPE = re.compile(r"(?:^|[,;:.]\s*|\b(?:and|then)\s+)(?:type|enter|write|fill\s+in)\s+(?!key\b)(.+)", re.I)


def _plain(text: str) -> str:
    return re.sub(r"[+^%~(){}\[\]]", lambda m: "{" + m[0] + "}", text)


def reads(target: str, text: str, window: str, own: str) -> list[tuple]:
    """The hands for one of Echo's steps. `own`: what this user types where Echo leaves it to them ("your name")."""
    steps: list[tuple] = []
    press = _PRESS.search(text)
    key = press and (_KEYS.get(press[2].lower()) or (press[2].lower() if press[1] and len(press[2]) == 1 else None))
    keys = "".join(_HOLD[h.lower()] for h in re.findall(r"[a-z]+", press[1], re.I)) + key if key else ""
    typing = _TYPE.search(_PRESS.sub("", text))
    if typing:
        quoted = re.search(r"[\"'“‘]([^\"'”’]+)[\"'”’]", typing[1])
        bare = re.split(r"\s+(?:in|into|as|for|here|there|and|then|using|with|on)\b|[,.;:]", typing[1])[0].strip()
        what = quoted[1] if quoted else own or bare
        if target:
            steps.append(("point", target, window, "type"))
        steps.append(("write", _plain(what), window))
    elif target:
        how = "right" if re.search(r"right[- ]?click", text, re.I) else "double" if re.search(r"double[- ]?click", text, re.I) else "click"
        if not (keys and not re.search(r"click|select|choose|open|tap", text, re.I)):
            steps.append(("point", target, window, how))
    if keys:
        steps.append(("write", keys, window))
    return steps
