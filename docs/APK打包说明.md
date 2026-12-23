# Android APK 打包说明（纯原生 Jetpack Compose 客户端）

> 「望航」WingWatch 的 Android 安装包是**纯原生 Android 应用**：使用 **Kotlin + Jetpack Compose + Material 3** 构建，不使用 WebView；界面按 Web 端的品牌色（`#2F6DF6` / `#F4F5F7`）、圆角卡片、顶部栏、底部导航、弹层对话框与状态标签重做。真实的盯票、定时巡检、AI 与数据存储仍运行在电脑/服务器后端（`启动服务.ps1` / uvicorn），APK 不内置 Python 后端。

## 一、产物

- 路径：`dist/wingwatch-v4.7.apk`（`dist/` 已加入 `.gitignore`，不提交二进制）
- 包名：`com.wingwatch.app`；应用名：`望航`
- 版本：`versionName=4.7`，`versionCode=1`
- 最低系统：Android 7.0（API 24）；目标：Android 14+（compileSdk 36 / targetSdk 36）
- 签名：本地演示用自签名密钥 `tools/apk-signing/wingwatch.jks`（首次构建自动生成，`tools/` 已忽略；v2 + v3 签名）。正式分发请使用自己的密钥并通过 `WINGWATCH_KEYSTORE_PASS` 保护口令；更换密钥会生成新签名，无法覆盖安装旧包。

## 二、构建（PowerShell，项目根目录）

```powershell
# 使用项目内 Gradle/Android SDK 与本机 JDK（JAVA_HOME 或 -JdkHome）
powershell -ExecutionPolicy Bypass -File .\构建APK.ps1

# 可选参数
powershell -ExecutionPolicy Bypass -File .\构建APK.ps1 `
  -SdkRoot D:\软件大赛\tools\android-sdk `
  -JdkHome C:\Developer\jdk-25.0.5.0.3 `
  -VersionName 4.7 -VersionCode 1 `
  -OutputPath dist\wingwatch-v4.7.apk
```

构建链：`Gradle 9.9.4` + `Android Gradle Plugin 9.5.3` + `Kotlin Compose Compiler Plugin 2.2.10` → `assembleRelease`（Kotlin 编译 / Compose 编译 / AAPT2 资源 / R8 DEX / 签名）→ `apksigner verify` → `aapt2 dump badging`。

