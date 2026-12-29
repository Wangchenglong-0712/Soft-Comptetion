param(
    [string]$SdkRoot = "",
    [string]$JdkHome = "",
    [string]$VersionName = "4.12.1",
    [string]$VersionCode = "7",
    [string]$OutputPath = "",
    # 留空时沿用 android\gradle.properties 的 wingwatch.serverUrl 默认服务器（https://115.29.162.197）；
    # 本地局域网演示可传 -ServerUrl http://<局域网IP>:8000 覆盖。
    [string]$ServerUrl = ""
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$androidDir = Join-Path $projectRoot "android"

function Resolve-FullPath([string]$path) {
    if ([System.IO.Path]::IsPathRooted($path)) {
        return [System.IO.Path]::GetFullPath($path)
    }
    return [System.IO.Path]::GetFullPath((Join-Path $projectRoot $path))
}

function Invoke-Native {
    param(
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$Description
    )
    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Description 失败（exit=$LASTEXITCODE）：$FilePath"
    }
}

if (-not $SdkRoot) {
    if ($env:ANDROID_SDK_ROOT) { $SdkRoot = $env:ANDROID_SDK_ROOT }
    elseif ($env:ANDROID_HOME) { $SdkRoot = $env:ANDROID_HOME }
    else { $SdkRoot = Join-Path $projectRoot "tools\android-sdk" }
}
$SdkRoot = Resolve-FullPath $SdkRoot

if (-not $JdkHome) {
    if ($env:JAVA_HOME) { $JdkHome = $env:JAVA_HOME }
    else {
        $javac = Get-Command javac.exe -ErrorAction SilentlyContinue
        if ($javac) { $JdkHome = Split-Path -Parent (Split-Path -Parent $javac.Source) }
    }
}
if (-not $JdkHome) {
    throw "未找到 JDK：请设置 JAVA_HOME 或通过 -JdkHome 指定（需要 JDK 17+）"
}
$JdkHome = Resolve-FullPath $JdkHome

$gradleHomeDir = Join-Path $projectRoot "tools\gradle\gradle-9.9.4"
$gradleBat = Join-Path $gradleHomeDir "bin\gradle.bat"
if (-not (Test-Path $gradleBat)) {
    throw "缺少 Gradle：$gradleBat（请将 gradle-9.9.4-bin.zip 解压到 tools\gradle）"
}

$platformSource = Join-Path $SdkRoot "platforms\android-36"
$buildToolsSource = Join-Path $SdkRoot "build-tools\36.0.0"
$required = @(
    (Join-Path $platformSource "android.jar"),
    (Join-Path $buildToolsSource "aapt2.exe"),
    (Join-Path $buildToolsSource "apksigner.bat"),
    (Join-Path $JdkHome "bin\java.exe"),
    (Join-Path $JdkHome "bin\keytool.exe")
)
$missing = @($required | Where-Object { -not (Test-Path $_) })
if ($missing.Count -gt 0) {
    throw "缺少 Android 构建工具：`n$($missing -join "`n")`n请确认已安装 platforms;android-36 与 build-tools;36.0.0（或通过 -SdkRoot 指定 SDK）。"
}

$env:JAVA_HOME = $JdkHome
$env:ANDROID_HOME = $SdkRoot
$env:ANDROID_SDK_ROOT = $SdkRoot
$env:Path = (Join-Path $JdkHome "bin") + ";" + $env:Path

if (-not $OutputPath) {
    $OutputPath = Join-Path $projectRoot "dist\wingwatch-v$VersionName.apk"
}
$OutputPath = Resolve-FullPath $OutputPath
$outputDir = Split-Path -Parent $OutputPath
New-Item -ItemType Directory -Force -Path $outputDir | Out-Null

# Gradle / aapt2 在非 ASCII 路径下存在兼容问题：统一在系统 ASCII 临时目录构建，产物复制回项目 dist。
$stagingRoot = Join-Path ([System.IO.Path]::GetTempPath()) "wingwatch-gradle-build"
$stagingProject = Join-Path $stagingRoot "project"
$stagingSdk = Join-Path $stagingRoot "sdk"
if (Test-Path $stagingRoot) {
    Remove-Item -Recurse -Force $stagingRoot
}
New-Item -ItemType Directory -Force -Path $stagingProject, $stagingSdk | Out-Null
Copy-Item -Force (Join-Path $androidDir "settings.gradle.kts") $stagingProject
Copy-Item -Force (Join-Path $androidDir "build.gradle.kts") $stagingProject
Copy-Item -Force (Join-Path $androidDir "gradle.properties") $stagingProject
New-Item -ItemType Directory -Force -Path (Join-Path $stagingProject "app") | Out-Null
Copy-Item -Force (Join-Path $androidDir "app\build.gradle.kts") (Join-Path $stagingProject "app\build.gradle.kts")
Copy-Item -Recurse -Force (Join-Path $androidDir "app\src") (Join-Path $stagingProject "app\src")

