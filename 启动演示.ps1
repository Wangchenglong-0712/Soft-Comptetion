# 启动演示.ps1 —— 「替你等」一键启动（局域网可访问）
# 用法：PowerShell 中执行  .\启动演示.ps1
# 前端源码有更新会自动重新构建；删除 frontend\dist 可强制重建。

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$npm = "C:\miniconda3\envs\dasai\npm.cmd"
$py  = "C:\miniconda3\envs\dasai\python.exe"

# 1) 前端构建（产物不存在，或 src/public/配置 比 dist 新时才构建）
$distIndex = "$root\frontend\dist\index.html"
$needBuild = -not (Test-Path $distIndex)
if (-not $needBuild) {
    $builtAt = (Get-Item $distIndex).LastWriteTimeUtc
    $newest = [datetime]::MinValue
    $watchFiles = @("$root\frontend\index.html", "$root\frontend\package.json", "$root\frontend\vite.config.js")
    foreach ($f in $watchFiles) {
        if (Test-Path $f) {
            $t = (Get-Item $f).LastWriteTimeUtc
            if ($t -gt $newest) { $newest = $t }
        }
    }
    foreach ($dir in @("$root\frontend\src", "$root\frontend\public")) {
        if (Test-Path $dir) {
            $latest = Get-ChildItem $dir -Recurse -File | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
            if ($latest -and $latest.LastWriteTimeUtc -gt $newest) { $newest = $latest.LastWriteTimeUtc }
        }
    }
    if ($newest -gt $builtAt) { $needBuild = $true }
}
if ($needBuild) {
    Write-Host "[1/2] 构建前端（约 10 秒）..."
    Push-Location "$root\frontend"
    & $npm run build
    if ($LASTEXITCODE -ne 0) { Pop-Location; throw "前端构建失败" }
    Pop-Location
} else {
    Write-Host "[1/2] 前端已是最新，跳过构建（删除 frontend\dist 可强制重建）"
}

# 2) 取本机局域网 IP：优先默认路由所在网卡（避免选到 WSL/Hyper-V/VPN 虚拟网卡）
$ip = $null
try {
    $route = Get-NetRoute -DestinationPrefix "0.0.0.0/0" -ErrorAction Stop |
        Where-Object { $_.NextHop -ne "0.0.0.0" } |
        Sort-Object RouteMetric |
        Select-Object -First 1
    if ($route) {
        $ip = (Get-NetIPAddress -InterfaceIndex $route.InterfaceIndex -AddressFamily IPv4 -ErrorAction Stop |
            Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254*" } |
            Select-Object -First 1).IPAddress
    }
} catch { }
if (-not $ip) {
    $ip = (Get-NetIPAddress -AddressFamily IPv4 |
        Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254*" } |
        Select-Object -First 1).IPAddress
}
if (-not $ip) { $ip = "127.0.0.1" }

# 3) 启动前检查提示（不阻断启动）
$envFile = "$root\backend\.env"
if (-not (Test-Path $envFile)) {
    Write-Host "[提示] 未找到 backend\.env：将使用默认配置启动（无 DeepSeek key 时自动走规则解析）" -ForegroundColor Yellow
} else {
    $qs = Select-String -Path $envFile -Pattern '^\s*QUIET_HOURS_START\s*=\s*(\d+)' | Select-Object -First 1
    $qe = Select-String -Path $envFile -Pattern '^\s*QUIET_HOURS_END\s*=\s*(\d+)' | Select-Object -First 1
    if ($qs -and $qe) {
        $s = [int]$qs.Matches[0].Groups[1].Value
        $e = [int]$qe.Matches[0].Groups[1].Value
        $h = (Get-Date).Hour
        $inQuiet = if ($s -lt $e) { $h -ge $s -and $h -lt $e } else { $h -ge $s -or $h -lt $e }
        if ($inQuiet) {
            Write-Host "[提醒] 当前 ${h} 点处于 backend\.env 的免打扰时段（$s-$e）：决策卡会暂存到时段结束后补发；现场演示建议先注释 QUIET_HOURS_*" -ForegroundColor Yellow
        }
    }
}

Write-Host ""
Write-Host "============================================================"
Write-Host "  服务启动中... 看到下方访问地址即可开始演示"
Write-Host ""
Write-Host "  管理员端（PC）:    http://$ip`:8000/admin   口令见 backend\.env 的 ADMIN_TOKEN"
Write-Host "  用户端（手机）:    http://$ip`:8000/u       手机连同一 Wi-Fi 打开（首次自动获得匿名身份）"
Write-Host "  本机自检:          http://127.0.0.1:8000/u"
Write-Host ""
Write-Host "  旧链接 /board、/m 会自动跳转到新入口"
Write-Host "  停止服务:  Ctrl + C"
Write-Host "============================================================"
Write-Host ""

Push-Location "$root\backend"
& $py -X utf8 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
Pop-Location
