<#
.SYNOPSIS
  Launch Sentinel AI locally using the unified run.py launcher.
.DESCRIPTION
  Starts Sentinel AI bound to 127.0.0.1 by default (never exposes the app publicly
  unless explicitly configured in .env). Press Ctrl+C for deterministic graceful shutdown.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -NoAi
#>
[CmdletBinding()]
param(
    [switch]$NoAi,
    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    throw "Isolated .venv not found. Run 'powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1' first."
}

$FrontendIndex = Join-Path $RepoRoot "frontend\dist\index.html"
if (-not (Test-Path $FrontendIndex)) {
    Write-Warning "frontend/dist/index.html not found. Run setup.ps1 or 'cd frontend; npm.cmd run build' to serve the modern React console."
}

$LaunchArgs = @("run.py")
if ($NoAi) {
    $LaunchArgs += "--no-ai"
}

if ($CheckOnly) {
    Write-Host "Preflight OK: $VenvPython $($LaunchArgs -join ' ')" -ForegroundColor Green
    exit 0
}

& $VenvPython @LaunchArgs
exit $LASTEXITCODE
