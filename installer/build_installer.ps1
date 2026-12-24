# Stage scrubbed Echo runtime files and compile EchoSetup.exe
$ErrorActionPreference = "Stop"

# Everything comes from this repository, except two things that are not in it: the compiled
# clients (cargo build --release in clients\, or $env:ECHO_BIN) and the llama.cpp binaries
# (https://github.com/ggml-org/llama.cpp/releases, Vulkan build, in $env:ECHO_LLAMA).
$pubRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$inst = $PSScriptRoot
$pubBin = if ($env:ECHO_BIN) { $env:ECHO_BIN } else { Join-Path $pubRoot "clients\target\release" }
$llama = if ($env:ECHO_LLAMA) { $env:ECHO_LLAMA } else { Join-Path $pubRoot "local-ai\llama-vk2" }
$version = (Get-Content (Join-Path $pubRoot "bridge\VERSION") -Raw).Trim()
if (-not (Select-String -Path (Join-Path $inst "EchoSetup.iss") -SimpleMatch "MyAppVersion ""$version""" -Quiet)) {
  throw "bridge\VERSION says $version, EchoSetup.iss says something else"
}
$stage = Join-Path $inst "stage"

if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path `
  (Join-Path $stage "app"), `
  (Join-Path $stage "bin"), `
  (Join-Path $stage "bridge"), `
  (Join-Path $stage "freefall-src\src"), `
  (Join-Path $stage "local-ai\llama-vk2"), `
  (Join-Path $stage "installer") | Out-Null

Write-Host "1/6 Staging binaries (Echo.exe, freefall-windows.exe)..."
Copy-Item (Join-Path $pubBin "echo.exe") (Join-Path $stage "app\Echo.exe") -Force
Copy-Item (Join-Path $pubBin "freefall-windows.exe") (Join-Path $stage "bin\freefall-windows.exe") -Force

