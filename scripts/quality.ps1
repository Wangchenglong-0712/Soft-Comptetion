# wingwatch local quality gate (Windows PowerShell, conda dasai only)
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\quality.ps1
#         powershell -ExecutionPolicy Bypass -File scripts\quality.ps1 -SkipFrontend
param(
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = if ($env:WINGWATCH_PYTHON) { $env:WINGWATCH_PYTHON } else { "C:\miniconda3\envs\dasai\python.exe" }
$npm = if ($env:WINGWATCH_NPM) { $env:WINGWATCH_NPM } else { "C:\miniconda3\envs\dasai\npm.cmd" }

if (-not (Test-Path $py)) { throw "python not found: $py (set WINGWATCH_PYTHON)" }
if (-not (Test-Path $npm)) { throw "npm not found: $npm (set WINGWATCH_NPM)" }

function Assert-LastExit([string]$step) {
    if ($LASTEXITCODE -ne 0) { throw "quality step failed: $step (exit=$LASTEXITCODE)" }
}

Push-Location "$root\backend"
$tmpDb = Join-Path $env:TEMP ("ww_quality_" + $PID + ".db")
$oldDb = $env:DATABASE_URL
try {
    Write-Host "[1/6] Compile check (app / tests / scripts)"
    & $py -X utf8 -m compileall -q app tests scripts
    Assert-LastExit "compileall"

    Write-Host "[2/6] DB migration upgrade + check (isolated temp SQLite)"
    $env:DATABASE_URL = "sqlite:///" + ($tmpDb -replace "\\", "/")
    & $py -X utf8 -m app.migrate upgrade | Out-Host
    Assert-LastExit "migrate upgrade"
    & $py -X utf8 -m app.migrate check | Out-Host
    Assert-LastExit "migrate check"

    Write-Host "[3/6] Backend pytest (zero-network)"
    & $py -X utf8 -m pytest -q
    Assert-LastExit "pytest"
}
finally {
    if ($null -eq $oldDb) {
        Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
    }
    else {
        $env:DATABASE_URL = $oldDb
    }
    Remove-Item ($tmpDb + "*") -ErrorAction SilentlyContinue
    Pop-Location
}

if (-not $SkipFrontend) {
    Push-Location "$root\frontend"
    try {
        Write-Host "[4/6] Frontend unit tests (node:test)"
        & $npm test
        Assert-LastExit "frontend test"
        Write-Host "[5/6] Frontend production build"
        & $npm run build
        Assert-LastExit "frontend build"
        Write-Host "[6/6] Browser E2E smoke (headless Chrome/Edge, auto-skip if unavailable)"
        & $npm run e2e
        Assert-LastExit "frontend e2e"
    }
    finally {
        Pop-Location
    }
}

Write-Host "QUALITY GATE PASS" -ForegroundColor Green
