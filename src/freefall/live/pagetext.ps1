# Echo: the text of the document in the foreground window (a browser page, a PDF,
# a Word document) through UI Automation, the way a screen reader gets it.
param([int]$Max = 400000)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class EchoFG { [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow(); }
"@
$A = [System.Windows.Automation.AutomationElement]
$win = $A::FromHandle([EchoFG]::GetForegroundWindow())
$cond = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)
$doc = $win.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
"TITLE: " + $win.Current.Name
if (-not $doc) { "NO_DOCUMENT"; exit 0 }
$tp = $null
if ($doc.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$tp)) {
  $tp.DocumentRange.GetText($Max)
} else { "NO_TEXT" }