Write-Host "2/6 Staging embedded Python runtime (excluding caches/user data)..."
$srcPy = "C:\Program Files\Freefall\brain\python"
$dstPy = Join-Path $stage "brain\python"
robocopy $srcPy $dstPy /E /XD __pycache__ /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NC /NS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy brain\python failed ($LASTEXITCODE)" }
# Local speech-to-text (local-ai\stt_server.py) needs these; the Freefall runtime
# does not ship them. Pinned to the versions Echo is tested with.
& (Join-Path $dstPy "python.exe") -m pip install --no-cache-dir --disable-pip-version-check --no-warn-script-location `
  "numpy==2.5.5" "onnxruntime==1.23.2" "onnx-asr==0.13.0" "misaki==0.9.4" "addict==2.4.0" "regex==2026.12.19" | Out-Host
if ($LASTEXITCODE -ne 0) { throw "pip install of the speech packages failed ($LASTEXITCODE)" }
& (Join-Path $dstPy "python.exe") -c "import numpy, onnxruntime, onnx_asr, importlib.util as u; assert u.find_spec('misaki'); print('speech packages OK')"
if ($LASTEXITCODE -ne 0) { throw "the speech packages do not load ($LASTEXITCODE)" }
# Connected tools (src\freefall\connected.py) use the mcp package that the Freefall runtime ships.
& (Join-Path $dstPy "python.exe") -c "import mcp.client.stdio, mcp.client.streamable_http; print('mcp package OK')"
if ($LASTEXITCODE -ne 0) { throw "the mcp package is missing from the staged Python: connected tools would not work ($LASTEXITCODE)" }
# pip's compiled files and its launchers in Scripts hold the path of this folder (the builder's user name); Echo needs neither.
Get-ChildItem $dstPy -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
Get-ChildItem (Join-Path $dstPy "Scripts") -Filter *.exe -ErrorAction SilentlyContinue |
  Where-Object { -not (Test-Path (Join-Path $srcPy "Scripts\$($_.Name)")) } | Remove-Item -Force

Write-Host "3/6 Staging Freefall/Echo brain source..."
robocopy (Join-Path $pubRoot "src") (Join-Path $stage "freefall-src\src") /E /XD __pycache__ /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NC /NS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy freefall-src failed ($LASTEXITCODE)" }

Write-Host "4/6 Staging scrubbed bridge + relocatable paths..."
foreach ($f in @("bridge.py", "first_run.py", "updater.py", "VERSION", "WHATSNEW.txt", "freefall_service.py", "killswitch.py", "local_model.py", "phone_link.py", "panel.py", "saved_jobs.py", "quiet_jobs.py", "project_jobs.py", "skills.py", "connected_tools.py", "tidy.py", "phone_web.py", "screen.py", "tray.py", "echo.ico", "PROTOCOL-NOTES.md")) {
  Copy-Item (Join-Path $pubRoot "bridge\$f") (Join-Path $stage "bridge\$f") -Force
}
Copy-Item (Join-Path $pubRoot "bridge\phone") (Join-Path $stage "bridge\phone") -Recurse -Force
Copy-Item (Join-Path $pubRoot "doctor.ps1") (Join-Path $stage "doctor.ps1") -Force
Copy-Item (Join-Path $pubRoot "phone.ps1") (Join-Path $stage "phone.ps1") -Force
# Make staged freefall_service.py and local_model.py 100% relocatable (no hardcoded C:\ft or C:\Program Files paths)
$ffSvcPath = Join-Path $stage "bridge\freefall_service.py"
$ffSvc = Get-Content $ffSvcPath -Raw -Encoding UTF8
$ffSvc = $ffSvc.Replace(
  'BRAIN_PY = Path(r"C:\Program Files\Freefall\brain\python\python.exe")',
  'BRAIN_PY = ROOT / "brain" / "python" / "python.exe"'
).Replace(
  'CLIENT = Path(os.environ.get("ECHO_CLIENT", r"C:\ft\release\freefall-windows.exe"))',
  'CLIENT = Path(os.environ.get("ECHO_CLIENT", str(ROOT / "bin" / "freefall-windows.exe")))'
)
Set-Content -Path $ffSvcPath -Value $ffSvc -Encoding UTF8 -NoNewline

$lmPath = Join-Path $stage "bridge\local_model.py"
$lm = Get-Content $lmPath -Raw -Encoding UTF8
$lm = $lm.Replace(
  '_MERGED_DIR = ROOT.parent / "release" / "echo-vision-1"',
  '_MERGED_DIR = ROOT / "models" / "echo-vision-1"'
).Replace(
  'STT_PY = ROOT.parent / "freefall-src" / ".venv" / "Scripts" / "python.exe"',
  'STT_PY = ROOT.parent / "brain" / "python" / "python.exe"'
)
Set-Content -Path $lmPath -Value $lm -Encoding UTF8 -NoNewline

Write-Host "5/6 Staging llama-vk2 server runtime + stt_server.py + setup wizard + licenses..."
foreach ($f in @(
  "llama-server.exe", "llama.dll", "llama-common.dll", "llama-server-impl.dll",
  "mtmd.dll", "ggml.dll", "ggml-base.dll", "ggml-vulkan.dll", "libomp.dll",
  "LICENSE-LLVM-OpenMP"
)) {
  $srcF = Join-Path $llama $f
  if (-not (Test-Path $srcF)) { throw "missing $srcF" }
  Copy-Item $srcF (Join-Path $stage "local-ai\llama-vk2\$f") -Force
}
Get-ChildItem $llama -Filter "ggml-cpu-*.dll" | ForEach-Object {
  Copy-Item $_.FullName (Join-Path $stage "local-ai\llama-vk2\$($_.Name)") -Force
}
Copy-Item (Join-Path $pubRoot "local-ai\stt_server.py") (Join-Path $stage "local-ai\stt_server.py") -Force
foreach ($f in @("echo_keys.py", "echo_setup_wizard.py", "models.json")) {
  Copy-Item (Join-Path $inst $f) (Join-Path $stage "installer\$f") -Force
}
Copy-Item (Join-Path $pubRoot "LICENSE") (Join-Path $stage "LICENSE") -Force
foreach ($f in @("CREDITS.md", "NOTICE", "MODEL-CARD.md")) { Copy-Item (Join-Path $pubRoot $f) (Join-Path $stage $f) -Force }
Copy-Item (Join-Path $pubRoot "licenses") (Join-Path $stage "licenses") -Recurse -Force

# Secret / personal-path sanity scan on staged files
$me = [regex]::Escape($env:USERPROFILE)
$badHits = @()
Get-ChildItem $stage -Recurse -Include *.py,*.ps1,*.json,*.md,*.toml,*.txt -File | Where-Object { $_.FullName -notmatch '\\brain\\python\\' } | ForEach-Object {
  $txt = Get-Content $_.FullName -Raw -ErrorAction SilentlyContinue
  if ($txt -match ("$me|" + 'sk-ant-[A-Za-z0-9_-]{12,}|sk-proj-[A-Za-z0-9_-]{12,}|AIzaSy[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{16,}|pair\.info|token\.rotate|ID_PAIR')) {
    $badHits += $_.FullName
  }
}
foreach ($exe in @("app\Echo.exe", "bin\freefall-windows.exe")) {
  $raw = [Text.Encoding]::GetEncoding(28591).GetString([IO.File]::ReadAllBytes((Join-Path $stage $exe)))
  if (($raw + $raw.Replace("`0", "")) -match ("$me|" + 'token\.rotate|pair\.info|Pair phone')) { $badHits += $exe }
}
if ($badHits.Count -gt 0) {
  throw "ABORT: sensitive data found in installer stage: $($badHits -join ', ')"
}

Write-Host "6/6 Compiling EchoSetup.exe with Inno Setup 6..."
$iscc = @(
  "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
  "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
  "C:\Program Files\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "ISCC.exe not found" }

& $iscc (Join-Path $inst "EchoSetup.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC failed ($LASTEXITCODE)" }

$outExe = Join-Path $pubRoot "EchoSetup.exe"
Get-Item $outExe | Select-Object FullName, @{n='MB';e={[math]::Round($_.Length/1MB,2)}}
Remove-Item $stage -Recurse -Force
Write-Host "EchoSetup.exe built and stage cleaned!"
