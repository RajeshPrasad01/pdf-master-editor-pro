<#
.SYNOPSIS
    Local setup script for PDF Master Editor Pro (v0.2) on Windows 10/11.
    Runs strictly in user space (does not install a Windows Service and does not require Administrator rights).
.PARAMETER InstallOptionalTools
    Optional switch to install missing third-party CLIs (Tesseract OCR & QPDF) via Windows winget.
.PARAMETER AcceptThirdPartyLicenses
    Required alongside -InstallOptionalTools for unattended installs to confirm acceptance of Apache-2.0 terms.
#>
[CmdletBinding()]
param(
    [switch]$InstallOptionalTools,
    [switch]$AcceptThirdPartyLicenses
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "========================================================" -ForegroundColor Cyan
Write-Host "   PDF Master Editor Pro (v0.2) - Windows Setup" -ForegroundColor Cyan
Write-Host "========================================================" -ForegroundColor Cyan

# Locate a real Python 3.10+ interpreter (skips Windows Store stub aliases)
function Find-RealPython {
    $candidates = @(
        @{ Exe = "py";      Args = @("-3.12") },
        @{ Exe = "py";      Args = @("-3.11") },
        @{ Exe = "py";      Args = @("-3.10") },
        @{ Exe = "py";      Args = @("-3") },
        @{ Exe = "python";  Args = @() },
        @{ Exe = "python3"; Args = @() }
    )
    foreach ($c in $candidates) {
        $cmd = Get-Command $c.Exe -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        if ($cmd.Source -like "*\WindowsApps\*") { continue }
        try {
            $probeArgs = @($c.Args) + @("-c", "import sys; assert sys.version_info >= (3, 10); print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')")
            $ver = & $cmd.Source @probeArgs 2>$null
            if ($LASTEXITCODE -eq 0 -and $ver) {
                return @{ Source = $cmd.Source; Args = $c.Args; Version = ($ver | Select-Object -First 1).ToString().Trim() }
            }
        } catch {
            continue
        }
    }
    return $null
}

$pyInfo = Find-RealPython
if (-not $pyInfo) {
    Write-Error "Python 3.10+ was not found in PATH (Windows Store stubs are ignored). Install Python 3.10+ from https://www.python.org/downloads/ and enable 'Add python.exe to PATH', then re-run this script."
    exit 1
}
Write-Host "[1/5] Python $($pyInfo.Version) detected ($($pyInfo.Source))." -ForegroundColor Green

# Create virtual environment
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[2/5] Creating virtual environment (.venv)..." -ForegroundColor Yellow
    $venvArgs = @($pyInfo.Args) + @("-m", "venv", ".venv")
    & $pyInfo.Source @venvArgs
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path ".venv\Scripts\python.exe")) {
        Write-Error "Failed to create Python virtual environment (.venv). Ensure your Python installation includes the standard 'venv' module."
        exit 1
    }
} else {
    Write-Host "[2/5] Reusing existing .venv." -ForegroundColor Green
}

$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

# Install Python dependencies using prebuilt binary wheels where available (no C++ compiler needed)
Write-Host "[3/5] Installing Python dependencies from requirements.txt..." -ForegroundColor Yellow
& $venvPy -m pip install --upgrade pip --quiet
if ($LASTEXITCODE -ne 0) {
    Write-Host "  [INFO] Continuing with existing pip version..." -ForegroundColor DarkYellow
}
& $venvPy -m pip install --prefer-binary -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    Write-Error "Dependency installation failed. Check internet connectivity or proxy settings and re-run .\setup_windows.ps1."
    exit 1
}

# Prepare local runtime directories
Write-Host "[4/5] Preparing runtime folders (fonts_cache, logs, temp_compression, streaming_sessions)..." -ForegroundColor Yellow
foreach ($dir in @("fonts_cache", "logs", "temp_compression", "streaming_sessions")) {
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
}

# Verify ALL v0.2 third-party packages and application modules
Write-Host "[5/5] Verifying installed packages & v0.2 application modules..." -ForegroundColor Yellow
$verifyCode = "import pymupdf, PIL, openpyxl, docx, pptx, numpy, cv2, pyhanko, pyhanko_certvalidator, cryptography, asn1crypto, certifi, server, streaming_store, streaming_routes, pdf_sanitizer, job_sandbox, commercial_features, office_suite_engine, layout_container_engine, compress_pdf, cert_signing, print_engine, doc_properties; print('CORE_V02_MODULES_OK')"
& $venvPy -c $verifyCode
if ($LASTEXITCODE -ne 0) {
    Write-Error "Module verification failed. Review the pip output above."
    exit 1
}

$tess = Get-Command tesseract -ErrorAction SilentlyContinue
if ($tess) {
    Write-Host "  [OK] Tesseract OCR detected at $($tess.Source)" -ForegroundColor Green
} else {
    Write-Host "  [INFO] Optional Tesseract OCR CLI not found in PATH (Windows built-in OCR works for English; UB-Mannheim Tesseract enables Hindi/multi-language offline OCR)." -ForegroundColor DarkYellow
}

$qpdf = Get-Command qpdf -ErrorAction SilentlyContinue
if ($qpdf) {
    Write-Host "  [OK] QPDF linearization CLI detected at $($qpdf.Source)" -ForegroundColor Green
} else {
    Write-Host "  [INFO] Optional QPDF CLI not found (streaming works without it; QPDF enables automatic Fast Web View linearization)." -ForegroundColor DarkYellow
}

