# SweepPilot installer.
# Builds a private Python 3.12 (a clean standalone build via uv, NOT Anaconda:
# Anaconda's own msvcp140.dll breaks PySide6/Qt), installs the libraries,
# checks they really import, downloads the speech model, makes shortcuts.
# Safe to run again: it repairs or updates.
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot
$root = $PSScriptRoot
$venv = Join-Path $root ".venv"
$venvPy = Join-Path $venv "Scripts\python.exe"
$check = "import PySide6.QtCore, PySide6.QtWidgets, pyqtgraph, numpy, scipy, serial, vosk, sounddevice; print('ok')"

function Fail([string]$msg) {
    Write-Host ""
    Write-Host "SETUP FAILED: $msg" -ForegroundColor Red
    Write-Host "Copy this window's text into a GitHub issue." -ForegroundColor Red
    exit 1
}

function Venv-Works {
    if (-not (Test-Path $venvPy)) { return $false }
    $out = & $venvPy -c $check 2>$null
    return ($LASTEXITCODE -eq 0 -and "$out" -match "ok")
}

Write-Host ""
Write-Host "=== SweepPilot setup ===" -ForegroundColor Cyan

# 1. uv (a small, self-contained Python manager), kept inside this folder
$tools = Join-Path $root ".tools"
$uv = Join-Path $tools "uv.exe"
if (-not (Test-Path $uv)) {
    $sys = Get-Command uv.exe -ErrorAction SilentlyContinue
    if ($sys) {
        $uv = $sys.Source
    } else {
        Write-Host "Getting uv (Python manager) ..."
        $env:UV_INSTALL_DIR = $tools
        $env:UV_NO_MODIFY_PATH = "1"
        try {
            Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
        } catch {
            Fail "could not download uv: $_"
        }
        if (-not (Test-Path $uv)) { Fail "uv did not install into $tools" }
    }
}
Write-Host "uv: $uv"

# 2. throw away an environment that doesn't work (e.g. the old Anaconda-based one)
if ((Test-Path $venv) -and -not (Venv-Works)) {
    $cfg = Join-Path $venv "pyvenv.cfg"
    if (Test-Path $cfg) { Write-Host ("Old environment: " + ((Get-Content $cfg | Select-String "^home") -join " ")) }
    Write-Host "Removing the old environment ..."
    Remove-Item -Recurse -Force $venv -ErrorAction SilentlyContinue
    if (Test-Path $venv) { Fail "could not delete .venv - close SweepPilot (and any window using it) and run install.bat again" }
}

# 3. clean Python 3.12 environment (uv-managed build, never Anaconda)
if (-not (Test-Path $venvPy)) {
    Write-Host "Creating a private Python 3.12 environment (downloads Python once) ..."
    & $uv venv --python 3.12 --python-preference only-managed "$venv"
    if ($LASTEXITCODE -ne 0) { Fail "uv venv failed" }
}

# 4. libraries
Write-Host "Installing libraries ..."
& $uv pip install --python "$venvPy" -r requirements.txt
if ($LASTEXITCODE -ne 0) { Fail "installing the libraries failed" }

# 5. prove they load
Write-Host "Checking the libraries load ..."
& $venvPy -c $check
if ($LASTEXITCODE -ne 0) { Fail "the libraries installed but do not load (see the error above)" }

Write-Host "Checking the plan reader ..."
$t = & $venvPy tests\test_plan.py 2>&1
$t | Select-String -Pattern "FAIL|ALL PASSED" | ForEach-Object { Write-Host "  $_" }
if ($LASTEXITCODE -ne 0) { Fail "plan reader self-test failed" }

# 6. speech model (not fatal)
Write-Host "Downloading the offline speech model (~40 MB, once) ..."
& $venvPy -m sweeppilot --fetch-model
if ($LASTEXITCODE -ne 0) { Write-Host "Speech model download failed; SweepPilot will retry when you turn Voice on." -ForegroundColor Yellow }

# 7. shortcuts
$pyw = Join-Path $venv "Scripts\pythonw.exe"
$ws = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath("Desktop"), (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"))) {
    $lnk = $ws.CreateShortcut((Join-Path $dir "SweepPilot.lnk"))
    $lnk.TargetPath = $pyw
    $lnk.Arguments = "-m sweeppilot"
    $lnk.WorkingDirectory = $root
    $lnk.IconLocation = "$env:SystemRoot\System32\SHELL32.dll,137"
    $lnk.Description = "SweepPilot - hands-free VNA sweeps"
    $lnk.Save()
}
Write-Host ""
Write-Host "Done. Close NanoVNA-Saver, then open SweepPilot from the desktop icon." -ForegroundColor Green
