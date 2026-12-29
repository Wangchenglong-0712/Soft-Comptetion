# Android APK 打包说明（纯原生 Jetpack Compose 客户端）

> 「望航」WingWatch 的 Android 安装包是**纯原生 Android 应用**：使用 **Kotlin + Jetpack Compose + Material 3** 构建，不使用 WebView；**以 Web 用户端为主**对齐品牌色（`#2F6DF6` / `#F4F5F7` / `#1B2430` 等 CSS 变量）、单页信息流布局、文案、弹层交互与功能闭环。真实的盯票、定时巡检、AI 与数据存储运行在**服务器后端**（正式部署为 HTTPS 域名，见 [`docs/服务器部署.md`](服务器部署.md)；本机 `启动服务.ps1` / uvicorn 仅用于本地演示模拟服务器运行），APK 不内置 Python 后端。

## 一、产物

- 路径：`dist/wingwatch-v4.12.0.apk`（`dist/` 已加入 `.gitignore`，不提交二进制）
- 包名：`com.wingwatch.app`；应用名：`望航`
- 版本：`versionName=4.12.0`，`versionCode=6`
- 最低系统：Android 7.0（API 24）；目标：Android 14+（compileSdk 36 / targetSdk 36）
- 签名：本地演示用自签名密钥 `tools/apk-signing/wingwatch.jks`（首次构建自动生成，`tools/` 已忽略；v2 签名）。正式分发请使用自己的密钥并通过 `WINGWATCH_KEYSTORE_PASS` 保护口令；更换密钥会生成新签名，无法覆盖安装旧包。

## 二、构建（PowerShell，项目根目录）

```powershell
# 使用项目内 Gradle/Android SDK 与本机 JDK（JAVA_HOME 或 -JdkHome）
powershell -ExecutionPolicy Bypass -File .\构建APK.ps1

# 可选参数（-ServerUrl 注入服务器默认地址，写入 BuildConfig.DEFAULT_SERVER_URL）
powershell -ExecutionPolicy Bypass -File .\构建APK.ps1 `
  -SdkRoot D:\软件大赛\tools\android-sdk `
  -JdkHome C:\Developer\jdk-25.0.5.0.3 `
  -VersionName 4.12.0 -VersionCode 6 `
  -ServerUrl https://wingwatch.example.com `
  -OutputPath dist\wingwatch-v4.12.0.apk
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

1. 在服务器上部署望航后端（按 [`docs/服务器部署.md`](服务器部署.md) 配置 HTTPS 域名，例如 `https://wingwatch.example.com`）；仅本地演示时可运行 `.\启动服务.ps1`（或 `-Https`，模拟服务器运行；模拟器可访问 `10.0.2.2:8000` 或 `adb reverse tcp:8000 tcp:8000` 使用 `127.0.0.1:8000`）。
2. 安装 APK：`adb install -r dist\wingwatch-v4.12.0.apk`，或把文件拷到手机点击安装（允许「未知来源应用」安装）。
3. **服务器优先连接，支持构建注入默认地址与手动修改**：
   - 优先复用已保存的服务器地址（用户填写或上次连接成功）；
   - 其次使用构建时注入的默认服务器地址（`构建APK.ps1 -ServerUrl https://wingwatch.example.com` → `BuildConfig.DEFAULT_SERVER_URL`）；
   - 以上均失败时才进入**本地演示兜底**：检查本机/模拟器宿主地址 `127.0.0.1`、`10.0.2.2`、`10.0.3.2`，再扫描手机当前所在局域网私网网段（HTTP/HTTPS 8000 端口）以模拟服务器运行；
   - 所有候选地址均通过 `/health` 返回的 `{"status":"ok","service":"wingwatch"}` 确认；可在服务不可用页或「我的数据 → 服务器连接」输入服务器地址并点「保存并连接」，成功后持久化并优先复用；全部失败时进入「服务不可用」页并自动持续重试（也可点「重新自动识别」）；运行中断线时也会自动重新连接。
   - 仅对私有网段 HTTPS 自签名证书放行，兼容 `.\启动服务.ps1 -Https` 演示；公网服务器必须使用受信任 HTTPS 证书（如 Let's Encrypt），不受信证书不跳过校验。
