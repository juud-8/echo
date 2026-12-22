# Use Echo from your iPhone: shares the bridge inside your Tailscale network and shows a QR code.
# Stop sharing with: .\phone.ps1 --off
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Python environment not found: $py" }
& $py (Join-Path $PSScriptRoot "bridge\phone_link.py") @args
exit $LASTEXITCODE
