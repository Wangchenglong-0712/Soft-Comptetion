param(
    [string]$SdkRoot = "",
    [string]$JdkHome = "",
    [string]$VersionName = "4.7",
    [string]$VersionCode = "1",
    [string]$OutputPath = ""
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$androidDir = Join-Path $projectRoot "android"
# aapt2 在非 ASCII 项目路径下无法打开目录，构建统一在 ASCII 临时目录中进行，产物再复制回项目 dist。
$stagingRoot = Join-Path ([System.IO.Path]::GetTempPath()) "wingwatch-apk-build"
$stagingAndroid = Join-Path $stagingRoot "android"
$buildDir = Join-Path $stagingAndroid "build"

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
    throw "未找到 JDK：请设置 JAVA_HOME 或通过 -JdkHome 指定（需要 JDK 11+ 的 javac/keytool）"
}
$JdkHome = Resolve-FullPath $JdkHome

$buildToolsSource = Join-Path $SdkRoot "build-tools\34.0.0"
$platformSourceDir = Join-Path $SdkRoot "platforms\android-34"
$androidJarSource = Join-Path $platformSourceDir "android.jar"

$required = @(
    (Join-Path $buildToolsSource "aapt2.exe"),
    (Join-Path $buildToolsSource "d8.bat"),
    (Join-Path $buildToolsSource "zipalign.exe"),
    (Join-Path $buildToolsSource "apksigner.bat"),
    $androidJarSource,
    (Join-Path $JdkHome "bin\javac.exe"),
    (Join-Path $JdkHome "bin\keytool.exe")
)
$missing = @($required | Where-Object { -not (Test-Path $_) })
if ($missing.Count -gt 0) {
    throw "缺少 Android 构建工具：`n$($missing -join "`n")`n请确认已安装 platforms;android-34 与 build-tools;34.0.0（或通过 -SdkRoot 指定 SDK）。"
}

$env:JAVA_HOME = $JdkHome
$env:ANDROID_HOME = $SdkRoot
$env:ANDROID_SDK_ROOT = $SdkRoot

if (-not $OutputPath) {
    $OutputPath = Join-Path $projectRoot "dist\wingwatch-v$VersionName.apk"
}
$OutputPath = Resolve-FullPath $OutputPath
$outputDir = Split-Path -Parent $OutputPath
New-Item -ItemType Directory -Force -Path $outputDir | Out-Null

if (Test-Path $stagingRoot) {
    Remove-Item -Recurse -Force $stagingRoot
}
New-Item -ItemType Directory -Force -Path $stagingAndroid | Out-Null
Copy-Item -Recurse -Force (Join-Path $androidDir "res") (Join-Path $stagingAndroid "res")
Copy-Item -Recurse -Force (Join-Path $androidDir "src") (Join-Path $stagingAndroid "src")
Copy-Item -Force (Join-Path $androidDir "AndroidManifest.xml") (Join-Path $stagingAndroid "AndroidManifest.xml")

# SDK 同样复制到 ASCII 临时目录，避免 aapt2/d8 在中文路径下读取 android.jar 失败
$stagingBuildTools = Join-Path $stagingRoot "sdk\build-tools\34.0.0"
$stagingPlatformDir = Join-Path $stagingRoot "sdk\platforms\android-34"
New-Item -ItemType Directory -Force -Path $stagingBuildTools, $stagingPlatformDir | Out-Null
Copy-Item -Recurse -Force (Join-Path $buildToolsSource "*") $stagingBuildTools
Copy-Item -Force $androidJarSource (Join-Path $stagingPlatformDir "android.jar")
$buildTools = $stagingBuildTools
$androidJar = Join-Path $stagingPlatformDir "android.jar"
$genDir = Join-Path $buildDir "gen"
$classesDir = Join-Path $buildDir "classes"
$dexDir = Join-Path $buildDir "dex"
New-Item -ItemType Directory -Force -Path $genDir, $classesDir, $dexDir | Out-Null

$compiledRes = Join-Path $buildDir "compiled-res.zip"
$unsignedApk = Join-Path $buildDir "unsigned.apk"
$alignedApk = Join-Path $buildDir "aligned.apk"
$signedApk = Join-Path $buildDir "signed.apk"
$manifest = Join-Path $stagingAndroid "AndroidManifest.xml"
$resDir = Join-Path $stagingAndroid "res"
$srcDir = Join-Path $stagingAndroid "src"

Write-Host "[1/7] aapt2 compile resources"
Invoke-Native -FilePath (Join-Path $buildTools "aapt2.exe") -Arguments @(
    "compile", "--dir", $resDir, "-o", $compiledRes
) -Description "aapt2 compile"

Write-Host "[2/7] aapt2 link resources and manifest"
Invoke-Native -FilePath (Join-Path $buildTools "aapt2.exe") -Arguments @(
    "link",
    "-o", $unsignedApk,
    "-I", $androidJar,
    "--manifest", $manifest,
    "--java", $genDir,
    "--min-sdk-version", "24",
    "--target-sdk-version", "34",
    "--version-code", $VersionCode,
    "--version-name", $VersionName,
    $compiledRes
) -Description "aapt2 link"