> 注意：`aapt2` 在中文路径下读取 `android.jar` 会失败，因此脚本自动把 Gradle 工程与 SDK 必需文件复制到 `%TEMP%\wingwatch-gradle-build`（纯 ASCII）执行，产物再复制回 `dist\`，完成后清理临时目录；Android SDK/Gradle 缓存仍保留在项目 `tools\` 下（不入库）。
>
> 首次构建会从 Google Maven / Maven Central / Gradle Plugin Portal 下载 AndroidX / Compose / Kotlin 依赖到项目内 `tools\gradle-home`（通过 `GRADLE_USER_HOME` 指定，不写用户全局 `~/.gradle`）。

## 三、工具链（均位于项目本地，不入库）

- `tools/gradle/gradle-9.9.4/`：Gradle 9.9.4 发行包（从 `gradle-9.9.4-bin.zip` 解压）
- `tools/android-sdk/cmdline-tools/latest/`：Google 官方命令行工具
- `tools/android-sdk/platforms/android-36/android.jar`
- `tools/android-sdk/build-tools/36.0.0/`（aapt2、apksigner 等）
- `tools/gradle-home/`：Gradle 依赖缓存与转换产物（AndroidX / Compose / Kotlin / AGP）
- JDK：使用本机已有 JDK 25（`C:\Developer\jdk-25.0.5.0.3`，`JAVA_HOME`），不修改全局配置
- `android/` 为 Gradle 工程（`settings.gradle.kts` / `build.gradle.kts` / `app/build.gradle.kts` / `app/src/main/java/...`）；`android/.gradle/`、`android/app/build/`、`android/local.properties` 不入库

## 四、安装与使用

1. 电脑运行 `.\启动服务.ps1`（或 `-Https`；手机与电脑连接同一 Wi-Fi）。
2. 安装 APK：`adb install -r dist\wingwatch-v4.7.apk`，或把文件拷到手机点击安装（允许「未知来源应用」安装）。
3. 首次打开填写后端地址（如 `http://192.168.1.100:8000`，只填 `IP:端口` 会自动补全 `http://`）；App 先探测 `/health`，后端未启动会提示「服务不可用」并提供重试/更改服务器地址。地址保存在本机，下次直接进入。
4. Compose 原生界面（Material 3）：
   - **顶部栏**：望航 WingWatch + 刷新 / 设置；**底部导航**：委托 / 决策卡 / AI / 我的。
   - **委托**：顶部主按钮「新建真实机票委托」输入一句话（如「明天福州飞成都的机票，预算800，两张」）→ 后端解析预览 → 确认创建并自动激活；圆角卡片显示状态标签、预算/数量/有效期/条件；支持「立即查价」「回执」「取消委托」，待付款卡片支持「去官方付款」（系统浏览器打开飞猪官方页）、「我已付款」（回填飞猪订单号/实付金额）、「没付，继续盯」「截图核验」。
   - **决策卡**：卡片展示标题、价格 × 数量 = 总价、倒计时截止、理由与来源；待确认卡片支持「同意购买」（真实单锁定意向价并在系统浏览器打开官方页面，AI 不代付）与「不要了」。
   - **AI 智能体页**：多轮对话（`POST /api/agent/run` 保存 `session_id`），快捷提问「我的委托 / 帮我蹲… / 今天有什么要提醒的？」，回复中的待确认方案显示「确认执行 / 忽略」（调用 `/api/agent/sessions/{sid}/proposals/{pid}/confirm|reject`），支持「新对话」。
   - **行程规划 / 实时情报**：委托卡片「行程规划」调用 `GET/POST /api/orders/{id}/trip-plan`（可填备注生成，展示来源、摘要、航班事实、时间线、建议与清单）；「实时情报」调用 `GET /api/intel/orders/{id}` 展示天气/空气质量、机场 METAR/TAF、航班动态、接驳、节假日与汇率。
   - **付款截图 AI 核验**：待付款委托「截图核验」通过系统图片选择器选择截图，Native 压缩后转 base64 上传 `POST /api/orders/{id}/payment/proof-analyze`，展示识别字段/校验项/可信度/说明；可「回填到付款表单」并携带 `proof_invocation_id` 确认付款。
   - **搭子共享**：委托卡片「搭子」调用 `POST /api/orders/{id}/share` 生成邀请码并展示成员偏好、多人共识与冲突；支持「刷新」「AI 协调」（`/api/shares/{code}/mediate`）、「应用共识」（`/api/orders/{id}/share/apply`）、决策卡「同意/再等等」投票、「关闭共享/退出共享」；「我的 → 搭子共享」支持输入邀请码/昵称加入（`/api/shares/join`）、打开共享（`/api/shares/{code}`）与查看我参与的共享（`/api/shares`）。
   - **系统日历订阅**：「我的 → 系统日历订阅」调用 `GET/POST/DELETE /api/me/calendar/subscription` 生成/重新生成只读 webcal 链接、复制链接与撤销（旧链接立即失效）。
   - **我的**：服务器/匿名身份、原生系统通知状态与测试/设置、导出 JSON 审计包到系统「下载/WingWatch」（Android 10+ 使用 MediaStore，无需存储权限），以及删除全部数据并生成新身份。
5. 行为说明：
   - 匿名身份（`user_id + user_secret`）保存在本机 SharedPreferences，首次自动 `POST /api/users/register`；凭证失效（401）自动重新注册并重试一次。
   - 原生轮询后端（约 15 秒一次）刷新委托与决策卡；发现新的待确认决策卡或新待付款委托时弹出原生系统通知（通知渠道「望航提醒」，点击回到 App）。顶部通知横幅与「我的 → 系统通知」可申请 Android 13+ 的 `POST_NOTIFICATIONS` 权限。
   - 原生网络层（`ApiClient.kt`，`HttpURLConnection` + `org.json`）仅对私有网段（localhost/10.x/172.16-31.x/192.168.x 等）的 HTTPS 自签名证书放行，兼容 `.\启动服务.ps1 -Https`；公网不受信证书不跳过校验。
   - 外部官方链接交给系统浏览器完成，App 不内置支付、不代付、不自动下单、不绕过登录/验证码。

## 五、边界

- APK 不内置 Python 后端与数据库；电脑后端未启动、不在同一 Wi-Fi 或防火墙拦截 8000 端口时，应用显示「服务不可用」。
- 原生客户端覆盖**核心真实机票闭环**（建单、盯守列表、查价、决策卡确认/拒绝、待付款回填/放弃、回执、数据导出/删除、原生系统通知）以及**智能体对话、行程规划、实时情报、付款截图核验、搭子共享、系统日历订阅**等高级功能页面；语音输入、AI 守候日报/价格预测/核价、分享目标、Web Push 与管理员看板仍在浏览器端使用，后续可按需继续补齐。
- App 在前台或退到后台但进程存活时可轮询并弹原生通知；App 被系统彻底杀掉后不会保持连接，此时需依赖后端已配置的外部通知通道（飞书/企业微信/钉钉/Bark/Webhook）或浏览器 HTTPS PWA 的 Web Push。
- APK 为本地演示自签名安装包，未上架应用商店；更换构建密钥会导致无法覆盖安装，需先卸载旧版。
- 本次新增的 Android 构建依赖（Gradle / AndroidX / Compose / Kotlin）全部位于项目 `tools/` 或通过 Gradle 缓存到 `tools/gradle-home`，不改动用户全局配置；后端/前端运行依赖未新增。