# ISS-088: License-compliant opt-in installer for missing optional external CLIs via Windows winget
$missingOptionalTools = @()
if (-not $tess) {
    $missingOptionalTools += @{
        Name       = "Tesseract OCR (UB-Mannheim)"
        WingetId   = "UB-Mannheim.TesseractOCR"
        License    = "Apache License 2.0"
        LicenseUrl = "https://github.com/tesseract-ocr/tesseract/blob/main/LICENSE"
        BinDir     = "C:\Program Files\Tesseract-OCR"
    }
}
if (-not $qpdf) {
    $missingOptionalTools += @{
        Name       = "QPDF"
        WingetId   = "QPDF.QPDF"
        License    = "Apache License 2.0"
        LicenseUrl = "https://github.com/qpdf/qpdf/blob/main/LICENSE.txt"
        BinDir     = ""
    }
}

if ($missingOptionalTools.Count -gt 0) {
    $wingetCmd = Get-Command winget -ErrorAction SilentlyContinue
    if ($wingetCmd) {
        Write-Host ""
        Write-Host "--------------------------------------------------------" -ForegroundColor DarkCyan
        Write-Host " Optional External Third-Party CLI Tools (via winget)" -ForegroundColor Cyan
        Write-Host "--------------------------------------------------------" -ForegroundColor DarkCyan
        Write-Host " These tools are NOT bundled with PDF Master Editor Pro and are" -ForegroundColor DarkGray
        Write-Host " downloaded directly from their official upstream HTTPS releases" -ForegroundColor DarkGray
        Write-Host " (compatible with GNU AGPL-3.0; see NOTICE & THIRD_PARTY_LICENSES.md):" -ForegroundColor DarkGray
        foreach ($tool in $missingOptionalTools) {
            Write-Host "   - $($tool.Name) [$($tool.WingetId)]" -ForegroundColor White
            Write-Host "     License: $($tool.License) - $($tool.LicenseUrl)" -ForegroundColor DarkGray
        }

        $shouldInstallOptional = $false
        if ($InstallOptionalTools -and $AcceptThirdPartyLicenses) {
            $shouldInstallOptional = $true
            Write-Host "  [INFO] Proceeding with optional CLI install (-InstallOptionalTools -AcceptThirdPartyLicenses)." -ForegroundColor Cyan
        } elseif ($InstallOptionalTools -and -not $AcceptThirdPartyLicenses) {
            Write-Host "  [WARN] Pass -AcceptThirdPartyLicenses alongside -InstallOptionalTools for unattended consent, or answer the prompt below." -ForegroundColor DarkYellow
        }

        $canPromptInteractive = $false
        try {
            $canPromptInteractive = [Environment]::UserInteractive -and (-not [Console]::IsInputRedirected)
        } catch {
            $canPromptInteractive = $false
        }

        if (-not $shouldInstallOptional -and $canPromptInteractive) {
            $ans = ""
            try {
                $ans = Read-Host "Install missing optional CLI tool(s) via winget and accept their Apache-2.0 licenses? [y/N]"
            } catch {
                Write-Host "  [INFO] Non-interactive PowerShell host detected - skipping optional CLI prompt." -ForegroundColor DarkGray
                $ans = ""
            }
            if ($ans -and $ans.Trim().ToLower() -in @("y", "yes")) {
                $shouldInstallOptional = $true
            }
        }

        if ($shouldInstallOptional) {
            foreach ($tool in $missingOptionalTools) {
                Write-Host "  Installing $($tool.Name) ($($tool.WingetId))..." -ForegroundColor Yellow
                try {
                    & $wingetCmd.Source install --exact --id $tool.WingetId --accept-package-agreements --accept-source-agreements --disable-interactivity
                    if ($LASTEXITCODE -eq 0) {
                        Write-Host "  [OK] Installed $($tool.Name)." -ForegroundColor Green
                    } else {
                        Write-Host "  [WARN] winget returned exit code $LASTEXITCODE for $($tool.Name) - continuing cleanly (app works without it)." -ForegroundColor DarkYellow
                    }
                } catch {
                    Write-Host "  [WARN] Could not install $($tool.Name): $_ - continuing cleanly." -ForegroundColor DarkYellow
                }
            }
            # Refresh current session PATH so newly installed CLIs are immediately discoverable
            $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
            $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
            $env:Path = ($machinePath, $userPath | Where-Object { $_ }) -join ";"
            foreach ($tool in $missingOptionalTools) {
                if ($tool.BinDir -and (Test-Path $tool.BinDir) -and ($env:Path -notlike "*$($tool.BinDir)*")) {
                    $env:Path = "$env:Path;$($tool.BinDir)"
                }
            }
        } else {
            Write-Host "  [INFO] Skipped optional CLI tools (you can run .\setup_windows.ps1 -InstallOptionalTools -AcceptThirdPartyLicenses anytime)." -ForegroundColor DarkGray
        }
    }
}

Write-Host ""
Write-Host "Setup complete! (Local user-space install - no Windows Service created.)" -ForegroundColor Green
Write-Host "License: GNU AGPL-3.0 (see LICENSE, NOTICE & THIRD_PARTY_LICENSES.md)." -ForegroundColor DarkGray
Write-Host "By using this application, you agree to abide by GNU AGPL-3.0 and respective third-party vendor licenses." -ForegroundColor DarkGray
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. (Optional) Populate local font cache (prompts [Y/N] for third-party font licenses):"
Write-Host "     .\.venv\Scripts\python.exe download_free_fonts.py"
Write-Host "  2. Launch PDF Master Editor Pro:"
Write-Host "     .\.venv\Scripts\python.exe server.py"