Write-Host "[3/7] javac compile Java sources"
$javaFiles = @()
$javaFiles += Get-ChildItem -Recurse -File -Path $srcDir -Filter "*.java" | ForEach-Object { $_.FullName }
$javaFiles += Get-ChildItem -Recurse -File -Path $genDir -Filter "*.java" | ForEach-Object { $_.FullName }
$javacArgs = @(
    "--release", "11",
    # JDK 25 默认给合成参数写无名 MethodParameters，旧版 d8 会因此 NPE；-parameters 补齐参数名
    "-parameters",
    "-encoding", "UTF-8",
    "-cp", $androidJar,
    "-d", $classesDir
) + $javaFiles
Invoke-Native -FilePath (Join-Path $JdkHome "bin\javac.exe") -Arguments $javacArgs -Description "javac"

Write-Host "[4/7] d8 convert class files to dex"
$classFiles = Get-ChildItem -Recurse -File -Path $classesDir -Filter "*.class" | ForEach-Object { $_.FullName }
$d8Args = @(
    "--release",
    "--lib", $androidJar,
    "--min-api", "24",
    "--output", $dexDir
) + $classFiles
Invoke-Native -FilePath (Join-Path $buildTools "d8.bat") -Arguments $d8Args -Description "d8"

$dexFile = Join-Path $dexDir "classes.dex"
if (-not (Test-Path $dexFile)) {
    throw "d8 未生成 classes.dex"
}

Write-Host "[5/7] package classes.dex into APK"
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::Open($unsignedApk, [System.IO.Compression.ZipArchiveMode]::Update)
try {
    $existing = $zip.GetEntry("classes.dex")
    if ($existing) { $existing.Delete() }
    $entry = $zip.CreateEntry("classes.dex", [System.IO.Compression.CompressionLevel]::Optimal)
    $outStream = $entry.Open()
    try {
        $inStream = [System.IO.File]::OpenRead($dexFile)
        try { $inStream.CopyTo($outStream) } finally { $inStream.Dispose() }
    } finally {
        $outStream.Dispose()
    }
} finally {
    $zip.Dispose()
}

# Android 11+（targetSdk >= 30）要求 resources.arsc 不压缩且 4 字节对齐。
$checkZip = [System.IO.Compression.ZipFile]::OpenRead($unsignedApk)
try {
    $arsc = $checkZip.GetEntry("resources.arsc")
    if ($arsc -and $arsc.CompressedLength -ne $arsc.Length) {
        throw "resources.arsc 被压缩，Android 11+ 会拒绝安装；请检查 aapt2 版本/参数"
    }
} finally {
    $checkZip.Dispose()
}

Invoke-Native -FilePath (Join-Path $buildTools "zipalign.exe") -Arguments @(
    "-f", "-p", "4", $unsignedApk, $alignedApk
) -Description "zipalign"

Write-Host "[6/7] sign APK (local demo keystore)"
$keystoreDir = Join-Path $projectRoot "tools\apk-signing"
$keystoreSource = Join-Path $keystoreDir "wingwatch.jks"
$keystore = Join-Path $stagingRoot "wingwatch.jks"
$storePass = if ($env:WINGWATCH_KEYSTORE_PASS) { $env:WINGWATCH_KEYSTORE_PASS } else { "wingwatch-demo" }
if (Test-Path $keystoreSource) {
    Copy-Item -Force $keystoreSource $keystore
} else {
    Invoke-Native -FilePath (Join-Path $JdkHome "bin\keytool.exe") -Arguments @(
        "-genkeypair",
        "-keystore", $keystore,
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

Invoke-Native -FilePath (Join-Path $buildTools "apksigner.bat") -Arguments @(
    "sign",
    "--ks", $keystore,
    "--ks-key-alias", "wingwatch",
    "--ks-pass", "pass:$storePass",
    "--key-pass", "pass:$storePass",
    "--v1-signing-enabled", "true",
    "--v2-signing-enabled", "true",
    "--v3-signing-enabled", "true",
    "--out", $signedApk,
    $alignedApk
) -Description "apksigner sign"

Write-Host "[7/7] verify APK"
Invoke-Native -FilePath (Join-Path $buildTools "apksigner.bat") -Arguments @(
    "verify", "--verbose", "--print-certs", $signedApk
) -Description "apksigner verify"

Copy-Item -Force $signedApk $OutputPath
if (-not (Test-Path $keystoreSource)) {
    New-Item -ItemType Directory -Force -Path $keystoreDir | Out-Null
    Copy-Item -Force $keystore $keystoreSource
}
$apkInfo = Get-Item $OutputPath
Remove-Item -Recurse -Force $stagingRoot -ErrorAction SilentlyContinue
Write-Host ""
Write-Host "APK 构建成功：$($apkInfo.FullName)"
Write-Host "大小：$([math]::Round($apkInfo.Length / 1MB, 2)) MB"
Write-Host "版本：$VersionName (code $VersionCode)，签名密钥：$keystoreSource"
