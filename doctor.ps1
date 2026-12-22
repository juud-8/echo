# Check what Echo needs on this PC: speech, voice, keys, ports, driver, clicks, phone.
# Each line that needs something is followed by its fix. Keys are never shown.
$ErrorActionPreference = "Stop"
$env:ECHO_HOME = $PSScriptRoot
$py = @(".venv\Scripts\python.exe", "brain\python\python.exe") | ForEach-Object { Join-Path $PSScriptRoot $_ } |
  Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $py) { throw "Python not found. Make it with: py -3.12 -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e "".[dev,voice,local-stt]""" }
$src = @("src", "freefall-src\src") | ForEach-Object { Join-Path $PSScriptRoot $_ } | Where-Object { Test-Path $_ } | Select-Object -First 1
$env:PYTHONPATH = $src
& $py -m freefall.cli doctor --echo @args
exit $LASTEXITCODE
