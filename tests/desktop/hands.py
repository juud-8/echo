"""Plays the user at the PC: clicks a control by its name, types, presses keys.

The input has no mark of Echo's on it, so Echo's driver takes it for the user's own, as it must
for "watch me ..." and "show me how to ...". Uses PowerShell's UI Automation: nothing to install.
"""

import json
import subprocess

_CODE = r"""
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing
Add-Type -Namespace T -Name U -MemberDefinition @'
[DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr c);
[DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
[DllImport("user32.dll")] public static extern void mouse_event(uint f, int x, int y, uint d, UIntPtr e);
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
foreach ($step in ($input | Out-String | ConvertFrom-Json)) {
  $what, $arg = $step[0], $step[1]
  if ($what -eq 'wait') { Start-Sleep -Milliseconds ([int]$arg) }
  elseif ($what -eq 'keys') { [Windows.Forms.SendKeys]::SendWait($arg); Start-Sleep -Milliseconds 250 }
  elseif ($what -eq 'look') {
    $b = New-Object Drawing.Bitmap 3840, 2160; $g = [Drawing.Graphics]::FromImage($b); $g.CopyFromScreen(0, 0, 0, 0, $b.Size); $b.Save($arg); $g.Dispose(); $b.Dispose()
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
