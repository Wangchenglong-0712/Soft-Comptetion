# wait4you local quality gate (Windows PowerShell, conda dasai only)
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\quality.ps1
#         powershell -ExecutionPolicy Bypass -File scripts\quality.ps1 -SkipFrontend
param(
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = "C:\miniconda3\envs\dasai\python.exe"
$npm = "C:\miniconda3\envs\dasai\npm.cmd"

if (-not (Test-Path $py)) { throw "conda dasai python not found: $py" }

function Assert-LastExit([string]$step) {
    if ($LASTEXITCODE -ne 0) { throw "quality step failed: $step (exit=$LASTEXITCODE)" }
}

Push-Location "$root\backend"
$tmpDb = Join-Path $env:TEMP ("w4u_quality_" + $PID + ".db")
$oldDb = $env:DATABASE_URL
try {
    Write-Host "[1/4] Compile check (app / tests / scripts)"
    & $py -X utf8 -m compileall -q app tests scripts
    Assert-LastExit "compileall"

    Write-Host "[2/4] DB migration upgrade + check (isolated temp SQLite)"
    $env:DATABASE_URL = "sqlite:///" + ($tmpDb -replace "\\", "/")
    & $py -X utf8 -m app.migrate upgrade | Out-Host
    Assert-LastExit "migrate upgrade"
    & $py -X utf8 -m app.migrate check | Out-Host
    Assert-LastExit "migrate check"

    Write-Host "[3/4] Backend pytest (zero-network)"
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
        Write-Host "[4/4] Frontend production build"
        & $npm run build
        Assert-LastExit "frontend build"
    }
    finally {
        Pop-Location
    }
}

Write-Host "QUALITY GATE PASS" -ForegroundColor Green
