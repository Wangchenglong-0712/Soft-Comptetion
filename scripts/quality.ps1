# wingwatch local quality gate (Windows PowerShell, conda dasai only)
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\quality.ps1
#         powershell -ExecutionPolicy Bypass -File scripts\quality.ps1 -SkipFrontend
# Python/npm paths can be overridden with WINGWATCH_PYTHON / WINGWATCH_NPM.
param(
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
function Resolve-ToolPath([string]$override, [string]$condaRelative, [string]$commandName, [string]$legacyPath) {
    if ($override) { return $override }
    if ($env:CONDA_PREFIX) {
        $candidate = Join-Path $env:CONDA_PREFIX $condaRelative
        if (Test-Path $candidate) { return $candidate }
    }
    if ($legacyPath -and (Test-Path $legacyPath)) { return $legacyPath }
    $cmd = Get-Command $commandName -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) { return $cmd.Source }
    return $legacyPath
}
$py = Resolve-ToolPath $env:WINGWATCH_PYTHON "python.exe" "python" "C:\miniconda3\envs\dasai\python.exe"
$npm = Resolve-ToolPath $env:WINGWATCH_NPM "npm.cmd" "npm.cmd" "C:\miniconda3\envs\dasai\npm.cmd"

if (-not (Test-Path $py)) { throw "python not found: $py (set WINGWATCH_PYTHON)" }
if (-not (Test-Path $npm)) { throw "npm not found: $npm (set WINGWATCH_NPM)" }

function Assert-LastExit([string]$step) {
    if ($LASTEXITCODE -ne 0) { throw "quality step failed: $step (exit=$LASTEXITCODE)" }
}

Push-Location "$root\backend"
$tmpDb = Join-Path $env:TEMP ("ww_quality_" + $PID + ".db")
$oldDb = $env:DATABASE_URL
try {
    Write-Host "[1/11] Compile check (app / tests / scripts)"
    & $py -X utf8 -m compileall -q app tests scripts
    Assert-LastExit "compileall"

    Write-Host "[2/11] DB migration upgrade + check (isolated temp SQLite)"
    $env:DATABASE_URL = "sqlite:///" + ($tmpDb -replace "\\", "/")
    & $py -X utf8 -m app.migrate upgrade | Out-Host
    Assert-LastExit "migrate upgrade"
    & $py -X utf8 -m app.migrate check | Out-Host
    Assert-LastExit "migrate check"

    Write-Host "[3/11] Backend zero-dependency lint"
    & $py -X utf8 scripts/lint.py
    Assert-LastExit "backend lint"

    Write-Host "[4/11] Secret scan (git-tracked files, zero-dependency)"
    & $py -X utf8 scripts/check_secrets.py
    Assert-LastExit "secret scan"

    Write-Host "[5/11] Offline AI evaluation set (zero-network)"
    & $py -X utf8 scripts/eval_ai.py --min-accuracy 0.9
    Assert-LastExit "ai eval"

    Write-Host "[6/11] Backup/restore drill (isolated temp dir)"
    & $py -X utf8 scripts/backup_drill.py
    Assert-LastExit "backup drill"

    Write-Host "[7/11] Backend pytest + line coverage gate (zero-network, >=80%)"
    & $py -X utf8 scripts/coverage_check.py --min 80 --show 10 -q -p no:cacheprovider
    Assert-LastExit "pytest + coverage"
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
        Write-Host "[8/11] Frontend lint (syntax + hygiene)"
        & $npm run lint
        Assert-LastExit "frontend lint"
        Write-Host "[9/11] Frontend unit tests + coverage gate (node:test >=80%)"
        & $npm run test:coverage
        Assert-LastExit "frontend test"
        Write-Host "[10/11] Frontend production build"
        & $npm run build
        Assert-LastExit "frontend build"
        Write-Host "[11/11] Browser E2E smoke (desktop admin + user + mobile real mode, headless Chrome/Edge)"
        & $npm run e2e
        Assert-LastExit "frontend e2e"
    }
    finally {
        Pop-Location
    }
}

Write-Host "QUALITY GATE PASS" -ForegroundColor Green