4. 单页信息流 + 弹层（对齐 Web 用户端）：
   - **顶部品牌区**：`望航 用户端`、在线状态、使用手册 / ✨ AI 智能体 / AI 记忆 / 跨端 / 搭子 / 我的数据 / 刷新；通知权限提示条；出行提醒助手横幅（已成交机票清单进度与目的地天气）；**AI 守候简报**卡片（查看/生成/刷新）。
   - **决策卡**：蹲到了标签、确认倒计时、含税估算价/乘客构成明细、来源、当地天气、退改签估算、同航线比价、理由与其他选择；待确认支持「同意购买，去飞猪下单 →」（系统浏览器打开官方页面）与「不要了」；超时失效提示。
   - **待付款卡片**：已锁价金额/张数、飞猪官方付款按钮、价格/余票提示、AI 付款截图核验与自动回填、飞猪订单号/实付金额一致性校验、「我已经付好了」/「没付，继续盯」。
   - **正在帮你盯 / 已经结束的 / 历史提醒**：委托卡片展示条件摘要与分程已付进度；操作含「看记录」（回执时间线与审计链校验结果）、「立即查真实价」、「AI 模拟下单核价」、「Pareto 备选」、「等待体检（What-if 采纳）」、「未命中诊断」、「AI 时机预测与解释」、「AI 行程规划（可上传截图/备注）」、「实时情报」、「搭子共享」、「看价格走势」（Canvas 折线图）、「改一下」（结构化表单只提交改动 patch）、「取消」；已结束单支持「提醒助手」（清单进度/勾选/添加/删除/天气，出行前日程）、「加日历」（导出 .ics 到 下载/WingWatch）。
   - **底部主按钮「＋ 选条件，盯真实机票」**：结构化新建弹层，支持单程/往返/多程（缺口程）、日期/灵活日期窗口/往返窗口、成人/儿童/婴儿与整单预算/快捷预算/张数、时段/舱等/航司/航班号/票价档位/最晚到达/最长时长/行李额/退改签/直飞、有效期、免打扰/站外提醒/高优先级；「✨ AI 帮填」支持一句话/截图/🎤 语音输入/按 AI 记忆预填，仅回填草稿需人工确认提交。
   - **AI 智能体**：多轮会话持久化（可恢复历史会话）、SSE 进度推送 + 分段展示（非 token 级流式）输出（`/api/agent/run/stream`）、执行轨迹/模式/降级原因展示、待确认方案卡片（确认执行 / 忽略）、快捷提问、🎤 语音对话（系统语音识别后回填并发送）、新对话（关闭旧会话）。
   - **AI 记忆**：展示自动学习条目、来源/证据/置信度，支持手工设置、清空并暂停学习、重新学习。
   - **跨端连接**：生成飞书一次性绑定码、查看/解绑已绑定渠道，并说明 PWA 分享目标用法。
   - **搭子共享**：邀请码加入（预算/时段/航司/直飞偏好）、我参与的共享列表、发起/查看共享、成员偏好、共识/冲突、应用共识、AI 协调建议、成员保存偏好/退出、决策卡投票、关闭共享/刷新。
   - **我的数据**：服务器连接（显示当前服务器地址、输入/保存服务器地址并连接、重新自动识别）与匿名身份、导出 JSON 审计包（下载/WingWatch）、复制身份恢复码（WW1:）/重新生成/恢复身份、生成 6 位一次性设备迁移码/领取身份、仅本地 AI 数据边界、原生系统通知与后端通道自检（逐通道测试结果）、系统日历只读 webcal 订阅（生成/重新生成/复制/撤销）、删除全部数据并生成新身份。
   - **系统分享目标**：已注册 `ACTION_SEND`（`text/plain`、`image/*`），可从其他 App 分享文字/截图到望航，自动打开「AI 帮填」并生成草稿（不直接提交）。
5. 行为说明：
   - 匿名身份（`user_id + user_secret`）保存在本机 SharedPreferences，首次自动 `POST /api/users/register`；前台凭证失效（401）自动重新注册并重试一次（身份恢复码验证不触发自动重注册）；后台周期同步与通知快捷操作显式关闭自动重注册，避免静默换身份。
   - 前台轮询后端（约 15 秒）刷新委托、决策卡、提醒预取与日报；发现新的待确认决策卡或新待付款委托时弹出原生系统通知（通知渠道「望航提醒」），决策卡通知附带「同意购买 / 暂不」快捷操作（后台线程调用既有确认/拒绝接口，失败提示打开 App 重试；不触发自动重新注册身份）。Android 13+ 通过顶部提示条/我的数据申请 `POST_NOTIFICATIONS`。
   - **后台周期同步**：连接成功后通过 `AlarmManager.setInexactRepeating` 注册约 15 分钟一次的非精确闹钟（`SyncReceiver`，零新增依赖），开机/应用更新后由 `BootReceiver` 恢复；同步委托/决策卡并用本机已见集合（前台与后台共用，按用户隔离）避免重复通知，首次同步只记录基线不补发旧通知。受系统 Doze 省电策略影响可能延后；App 被强制停止后需重新打开。通知栏「同意购买 / 暂不」对网络不可用、身份失效等失败会提示打开 App 重试。
   - 外部官方链接交给系统浏览器完成；App 不内置支付、不代付、不自动下单、不绕过登录/验证码。AI 操作保留待确认方案，由用户确认后执行。

