# Android APK 打包说明

> 「望航」WingWatch 的 Android 安装包是**原生 WebView 壳**：APK 只负责手机端入口与 WebView 能力，真实的盯票、定时巡检、AI 与推送服务运行在电脑后端（`启动服务.ps1` / uvicorn）。不引入 Gradle、AndroidX 或应用商店依赖，使用项目内 Android SDK 命令行工具直接构建。

## 一、产物

- 路径：`dist/wingwatch-v4.7.apk`（`dist/` 已加入 `.gitignore`，不提交二进制）
- 包名：`com.wingwatch.app`；应用名：`望航`
- 版本：`versionName=4.7`，`versionCode=1`
- 最低系统：Android 7.0（API 24）；目标：Android 14（API 34）
- 签名：本地演示用自签名密钥 `tools/apk-signing/wingwatch.jks`（首次构建自动生成，`tools/` 已忽略；v2 + v3 签名）。正式分发请使用自己的密钥并通过 `WINGWATCH_KEYSTORE_PASS` 保护口令；更换密钥会生成新签名，无法覆盖安装旧包。

## 二、构建（PowerShell，项目根目录）

```powershell
# 使用项目内 tools\android-sdk 与本机 JDK（JAVA_HOME 或 -JdkHome）
powershell -ExecutionPolicy Bypass -File .\构建APK.ps1

# 可选参数
powershell -ExecutionPolicy Bypass -File .\构建APK.ps1 `
  -SdkRoot D:\软件大赛\tools\android-sdk `
  -JdkHome C:\Developer\jdk-25.0.5.0.3 `
  -VersionName 4.7 -VersionCode 1 `
  -OutputPath dist\wingwatch-v4.7.apk
```

构建链：`aapt2 compile/link` → `javac --release 11 -parameters` → `d8` → 写入 `classes.dex` → `zipalign` → `apksigner sign/verify`。脚本会检查 `resources.arsc` 未压缩（Android 11+ 要求），构建完成后自动清理系统临时目录中的 ASCII 构建暂存区。

> 注意：`aapt2`/`d8` 在中文路径下读取 `android.jar` 会失败，因此脚本自动把源码与 SDK 必需文件复制到 `%TEMP%\wingwatch-apk-build`（纯 ASCII）执行，产物再复制回 `dist\`；`tools\android-sdk` 本身仍放在项目内、不写全局环境。
>
> `build-tools 34.0.0` 的 d8 在 JDK 25 下遇到无名 `MethodParameters` 会内部 NPE，故 javac 固定加 `-parameters`（脚本已内置）。若手动执行命令请保留该参数。

## 三、工具链（已在项目内就绪，不入库）

- `tools/android-sdk/cmdline-tools/latest/`：Google 官方 `commandlinetools-win-11076708_latest.zip` 解压
- `tools/android-sdk/platforms/android-34/android.jar`
- `tools/android-sdk/build-tools/34.0.0/`（aapt2、d8、zipalign、apksigner）
- JDK：使用本机已有 JDK 25（`C:\Developer\jdk-25.0.5.0.3`，`JAVA_HOME`），不修改全局配置
- 未下载 Gradle / Android Studio；`android/build/`、`tools/`、`dist/` 均不提交

## 四、安装与使用

1. 电脑运行 `.\启动服务.ps1`（或 `-Https`；手机与电脑连接同一 Wi-Fi）。
2. 安装 APK：`adb install -r dist\wingwatch-v4.7.apk`，或把文件拷到手机点击安装（允许「未知来源应用」安装）。
3. 首次打开填写后端地址，例如 `http://192.168.1.100:8000/u`；只填 `192.168.1.100:8000` 会自动补全 `http://` 与 `/u`。地址保存在本机，下次直接进入。
4. 右上角菜单：**刷新** / **更改服务器地址** / **在浏览器中打开**。
5. 行为说明：
   - 同源页面在 WebView 内打开；飞猪等外部链接、决策卡确认后的官方下单链接交给系统浏览器完成（AI 不代付，需本人操作）。
   - 支持 `<input type=file>` 选择截图（AI 帮填/付款截图核验）；麦克风权限弹窗按需申请（语音仍需 HTTPS 安全上下文）。
   - **原生系统通知**：页面顶部「开启通知」或首次提交委托时申请通知权限（Android 13+ 为 `POST_NOTIFICATIONS` 运行时权限），决策卡/待付款/出行提醒等触发 `notify()` 时通过 `window.WingWatchAndroid.notify(title, body)` 调用 Android `NotificationManager` 弹出系统通知（通知渠道「望航提醒」，点击通知回到 App）。App 在前台或退到后台但进程存活时生效；App 被系统彻底杀掉后需依赖后端外部通道（飞书/企业微信/钉钉/Webhook）或浏览器 HTTPS PWA 的 Web Push。Android WebView 本身不支持 Web Push，因此「我的数据 → Web Push」关页推送仍需在浏览器 HTTPS 下使用。
   - 「导出 JSON 审计包」「加日历 .ics」通过原生桥接（`window.WingWatchAndroid.saveBase64`）保存到系统「下载/WingWatch」目录（Android 10+ 使用 MediaStore，无需存储权限），并弹出保存位置提示。
   - 使用 `-Https` 自签名证书时，WebView 会提示证书不受信任；仅对私有网段（localhost/10.x/172.16-31.x/192.168.x 等）允许用户确认后继续，公网不受信证书直接阻止。

## 五、边界

- APK 不内置 Python 后端与数据库；电脑后端未启动、不在同一 Wi-Fi 或防火墙拦截 8000 端口时，应用会先探测后端并显示「服务不可用」提示（含连接地址与原因），提供重试/更改服务器地址；后端返回 HTTP 5xx 时同样提示服务不可用。
- WebView 壳不提供原生 TWA（Trusted Web Activity）与系统级常驻通知/分享目标；页面关闭后的提醒仍依赖电脑后端配置的 Web Push / 飞书 / Webhook / Bark，或重新打开 App 后通过 WS 获取。
- APK 为本地演示自签名安装包，未上架应用商店；更换构建密钥会导致无法覆盖安装，需先卸载旧版。
- 本次未新增后端/前端依赖；`node_modules` 与 Android SDK 均位于项目本地，不污染全局环境。
