<#
.SYNOPSIS
  Safe, isolated Windows setup script for Sentinel AI.
.DESCRIPTION
  - Creates a local Python virtual environment (.venv) without modifying global Python packages.
  - Installs Python runtime dependencies into .venv from requirements.txt.
  - Copies .env.example to .env ONLY if .env does not already exist (never overwrites user config or data/).
  - Installs frontend packages (npm ci) and builds the production React console (frontend/dist).
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
#>
[CmdletBinding()]
param(
    [switch]$SkipFrontend,
    [switch]$InstallDevTools
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Host "=== Sentinel AI — Local Windows Setup ===" -ForegroundColor Cyan

# 1. Verify Python 3.11+ without modifying global site-packages
$PythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PythonCmd) {
    throw "Python 3.11+ was not found on PATH. Install Python 3.11+ and retry."
}
$PyVer = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}'); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.11+ is required (detected Python $PyVer at $($PythonCmd.Source))."
}
Write-Host "Detected Python $PyVer at $($PythonCmd.Source)"

# 2. Create isolated .venv if missing
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$VenvPip = Join-Path $RepoRoot ".venv\Scripts\pip.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "Creating isolated virtual environment at .venv ..."
    & python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Failed to create .venv." }
} else {
    Write-Host "Using existing .venv (global Python untouched)."
}

# 3. Install pinned runtime requirements inside .venv
Write-Host "Installing Python dependencies into .venv ..."
& $VenvPip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "pip install -r requirements.txt failed." }

if ($InstallDevTools) {
    Write-Host "Installing Python dev/test tools into .venv ..."
    & $VenvPip install -e ".[dev]"
    if ($LASTEXITCODE -ne 0) { throw "pip install -e .[dev] failed." }
}

# 4. Create local .env from .env.example ONLY if absent
$EnvFile = Join-Path $RepoRoot ".env"
$ExampleFile = Join-Path $RepoRoot ".env.example"
if (-not (Test-Path $EnvFile) -and (Test-Path $ExampleFile)) {
    Copy-Item $ExampleFile $EnvFile
    Write-Host "Created local .env from .env.example. Set a strong ADMIN_PASSWORD before production use." -ForegroundColor Yellow
} else {
    Write-Host "Preserving existing .env (not overwritten)."
}

# 5. Build React + Vite + TypeScript frontend
if (-not $SkipFrontend) {
    $NodeCmd = Get-Command node -ErrorAction SilentlyContinue
    $NpmCmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if (-not $NodeCmd -or -not $NpmCmd) {
        throw "Node.js 20+ LTS and npm.cmd were not found on PATH. Install Node.js 20+ LTS and retry."
    }
    $NodeMajor = [int]((& node -p "process.versions.node.split('.')[0]") -replace '\D', '')
    if ($LASTEXITCODE -ne 0 -or $NodeMajor -lt 20) {
        throw "Node.js 20+ LTS is required for Vite 6 (detected major version $NodeMajor)."
    }
    Push-Location (Join-Path $RepoRoot "frontend")
    try {
        Write-Host "Installing frontend dependencies (npm ci) ..."
        & npm.cmd ci
        if ($LASTEXITCODE -ne 0) { throw "npm ci failed." }

        Write-Host "Building production frontend bundle (frontend/dist) ..."
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build failed." }
    } finally {
        Pop-Location
    }
}

Write-Host ""
Write-Host "Setup complete. Launch Sentinel AI locally with:" -ForegroundColor Green
Write-Host "  powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1"
Write-Host "Or dashboard-only / Demo Mode (no camera required):" -ForegroundColor Green
Write-Host "  powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -NoAi"