$stagingPlatform = Join-Path $stagingSdk "platforms\android-36"
$stagingBuildTools = Join-Path $stagingSdk "build-tools\36.0.0"
New-Item -ItemType Directory -Force -Path $stagingPlatform, $stagingBuildTools | Out-Null
Copy-Item -Recurse -Force (Join-Path $platformSource "*") $stagingPlatform
Copy-Item -Recurse -Force (Join-Path $buildToolsSource "*") $stagingBuildTools

$stagingSdk = Resolve-FullPath $stagingSdk
$stagingProject = Resolve-FullPath $stagingProject
$env:ANDROID_HOME = $stagingSdk
$env:ANDROID_SDK_ROOT = $stagingSdk

$keystoreDir = Join-Path $projectRoot "tools\apk-signing"
$keystoreSource = Join-Path $keystoreDir "wingwatch.jks"
$stagingKeystore = Join-Path $stagingRoot "wingwatch.jks"
$storePass = if ($env:WINGWATCH_KEYSTORE_PASS) { $env:WINGWATCH_KEYSTORE_PASS } else { "wingwatch-demo" }
if (-not $env:WINGWATCH_KEYSTORE_PASS) {
    Write-Host "[提示] 未设置 WINGWATCH_KEYSTORE_PASS，将使用演示签名口令 wingwatch-demo；正式发布请固定 tools\apk-signing\wingwatch.jks 并通过环境变量设置强口令。" -ForegroundColor Yellow
}
if (Test-Path $keystoreSource) {
    Copy-Item -Force $keystoreSource $stagingKeystore
} else {
    Write-Host "[1/3] 生成本地演示签名密钥"
    Invoke-Native -FilePath (Join-Path $JdkHome "bin\keytool.exe") -Arguments @(
        "-genkeypair",
        "-keystore", $stagingKeystore,
        "-storetype", "PKCS12",
        "-storepass", $storePass,
        "-keypass", $storePass,
        "-alias", "wingwatch",
        "-keyalg", "RSA",
        "-keysize", "2048",
        "-validity", "10000",
        "-dname", "CN=WingWatch, OU=Competition, O=WingWatch, L=Fuzhou, ST=Fujian, C=CN"
    ) -Description "keytool 生成签名密钥"
}

# Gradle 缓存放在项目 tools 下，不污染用户全局 ~/.gradle
$gradleUserHome = Join-Path $projectRoot "tools\gradle-home"
New-Item -ItemType Directory -Force -Path $gradleUserHome | Out-Null
$env:GRADLE_USER_HOME = $gradleUserHome
$env:GRADLE_OPTS = "-Dfile.encoding=UTF-8 -Xmx2048m"

Write-Host "[2/3] Gradle 构建 Compose Release APK（首次会下载 AndroidX/Compose/Kotlin 依赖到 tools\gradle-home）"
$gradleArgs = @(
    "--no-daemon",
    "-p", $stagingProject,
    "assembleRelease",
    "-Pwingwatch.keystore=$stagingKeystore",
    "-Pwingwatch.storePass=$storePass",
    "-PversionName=$VersionName",
    "-PversionCode=$VersionCode"
)
if (-not [string]::IsNullOrWhiteSpace($ServerUrl)) {
    $gradleArgs += "-Pwingwatch.serverUrl=$ServerUrl"
}
$gradleArgs += "--console=plain"
Invoke-Native -FilePath $gradleBat -Arguments $gradleArgs -Description "Gradle assembleRelease"

$apkDir = Join-Path $stagingProject "app\build\outputs\apk\release"
$signedApk = Get-ChildItem -Path $apkDir -Filter "*.apk" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $signedApk) {
    throw "Gradle 构建完成但未找到输出 APK：$apkDir"
}

Write-Host "[3/3] 校验 APK 签名与包信息"
Invoke-Native -FilePath (Join-Path $stagingBuildTools "apksigner.bat") -Arguments @(
    "verify", "--verbose", "--print-certs", $signedApk.FullName
) -Description "apksigner verify"
$aapt2 = Join-Path $stagingBuildTools "aapt2.exe"
& $aapt2 dump badging $signedApk.FullName | Select-String -Pattern "^package:|^sdkVersion|^targetSdkVersion|^application-label:|^launchable-activity|uses-permission" | ForEach-Object { Write-Host $_ }

Copy-Item -Force $signedApk.FullName $OutputPath
if (-not (Test-Path $keystoreSource)) {
    New-Item -ItemType Directory -Force -Path $keystoreDir | Out-Null
    Copy-Item -Force $stagingKeystore $keystoreSource
}
$apkInfo = Get-Item $OutputPath
Remove-Item -Recurse -Force $stagingRoot -ErrorAction SilentlyContinue
Write-Host ""
Write-Host "APK 构建成功：$($apkInfo.FullName)"
Write-Host "大小：$([math]::Round($apkInfo.Length / 1MB, 2)) MB"
Write-Host "版本：$VersionName (code $VersionCode)，签名密钥：$keystoreSource"
