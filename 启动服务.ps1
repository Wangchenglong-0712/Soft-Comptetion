# 启动服务.ps1 —— 「望航」本地演示一键启动（用局域网模拟服务器运行）
# 说明：项目后端最终部署在服务器上；本脚本仅用于本机/局域网演示，正式部署见 docs/服务器部署.md
# 用法：PowerShell 中执行  .\启动服务.ps1
#       HTTPS（手机 PWA/系统通知/分享目标需要安全上下文）：.\启动服务.ps1 -Https
# 前端源码有更新会自动重新构建；删除 frontend\dist 可强制重建。
# Python/NPM 路径可用环境变量 WINGWATCH_PYTHON / WINGWATCH_NPM 覆盖。
param(
    [switch]$Https
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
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
if (-not (Test-Path $py)) { throw "未找到 Python：$py（可设置 WINGWATCH_PYTHON）" }
if (-not (Test-Path $npm)) { throw "未找到 npm：$npm（可设置 WINGWATCH_NPM）" }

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
            Write-Host "[提醒] 当前 ${h} 点处于 backend\.env 的免打扰时段（$s-$e）：决策卡会暂存到时段结束后补发；如测试接收可先注释 QUIET_HOURS_*" -ForegroundColor Yellow
        }
    }
}

$scheme = if ($Https) { "https" } else { "http" }
# 当前 WS/事件总线/后台任务为进程内状态：显式单 worker（多 worker 会被启动校验拒绝）
$serverArgs = @("-X", "utf8", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1")
if ($Https) {
    $certDir = "$root\backend\data\certs"
    $cert = "$certDir\dev.crt"
    $key = "$certDir\dev.key"
    Write-Host "[HTTPS] 生成本地开发证书（SAN 含 localhost / 127.0.0.1 / $ip）..."
    & $py -X utf8 "$root\backend\scripts\gen_dev_cert.py" --output-dir $certDir --host-ip $ip
    if ($LASTEXITCODE -ne 0) { throw "生成 HTTPS 开发证书失败" }
    $serverArgs += @("--ssl-certfile", $cert, "--ssl-keyfile", $key)
}

Write-Host ""
Write-Host "============================================================"
Write-Host "  服务启动中... 看到下方访问地址即可开始使用"
Write-Host ""
Write-Host "  [本地演示模式] 通过网络地址访问，模拟服务器运行；正式部署见 docs/服务器部署.md"
Write-Host "  管理员端（PC）:    ${scheme}://$ip`:8000/admin   口令见 backend\.env 的 ADMIN_TOKEN"
Write-Host "  用户端（手机）:    ${scheme}://$ip`:8000/u       演示时手机连同一 Wi-Fi 打开（首次自动获得匿名身份）"
Write-Host "  本机自检:          ${scheme}://127.0.0.1:8000/u"
if ($Https) {
    Write-Host ""
    Write-Host "  [HTTPS 提示] 自签名证书：手机首次访问需信任/安装 backend\data\certs\dev.crt 后，"
    Write-Host "  浏览器才会启用 Service Worker、Web Push 系统通知与 PWA 分享目标；不信任证书时仅能普通浏览。"
} else {
    Write-Host ""
    Write-Host "  [安全提示] 当前为本地演示明文 HTTP：仅适合可信局域网演示，可能被同网段嗅探；" -ForegroundColor Yellow
    Write-Host "  Web Push/Service Worker/PWA 分享目标需要安全上下文，演示可改用 .\启动服务.ps1 -Https。" -ForegroundColor Yellow
    Write-Host "  服务器部署请按 docs/服务器部署.md 置于 HTTPS 反向代理之后并设置 REQUIRE_HTTPS=true。" -ForegroundColor Yellow
}
Write-Host ""
Write-Host "  旧链接 /board、/m 会自动跳转到新入口"
Write-Host "  停止服务:  Ctrl+C"
Write-Host "============================================================"
Write-Host ""

Push-Location "$root\backend"
& $py @serverArgs
Pop-Location
