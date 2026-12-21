# Launch Echo from this checkout (Intel i5-7500 / HD 630 defaults).
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$env:ECHO_HOME = $root

$cfgDir = Join-Path $env:USERPROFILE ".config\freefall"
$cfg = Join-Path $cfgDir "config.toml"
if (-not (Test-Path $cfg)) {
  New-Item -ItemType Directory -Force -Path $cfgDir | Out-Null
  @"
provider = "anthropic:claude-haiku-5-5"
stt = "parakeet:v3"
live_provider = "local"
grounder = "owl:http://127.0.0.1:8081/v1"
operator = "owl:http://127.0.0.1:8081/v1"
"@ | Set-Content -Path $cfg -Encoding utf8
  Write-Host "Wrote $cfg"
}
$env:ECHO_PLAN_CLOUD = "always"
$env:ECHO_PLAN_CLOUD_WIDTH = "960"
$env:ECHO_LIVE_WITH_LOCAL_VOICE = "1"
$env:FREEFALL_STT = "parakeet:v3"
$env:FREEFALL_OPERATOR = "owl:http://127.0.0.1:8081/v1"

$venvPyw = Join-Path $root ".venv\Scripts\pythonw.exe"
if (Test-Path $venvPyw) { $env:ECHO_PYTHON = (Join-Path $root ".venv\Scripts\python.exe") }

$exe = Join-Path $root "app\Echo.exe"
if (-not (Test-Path $exe)) {
  $exe = Join-Path $root "clients\target\release\echo.exe"
}
if (-not (Test-Path $exe)) {
  throw "Echo.exe not built. From this folder run: cargo build --release -p freefall-windows --bin echo"
}

Start-Process -FilePath $exe
Write-Host "Started $exe (ECHO_HOME=$root)"
