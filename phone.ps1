# Use Echo from your iPhone: shares the bridge inside your Tailscale network and shows a QR code.
# Stop sharing with: .\phone.ps1 --off
$py = @(".venv\Scripts\python.exe", "brain\python\python.exe") | ForEach-Object { Join-Path $PSScriptRoot $_ } |
  Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $py) { throw "Python environment not found in $PSScriptRoot" }
& $py (Join-Path $PSScriptRoot "bridge\phone_link.py") @args
exit $LASTEXITCODE
