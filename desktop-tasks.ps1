# Echo's desktop tasks: real requests on this desktop, checked by their real results.
#   .\desktop-tasks.ps1                  free: the planner's replies are scripted
#   .\desktop-tasks.ps1 -Live            Claude plans; costs a few cents, uses your saved key
#   .\desktop-tasks.ps1 -Only web_form   some tasks only (names separated by commas)
# Close Echo first, and leave the mouse and keyboard alone while it runs (about 10 minutes).
param([switch]$Live, [string[]]$Only = @(), [string]$Save = "")
$python = @("$PSScriptRoot\.venv\Scripts\python.exe", "$PSScriptRoot\brain\python\python.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $python) { Write-Host "Python for Echo is missing (.venv or brain\python). See the README, Install."; exit 1 }
$options = @()
if ($Live) { $options += "--live" }
if ($Only) { $options += "--only=$($Only -join ',')" }
if ($Save) { $options += @("--save", $Save) }
& $python "$PSScriptRoot\tests\desktop\run.py" @options
exit $LASTEXITCODE