## 五、边界

- APK 不内置 Python 后端与数据库；正式使用需连接已部署的服务器 HTTPS 域名。服务器地址填错、服务器不可达、证书不受信任（公网自签名）或演示时后端未启动/不在同一 Wi-Fi/防火墙拦截 8000 端口时，应用显示「服务不可用」并持续自动重试，可在页面直接修改服务器地址后重新连接；局域网自动扫描仅用于本地演示模拟服务器运行，不是正式部署依赖。
- 原生客户端已覆盖 Web 用户端的核心与高级功能（新建/改单/查价/决策卡/付款闭环/回执审计/走势/诊断/等待体检/时机预测/核价/备选/行程/情报/提醒/日历/搭子/AI 智能体 SSE/记忆/跨端/数据主权/系统通知/分享目标/语音输入），但以下仍以浏览器端为准：管理员看板 `/admin`、浏览器 Web Push（原生端改用本机系统通知：前台约 15 秒轮询 + `AlarmManager` 非精确后台周期同步约 15 分钟一次，受 Doze 影响可能延后，App 被强制停止后需依赖后端外部通知通道，如飞书/企业微信/钉钉/Bark/Webhook；无 FCM 凭据，未接入 FCM 后台推送）、AI 回复语音播报、PWA 桌面安装提示。原生端用前台轮询替代 WebSocket，实时性略低于网页端（约 15 秒）。
- APK 为本地演示自签名安装包，未上架应用商店；更换构建密钥会导致无法覆盖安装，需先卸载旧版。
- 本次 Android 构建依赖（Gradle / AndroidX / Compose / Kotlin）全部位于项目 `tools/` 或通过 Gradle 缓存到 `tools/gradle-home`，不改动用户全局配置；后端/前端运行依赖未新增。
- 本次交付已通过 `构建APK.ps1` 完整构建与签名校验，并用隔离临时数据库对本地后端验证了 Android 端所调用的 REST/SSE 契约（含服务器地址健康检查、建单/改单/回执、决策卡、核验、搭子、日历、智能体流式、恢复码/迁移码、导出/删除等）；受当前环境无 adb/模拟器限制，未在本轮做真机点击回归，真机安装后建议按上述清单抽查服务器地址连接/修改与核心闭环。

## v4.11 Android AI 主理值守补充

- 首页在每日简报下新增「AI 值守站会」卡片（AI 值守回合动态、待确认策略建议、站会待确认方案、快捷回复与输入框；改单仍只出待确认方案，确认后生效）。
- 委托工具新增「AI 策略师」（主策略/放宽阶梯/历史备选/待确认建议）与「AI 代办：开/关」分级授权切换（`ai_autonomy=advise|assist`）；新建委托表单底部新增 AI 分级授权选择（默认 `assist`）；委托卡片显示「AI 代办可逆小事」标识。
- 决策卡内嵌「AI 购买顾问」（推荐、摘要、历史备选、风险与来源标注）。
- 顶部新增「AI 值守室」入口：每周等待复盘、可采纳/忽略的偏好观察、AI 可逆小代办（可撤销）与完整值守日志。
- v4.12：新建委托与解析默认 `ai_autonomy=assist`（Android `Models.kt`/`Parsers.kt` 同步），可切回 `advise`；AI 值守室文案更新为默认助手代办与 6 类可逆小代办；版本升级至 4.12.0（versionCode=6），`LogicTest` 7 项 JVM 单测通过（含新建委托默认 assist 断言）；`dist\wingwatch-v4.12.0.apk`（7.65 MB）Release 构建成功并通过 `apksigner verify` v2 签名校验与 `aapt2` 包信息检查（versionName=4.12.0 / versionCode=6）。

