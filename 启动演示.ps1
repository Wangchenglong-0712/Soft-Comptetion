# 启动演示.ps1 —— 「替你等」一键启动（局域网可访问）
# 用法：PowerShell 中执行  .\启动演示.ps1
# 首次运行自动构建前端；删除 frontend\dist 可强制重建。

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$npm = "C:\miniconda3\envs\dasai\npm.cmd"
$py  = "C:\miniconda3\envs\dasai\python.exe"

# 1) 前端构建（产物存在则跳过）
if (-not (Test-Path "$root\frontend\dist\index.html")) {
    Write-Host "[1/2] 构建前端（约 10 秒）..."
    Push-Location "$root\frontend"
    & $npm run build
    if ($LASTEXITCODE -ne 0) { throw "前端构建失败" }
    Pop-Location
} else {
    Write-Host "[1/2] 前端已构建，跳过（删除 frontend\dist 可强制重建）"
}

# 2) 启动后端（0.0.0.0 局域网可访问）
$ip = (Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254*" } |
    Select-Object -First 1).IPAddress

Write-Host ""
Write-Host "============================================================"
Write-Host "  服务启动中... 看到下方访问地址即可开始演示"
Write-Host ""
Write-Host "  PC 看板:   http://$ip`:8000/board"
Write-Host "  手机 H5:   http://$ip`:8000/m    （手机连同一 Wi-Fi 打开）"
Write-Host ""
Write-Host "  停止服务:  Ctrl + C"
Write-Host "============================================================"
Write-Host ""

Push-Location "$root\backend"
& $py -X utf8 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
Pop-Location
