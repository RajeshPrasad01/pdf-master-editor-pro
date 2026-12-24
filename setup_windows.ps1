<#
.SYNOPSIS
    Fail-proof setup script for PDF Master Editor Pro on Windows 10/11.
#>
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "========================================================" -ForegroundColor Cyan
Write-Host "   PDF Master Editor Pro (v0.1) - Windows Setup" -ForegroundColor Cyan
Write-Host "========================================================" -ForegroundColor Cyan

# 1. Check Python 3.10+
$pyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pyCmd) { $pyCmd = Get-Command py -ErrorAction SilentlyContinue }
if (-not $pyCmd) {
    Write-Error "Python 3.10+ is not installed or not in PATH. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH')."
    exit 1
}

$pyVer = & $pyCmd.Source -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}'); assert sys.version_info >= (3, 10)" 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Error "Python 3.10 or newer is required. Detected: $pyVer"
    exit 1
}
Write-Host "[1/5] Python $pyVer detected." -ForegroundColor Green

# 2. Create virtual environment
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[2/5] Creating virtual environment (.venv)..." -ForegroundColor Yellow
    & $pyCmd.Source -m venv .venv
} else {
    Write-Host "[2/5] Existing .venv found, reusing it." -ForegroundColor Green
}

$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$venvPip = Join-Path $PSScriptRoot ".venv\Scripts\pip.exe"

# 3. Install Python dependencies
Write-Host "[3/5] Installing Python dependencies from requirements.txt..." -ForegroundColor Yellow
& $venvPy -m pip install --upgrade pip --quiet
& $venvPip install -r requirements.txt

# 4. Create runtime folders
Write-Host "[4/5] Preparing runtime folders (fonts_cache, logs, temp_compression)..." -ForegroundColor Yellow
foreach ($dir in @("fonts_cache", "logs", "temp_compression")) {
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
}

# 5. Verify core imports & OCR availability
Write-Host "[5/5] Verifying installed modules..." -ForegroundColor Yellow
& $venvPy -c "import pymupdf, PIL, openpyxl, numpy, cv2, server, commercial_features; print('CORE_MODULES_OK')"
if ($LASTEXITCODE -ne 0) {
    Write-Error "Verification failed. Review the pip output above."
    exit 1
}

$tess = Get-Command tesseract -ErrorAction SilentlyContinue
if ($tess) {
    Write-Host "  [OK] Tesseract OCR detected at $($tess.Source)" -ForegroundColor Green
} else {
    Write-Host "  [INFO] Tesseract OCR not in PATH (Windows built-in OCR fallback still works; install UB-Mannheim Tesseract for Hindi/offline OCR)." -ForegroundColor DarkYellow
}

Write-Host ""
Write-Host "Setup complete!" -ForegroundColor Green
Write-Host "License: GNU AGPL-3.0 (see LICENSE, NOTICE & THIRD_PARTY_LICENSES.md)." -ForegroundColor DarkGray
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. (Optional, recommended) Populate local font cache (prompts [Y/N] for third-party font terms):"
Write-Host "     .\.venv\Scripts\python.exe download_free_fonts.py"
Write-Host "  2. Start the PDF Editor:"
Write-Host "     .\.venv\Scripts\python.exe server.py"
