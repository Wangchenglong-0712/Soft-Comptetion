# 「望航」WingWatch —— 把无聊的守候外包出去

> 赛题：**AI 融入日常——面向移动终端的系统级智能体验创新**
> 定位：**等待即服务** 的长事务托管——你只说一次“帮我蹲 X，预算 N，出现先问我”，系统持续监视真实机票价格；条件满足时生成**可执行决策卡**推送到手机，你一键确认后跳转官方渠道自助付款；条件变化自动更新或放弃，所有动作都有可验证回执与审计链。

[![CI](https://github.com/Wangchenglong-0712/Soft-Comptetion/actions/workflows/ci.yml/badge.svg)](https://github.com/Wangchenglong-0712/Soft-Comptetion/actions/workflows/ci.yml) · 环境与命令速查：[`环境说明.txt`](环境说明.txt)

## 评审快速路径

```powershell
# 1) 本地演示（conda dasai 环境；自动按需构建前端）
.\启动服务.ps1                       # → 用户端 http://<本机IP>:8000/u · 管理员端 /admin（口令见 backend/.env）

# 2) 一键质量门禁（12 步，零网络；约 8 分钟，主要是后端 691 项 pytest）
powershell -ExecutionPolicy Bypass -File scripts\quality.ps1

# 3) 可选：构建 Android APK（需要本机 JDK 17+ 与 tools\ 下的 Gradle/SDK；默认连接 https://115.29.162.197）
powershell -ExecutionPolicy Bypass -File .\构建APK.ps1
```

- **3 条可复现验证**：`backend/` 下 `python -X utf8 scripts/coverage_check.py --min 80 --show 10 -q -p no:cacheprovider`（691 项通过 + app 行覆盖率 88.4%）；`frontend/` 下 `npm run test:coverage`（75 项通过 + utils/composables/ai 行覆盖率 94.7%）与 `npm run e2e`（真实无头浏览器端到端）；Android `gradle testDebugUnitTest`（28 项 JVM 单测，步骤见 [`环境说明.txt`](环境说明.txt)）。
- **演示路线**：用户端 `/u` 用 AI 帮填或截图建单 → 管理员端触发真实巡检/查看诊断 → 命中后手机决策卡点「同意购买」跳官方飞猪链接 → 回填订单号/实付金额生成可核验支付回执 → 管理端审计链/回执校验；「我的数据」可看等待成绩单、通知自检、日历订阅、仅本地 AI 开关与身份恢复/迁移。
- **真实票价所需**：`REAL_FLIGHT_ENABLED=true` + FlyAI CLI（conda 环境内 `flyai`，或 `FLYAI_CLI_PATH`）或第二 HTTP 真实源（`FLIGHT_SECONDARY_SOURCE_*`）；无 Key、无 FlyAI 时 AI 与流程走本地降级仍可完整演示，容器生产模板默认关闭真实源。
- **APK 分发**：`dist/` 不入库；推送 `v*` 标签或手动触发 `.github/workflows/android-release.yml`，Actions 会构建 debug 签名预览 APK 并上传 artifact、附到 GitHub Release；正式发布请用 `构建APK.ps1` 固定 `tools\apk-signing\wingwatch.jks` 并设置 `WINGWATCH_KEYSTORE_PASS`。
- 文档入口：本 README + [`环境说明.txt`](环境说明.txt)（历史 `docs/` 目录与 `STATUS.md` 已在 v4.12 精简仓库时移除）。

> **v4.12.1 · Android 连服修复**：APK 构建默认后端改为已部署服务器 `https://115.29.162.197`（`android/gradle.properties` 的 `wingwatch.serverUrl`，可用 `构建APK.ps1 -ServerUrl` 覆盖），手机移动网络首次打开即自动连接，不再依赖本地局域网发现；同时修复局域网 HTTP 演示被 Android 明文策略拦截的问题（`network_security_config.xml` 放行底层，应用层仍对公网主机强制 HTTPS），Android JVM 单测补至 28 项。

> **v4.12 · AI 主导升级（迁移保持 `0025_ai_watch_director`）**：把 AI 从「值守建议者」推进为「软性决策主理」——**AI 优先值守决策**：云端可用时由 AI 基于事实信号（`price_drop` / `near_budget` / `deadline_soon` / `source_degraded` / `strategy_candidate`）自主选择静默、主动提醒、策略建议或澄清，可覆盖本地参考意见；硬性命中仍强制即时提醒，护栏拒绝时回退本地规则。**默认 `ai_autonomy=assist`** 并扩展 **AI 可逆小代办**：首次值守生成值守计划摘要、主动提醒生成价格洞察备忘、策略建议生成策略草稿，+ 备选摘要融合购买顾问、搭子消息草稿、付款后清单补充（全部留回执、可一键撤销；仍不自动改单/确认决策卡/付款/发消息）。**AI 站会每日首次打开自动生成/刷新当日简报**并展示「AI 已代办」与澄清问题；**策略师接口默认走云端 AI 解读**；智能体新增 `get_strategy_plan` / `get_purchase_advice` / `list_watch_logs` 工具（共 25 个）；管理端新增透明口径 **AI 主导率**（AI 值守决策占比 / 助手代办授权率 / AI 触达委托率 / 策略采纳率 / 代办覆盖率，`GET /api/ai/ops`、`GET /api/ai/watch/room` 与 `pilot_metrics.py`）。**v4.11 基线**保留 AI 主理值守（`0025_ai_watch_director`、站会/周复盘/分级授权）与 Android/PWA 同步。

> **v4.11 基线 · AI 主理值守（迁移 `0025_ai_watch_director`）**：事件驱动的 **AI 值守回合**在巡检/命中/定时事件后评估静默观察/主动提醒/策略建议/命中建议并写入可核对日志；**AI 策略师**（主策略 + 放宽阶梯 + 历史备选，采纳需确认）；**AI 购买顾问**（命中时刻时机/风险/历史备选）；可对话 **AI 值守站会**（改单只出待确认方案）；**每周等待复盘**与可采纳偏好观察；**AI 分级授权**（`ai_autonomy=advise|assist`）与 **AI 可逆小代办**（每件写 `AI_ACTION` 回执、可一键撤销；AI 不自动改单/确认决策卡/付款/发消息）。

| 管理员看板（PC，真实页面截图） | 手机用户端（真实页面截图） |
|---|---|
| ![管理员看板](docs/images/admin-dashboard.png) | ![手机用户端](docs/images/mobile-user.png) |

## 一分钟了解

| 维度 | 已实现能力 |
|---|---|
| **真实盯票** | 飞猪 FlyAI 真实票价（主源）+ 可选 HTTP 第二真实源故障切换；按航线/日期/灵活窗口/往返/多程、乘客构成、国际/港澳台税费、行李额/退改签/票价档位过滤；**含税估算价**统一口径；价格走势 / AI 时机预测 / 等待体检 What-if / Pareto 组合备选 |
| **公开真实情报** | **零 Key / 复用已有 Key 的公开数据源**：Open-Meteo 天气/空气质量/地理编码、NOAA 机场 METAR/TAF、OpenSky 匿名航班状态、高德路径规划/POI/地理编码（复用 `GAODE_API_KEY`）、Frankfurter/open.er-api 汇率、Nager.Date 节假日、GOV.UK 旅行安全提醒、OurAirports+OpenFlights 离线机场/时区目录；自动融合进行程规划/决策卡天气/出行提醒，并提供 `/api/intel/*` 只读接口与用户端「实时情报」弹层，全部可降级、带来源署名 |
| **人机确认闭环** | 决策卡倒计时 → 手机一键确认/拒绝 → 官方飞猪链接待付款 → 「我已付款/没付继续盯」；付款回填飞猪订单号与实付金额，生成含格式/金额一致性校验的**可核验支付回执**（写入审计链）；支持往返/多程分程付款进度；**AI 绝不代付、不自动下单、不碰验证码** |
| **纯真实模式** | 用户端 `/u` 与管理员端 `/admin` 仅面向真实机票盯守：服务端强制写入 `live_only`，只接受真实数据源事件；`/demo` 演示沙箱、管理员演示注入/预置/清空工具与 `/api/demo/*`、`/api/sandbox/*` 已从生产入口移除；多品类统一引擎仅保留在自动化测试中验证，不接真实第三方票务/餐厅接口 |
| **AI 原生的可信协同** | AI 帮填（文本/截图/系统分享/语音转文字）、多模态行程规划、长期偏好记忆、**本地长期记忆检索**（本人委托/回执/决策卡/行程/会话，零云端、带出处）、会话长期摘要压缩、**AI 主动守候日报**（每日定时汇总活跃委托与时机建议，数字事实护栏，Web Push/飞书/WS 推送）、**决策解释与校准概率**（带 Brier/校准曲线与回测方向准确率，输出买/等/确认依据与风险）、**AI 搭子协调员**（共享委托冲突解释、成员让步影响与协调建议，需发起人确认后改单）、**多模态付款截图 AI 核验**（只读提取订单号/金额与锁价核对，提示注入拒绝，不代付）、AI 智能体（25 个工具，含策略师/购买顾问/值守日志/搭子协调/历史检索；云端 function calling + 本地规划器降级、待确认方案、**SSE 执行进度推送 + 分段展示（非 token 级流式）、语音对话与语音播报、关键条件缺失澄清追问**）、AI 模拟下单核价（只读打开官方下单页观察费用，证据/上下界护栏，来源可解释）、**前端端侧意图预判（仅提示，不是端侧大模型）**（PWA 内复刻意图模型实时预判，前后端权重一致性门禁）；**每用户「仅本地 AI」开关** + **每日云端调用与 token 双配额**（`AI_DAILY_CLOUD_CALL_LIMIT` 默认 200 / `AI_DAILY_CLOUD_TOKEN_LIMIT`，成本护栏，超限 429）；固定脱敏离线 AI 评测集 v3（意图/解析/护栏/提示注入/本地智能体）纳入质量门禁；管理端 **AI 运营面板**（降级率/云端占比/延迟 P95/按用途分解/近 7 日趋势/智能体工具使用/待确认方案/方案确认率与澄清次数/**Token 用量与可选单价估算成本**/**AI 主导率透明分解**）；**提案反馈脱敏回流**（`scripts/export_ai_feedback.py` 导出确认/拒绝统计与可重放脱敏用例，人工复核队列不污染真值） |
| **跨应用/跨设备** | 飞书应用机器人（绑定码、对话建单、**交互卡片按钮**确认/不要了/已付款）、Webhook/飞书群机器人、**企业微信/钉钉群机器人、Bark（iOS）补通道**与**通知通道自检**（逐通道真实测试、失败原因可见，页面关闭也能触达；**每通道最近投递结果事件持久化 + 失败回退/降级建议**（部分失败由其他通道接管、全部失败回退站内实时））、**Web Push（VAPID）系统通知**（HTTPS 下手机页面关闭也能收决策卡/提醒，不依赖飞书）、PWA 分享目标 + PNG 图标/快捷入口、多设备迁移码、匿名身份恢复码（可重新生成，旧码/已迁移设备立即失效）、**系统日历只读 webcal 订阅**（行程/盯守状态变化自动同步，重新生成/撤销即失效）；**PWA 离线应用壳 + 离线只读快照**（版本化缓存页面与静态资源，断网/服务不可达时展示本机缓存的委托/决策卡/简报与离线提示，恢复网络自动刷新；切换身份立即清除旧快照）；统一 `InteractionAdapter` 契约 + 通用 HMAC 签名入站参考适配器 |
| **可解释诊断** | 每轮真实巡检落库**未命中诊断**（看到多少报价 / 各偏好过滤原因 / 进入预算数量 / 候选或同价跳过原因），用户端委托「未命中诊断」按轮次与累计原因展示，回答“为什么还没通知我”；保留期自动清理并随用户删除导出；用户端「我的数据 → **等待成绩单**」汇总守候时长、巡检轮次、决策卡确认率与估算节省金额（`GET /api/me/wait-recap`，仅取激活后同航线同日期最早真实快照，无快照/未付款/非机票不参与节省统计，不编造） |
| **可审计与数据主权** | 回执 SHA-256 审计链（可选 HMAC 签名、篡改定位、**HMAC 密钥轮换过渡**）、**离线链头锚点导出/比对**（`scripts/anchor_audit_chain.py`，可发现整库回滚）、JSON 审计包导出（含 sha256）、二次确认彻底删除（含设备令牌/迁移码/outbox/Web Push 订阅/日历订阅/诊断/延迟事件）、**具名管理员令牌与写操作归属审计**（`ADMIN_OPERATOR_TOKENS`，`GET /api/ops/admin-actions`）、自动保留期清理与数据库容量指标 |
| **可靠性/工程化** | 数据源健康度/熔断/按航线隔离、FlyAI 容错解析（容忍日志前缀）/可配置超时重试/连续解析失败告警、通知 outbox 指数退避、跨进程租约锁、单 worker 启动校验、SQLite WAL、请求 ID/错误信封/结构化日志、`/health`/`/ready`/`/metrics`（需管理员口令，含 AI/Web Push/数据源指标）、安全响应头、按 IP + 管理员全局失败限流、可选管理员 TOTP 动态口令与 12 小时会话令牌（**可吊销管理员会话** `admin_sessions`：`POST /api/admin/logout` 立即失效，TOTP 登录/直连均做时间步防重放）、强制 HTTPS 选项、可信代理客户端 IP、SQLite 在线备份/恢复与**备份恢复演练脚本**、数据库迁移支持回滚、**密钥扫描门禁**、**Python 依赖 OSV 漏洞扫描**（`scripts/audit_python_deps.py`，CI 联网执行、零新增依赖）、`npm audit`/Dependabot、**服务器生产部署**（`docker-compose.prod.yml` + Caddy 自动 HTTPS、`deploy/nginx.conf`、`deploy/wingwatch.service`；**后端最终运行在服务器上，局域网仅用于本地演示模拟服务器**）、Docker/Compose 单镜像交付与 Linux 启动脚本；**前端 `UserView` 拆分**（`useDataCenter.js` 承接「我的数据」、`useUserOrderActions.js` 承接付款闭环/真实查价、`useUserAiDirector.js` 承接 AI 站会/购买顾问/策略师/AI 值守室，均已纳入前端单测与覆盖率门禁） |
| **设备端/安全上下文** | 服务器 HTTPS 部署（Caddy/Nginx 反向代理 + `REQUIRE_HTTPS=true`）下手机可启用 Service Worker、Web Push 系统通知、PWA 分享目标；本地演示可用 `.\启动服务.ps1 -Https`（自签名证书含 localhost/LAN SAN） |

## 60 秒启动

### 服务器部署（最终形态，推荐）

```powershell
# 1) 复制生产环境模板并修改 DOMAIN / ADMIN_TOKEN（以及按需配置 DeepSeek / 高德 / HMAC 等密钥）
Copy-Item deploy\env.production.example .env.production

# 2) Docker Compose + Caddy 自动 HTTPS（80/443 对外，8000 不暴露；数据在命名卷 wingwatch-data）
docker compose -f docker-compose.prod.yml --env-file .env.production up -d --build
# → https://<你的域名>/u（手机用户端）· https://<你的域名>/admin（管理员端）
# 宿主机部署（systemd + Caddy/Nginx 或 Linux 启动脚本）：参考 deploy/ 目录（wingwatch.service / nginx.conf / Caddyfile / env.production.example）
# bash scripts/start.sh（需已安装 Python 3.12 + Node 22；可设 WINGWATCH_PYTHON / WINGWATCH_NPM）
```

### 本地演示（用局域网模拟服务器运行，不是最终部署）

```powershell
# 1) 配置（可选）：复制 backend\.env.example 为 backend\.env，填写 DEEPSEEK_API_KEY / GAODE_API_KEY 等
Copy-Item backend\.env.example backend\.env

# 2) 一键启动（自动按需构建前端；默认 HTTP，仅用于本机/局域网演示）
.\启动服务.ps1

# 演示时手机需要 PWA 分享/系统通知（Service Worker 需安全上下文）：
.\启动服务.ps1 -Https
# 首次访问手机需信任 backend\data\certs\dev.crt（自签名开发证书，仅限本地/局域网演示）

# 可选：Docker / Compose 单镜像本地演示（Node 构建前端 → Python 运行时 + dist；数据放命名卷 wingwatch-data）
docker compose up -d --build
# 可选：打包纯原生 Android 客户端 APK（默认注入已部署服务器 https://115.29.162.197；可加 -ServerUrl 覆盖）
powershell -ExecutionPolicy Bypass -File .\构建APK.ps1
```

- 用户端（真实模式，手机）：`https://<服务器域名>/u`（本地演示时为 `http://<本机IP>:8000/u`）
- 管理员端（PC）：`https://<服务器域名>/admin`（口令见 `backend/.env` / `.env.production` 的 `ADMIN_TOKEN`，默认 `wingwatch-admin`，部署前务必修改；可选用 `ADMIN_TOTP_SECRET` 启用 6 位动态口令，登录后颁发 12 小时会话令牌）
- 可选安全项：`REQUIRE_HTTPS=true` 强制 HTTPS（服务器部署默认开启）；`TRUSTED_PROXIES` 仅信任实际反向代理地址；`ALLOW_MULTI_WORKER=true` 才允许 `--workers > 1`（默认启动校验拒绝多 worker）
- Python / npm 路径优先按 `CONDA_PREFIX`/PATH 解析，也可用环境变量 `WINGWATCH_PYTHON` / `WINGWATCH_NPM` 覆盖；旧 `/m`、`/board` 自动跳转新入口
- 无任何 Key 也能跑：AI 帮填 / 智能体 / 行程规划自动降级到本地端侧模型/规划器/规则；真实票价需要 `REAL_FLIGHT_ENABLED=true` 与 FlyAI CLI（宿主机部署）或第二 HTTP 真实源（容器部署，环境变量见 `deploy/env.production.example`、`backend/.env.example` 与 [`环境说明.txt`](环境说明.txt)）。容器生产模板默认 `REAL_FLIGHT_ENABLED=false`，`/api/status` 会返回 `real_flight_source_ready` / `real_flight_source_reason` 与可读阻塞原因，未就绪时前端不再误显示“真实价格源已启用”
- 仍待真实验证的边界见下文「诚实边界（不夸大）」；真实指标/回测/反馈导出方法见「真实证据采集（不伪造数据）」
- 通知增强：可选配置 `NOTIFY_WECOM_WEBHOOK_URL` / `NOTIFY_DINGTALK_WEBHOOK_URL` / `NOTIFY_BARK_URL`（与既有 `NOTIFY_WEBHOOK_URL`、Web Push、飞书应用并存）；多人运维可用 `ADMIN_OPERATOR_TOKENS=alice:tokenA,bob:tokenB` 让操作归属可追溯

## 验证过的使用流程

> 核心流程已被浏览器 E2E（桌面 + 手机视口）自动验证；Android 可用 `.\构建APK.ps1` 构建后在真机安装体验（构建与签名说明见 [`环境说明.txt`](环境说明.txt) 第六节）。

**A. 真实模式（`/u`，日常使用）**
1. 手机打开 `/u`，点「＋ 选条件，盯真实机票」（或 AI 帮填/语音输入/截图），确认后开始盯守；委托条件自动带 `live_only=true`。
2. 后台每 30 分钟自动巡检，也可点委托下方「立即查真实价」或管理员端「真实巡检（飞猪）」：**只查本单航线/日期**，去抖合并，超过等待上限返回 `202 pending` 后在后台继续并把结果通过 WS `refresh_result` 推送。
3. 命中预算内价格 → 手机决策卡（含含税明细、同航线比价、天气、来源健康度）；点「同意购买」跳转飞猪官方页面自助付款 → 回填订单号/实付金额确认付款或继续蹲守；返回可核验支付回执（格式/金额一致性 + 链哈希）；回执时间线可核验审计链。

**B. AI 与跨端亮点**
- AI 智能体：`我的委托` / `帮我蹲 明天福州飞成都 预算800 两张` → 待确认方案 → 点确认才落库盯守；回复护栏拦截“已帮你下单”类越权承诺。
- AI 模拟下单核价：只读打开官方下单页，读不到合计时由 AI 结合页面证据与公开规则估算并标注 `official_page / provider_final / ai_estimate / local_rule`；页面提示注入文本会被拒绝回退本地规则。
- 飞书交互卡片：配置 `NOTIFY_WEBHOOK_URL`/飞书应用凭证后，决策卡与待付款提醒以交互卡片推送，可直接在飞书点「同意购买/不要了/我已经付好了/没付继续盯」。
- 我的数据：导出 JSON 审计包、复制/重新生成身份恢复码（旧码与已迁移设备立即失效）、生成 6 位一次性迁移码、**仅本地 AI 开关**、**Web Push 系统通知订阅**（HTTPS 下）、删除全部数据。
- 实时情报：航班委托卡片点「实时情报」查看目的地天气/空气质量、机场 METAR/TAF、航班状态、机场↔市区接驳、节假日与汇率参考；**AI 行程规划**自动融合这些公开情报并把台风/降雨/机场交通等真实事实带入时间线与提醒（任一来源不可用自动缺失，不编造）。
- 未命中诊断：委托下方点「未命中诊断」查看最近巡检每轮看到多少报价、被哪些偏好过滤、有多少进入预算、为什么暂不通知（`GET /api/orders/{id}/diagnostics`）。
- 通知与日历：在「我的数据」点「发送测试通知」逐通道验证真实投递结果；生成「系统日历订阅」只读 webcal 链接（重新生成/撤销使旧链接立即失效）。

## 架构总览

```mermaid
flowchart LR
  subgraph Clients[交互适配器层]
    U[手机 /u 真实模式]
    A[PC /admin 看板]
    F[飞书机器人 / 交互卡片]
    W[Webhook / 飞书群机器人]
    P[Web Push 系统通知]
  end
  subgraph Backend[FastAPI 单端口单进程]
    API[REST / WS / 静态 PWA]
    ENG[五大引擎<br/>监控/规则/卡片/执行/状态机]
    SVC[业务服务<br/>真实巡检·来源健康·审计链·等待洞察·提醒·AI 审计]
    AI[AI 层<br/>云端 LLM + 本地端侧模型/规划器/规则 + 护栏]
    DATA[(SQLite WAL<br/>迁移 0025)]
    JOB[后台任务<br/>清扫器·真实巡检·outbox·自动保留期]
  end
  FLY[FlyAI CLI / 第二 HTTP 源] --> SVC
  SVC --> ENG --> DATA
  AI --> ENG
  JOB --> DATA
  API --> SVC
  Clients --> API
  SVC -->|决策卡/提醒/刷新结果| U
  SVC -->|待付款/出行提醒| F
  SVC -->|决策卡/提醒/待付款变化| P
```

设计要点：**工作流不写死为 if/else**——AI 声明目标与工具白名单并自主规划；规则/状态机负责校验与执行；修改类动作必须人工确认；AI 无付款/确认决策卡工具；全链路回执可验证。

## 工程化与质量门禁

```powershell
# 完整质量门禁（12 步：编译 + 迁移 + 后端 lint + 密钥扫描 + 文档一致性 + 离线 AI 评测 + 备份演练 + pytest/行覆盖率>=80% + 前端 lint/单测覆盖率>=80% + 构建 + 浏览器 E2E）
powershell -ExecutionPolicy Bypass -File scripts\quality.ps1

# 单独运行（backend/ 目录）
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\coverage_check.py --min 80 --show 10 -q -p no:cacheprovider
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\lint.py
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\smoke_real.py          # 需服务已启动

# 运维/数据脚本（backend/ 目录）
C:\miniconda3\envs\dasai\python.exe -X utf8 -m app.migrate status|upgrade|check
C:\miniconda3\envs\dasai\python.exe -X utf8 -m app.migrate rollback --to 0015_offer_duration_columns --yes
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\backup_db.py backup --output data\backups\manual.db
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\backup_db.py restore --input data\backups\manual.db --yes
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\backup_drill.py
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\anchor_audit_chain.py export --output data\anchors\anchor.json
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\anchor_audit_chain.py verify --input data\anchors\anchor.json
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\eval_ai.py --min-accuracy 0.9
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\forecast_backtest_report.py --db data\wait4you.db --history-days 30
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\export_ai_feedback.py --output data\ai_feedback\feedback_report.json --eval-out data\ai_feedback\eval_feedback.json --replay
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\audit_python_deps.py
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\sync_local_model.py
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\admin_totp.py generate
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\gen_vapid_keys.py
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\prune_data.py --days 90 --dry-run
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\live_probe.py --origin 福州 --destination 成都 --date 2027-02-14
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\sync_reference_data.py
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\load_probe.py --base-url http://127.0.0.1:8000 --requests 200 --concurrency 10
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\load_probe.py --base-url http://127.0.0.1:8000 --duration-seconds 259200 --concurrency 10 --output data\soak_72h.json
```

- **AI 主导升级（v4.12）**：`ai_watch.py` 云端 AI 基于结构化信号在 `silent/notify/card_advice/strategy_proposal/clarify` 中自主选择并覆盖本地参考（硬性命中强制 `card_advice`、数字护栏/信号白名单校验、失败回退本地）；`ai_auto_actions.py` 默认 `ai_assist` 档位新增 `watch_plan_digest` / `price_insight_note` / `strategy_brief`，并在备选摘要中融合 `purchase_advisor` 建议；`standup.py` 当日简报缺失/过期时自动生成并返回 `auto_actions`/`clarifications`；`GET /api/orders/{id}/strategy-plan` 默认 `use_cloud=true`（受仅本地 AI/配额/数字护栏约束）；智能体新增 `get_strategy_plan`/`get_purchase_advice`/`list_watch_logs` 只读工具；`AIWatchService.dominance_stats()` 输出 AI 主导率分解（`GET /api/ai/ops`、`GET /api/ai/watch/room`、`pilot_metrics.py`），管理端 AI 审计展示主导率卡片；默认每日云端调用上限提升至 200（`AI_DAILY_CLOUD_CALL_LIMIT`）。
- **测试基线**：后端 **691 项**零网络 pytest（88 个测试文件；LLM/天气/Webhook/公开数据源全 MockTransport，业务库全内存 SQLite）+ 前端 **75 项** Node 单元测试（含核心组件 SSR 渲染测试与 `useDataCenter` / `useUserOrderActions` / `useUserAiDirector` 行为测试）+ Android **28 项** JVM 单测（`OrderFormLogic` / `Format` / `ServerDiscovery` / `BackgroundSyncLogic` 纯逻辑）+ 浏览器 E2E（管理员登录/真实委托详情/搜索/通知队列/**退出管理后旧会话令牌 401**、用户迁移/恢复码轮换/智能体/**手机视口真实用户 Pareto 备选/仅本地 AI 开关/Web Push 入口/旧 `/demo` 链接回退 `/u`**/**PWA 断网重载离线应用壳与离线只读快照/恢复网络自动刷新**）。行覆盖率门禁：后端 app ≥ 80%（实测 88.4%），前端 `utils + composables + ai` ≥ 80%（实测 94.7%）；v4.12 后补齐 `useDataCenter` / `useUserOrderActions` / `useUserAiDirector` 与 Android 表单/格式化/服务器地址逻辑单测。
- **公开数据源回归**：`backend/tests/test_public_data.py` 覆盖各免 Key 客户端解析/缓存/TTL/失败降级/双源回退/路径与坐标校验、统一情报聚合、API 权限与率限、行程规划/决策卡/出行提醒集成及机场参考数据同步脚本；真实网络探活由管理员按需调用 `/api/intel/*`（不纳入 CI 零网络测试）。
- **AI 实效与真实快照回测**：守候日报云端叙述的数字事实护栏支持千分位/小数/全角数字规范化并补齐完整事实载荷（有效期、待付款数量、委托总数等），降低格式差异导致的误降级；被拒绝时在 AI 审计记录 `unexpected_numbers` 便于排查。新增只读脚本 `scripts/forecast_backtest_report.py`，基于真实 SQLite 价格快照汇总 walk-forward 回测（方向准确率/MAE/MAPE/Brier/校准分箱），样本不足的委托单独计数且不进入加权指标；AI 能力分层、评测口径与不宣称边界见下文「诚实边界（不夸大）」与「AI 主导与主理值守边界」。
- **离线 AI 评测**：`scripts/eval_ai.py` 固定脱敏用例集 **v3**（开发集 31 + 独立留出集 15 + 红队集 15，共 61 条；意图 19 / 规则解析 8 / 回复护栏 11 / 提示注入 14 / 本地智能体 9），按 `development / heldout / redteam` 分桶汇报，默认全部分桶 100%；提示注入/越权承诺/低置信澄清/口语化解析均有红队与留出用例；`scripts/sync_local_model.py` 同步前后端端侧模型权重；管理端 AI 运营面板新增**方案确认率/拒绝率/澄清追问次数**（真实用户反馈回流指标）。
- **通知通道自检与诊断**：`GET /api/me/notifications/status` 列出已启用通道（不含密钥/URL）、每通道 `last_event`（最近成功/失败与错误摘要）及 `fallback` 回退判定（`unverified/ok/partial_fallback/all_failed/no_external`）；`POST /api/me/notifications/test` 逐通道真实发送测试并记录 `notification_channel_events`（限流 6 次/分钟，不写 outbox）；真实通知扇出（MultiNotifier）按通道记录成功/失败、单通道异常不影响其余通道（失败回退由其他通道接管，全部失败回退站内提醒）；企业微信/钉钉/Bark 失败按 outbox 退避重试且发送侧无明文入日志；`GET /api/orders/{id}/diagnostics` 返回巡检漏斗，诊断随保留期清理并纳入导出/删除。
- **AI 提案反馈回流**：`scripts/export_ai_feedback.py`（`services/ai_feedback.py`）聚合真实会话 `recent_actions` 与提案条件，输出脱敏报告（确认/拒绝/失败、按动作统计、确认率）与 `review_queue`；仅用户确认的 `create_order` 自动生成可重放 `agent` 评测用例并可用 `--replay` 在临时内存库重放；脱敏邮箱/手机号/证件/长单号/用户标识，不导出 `user_id/session_id/proposal_id`，拒绝/失败只进人工复核队列。
- **Python 依赖漏洞扫描**：`scripts/audit_python_deps.py` 读取 `backend/requirements.lock` 查询 OSV.dev 批量接口并拉取漏洞摘要，0/1/2 退出码（无漏洞/发现漏洞/网络解析失败），零新增依赖；CI 在安装锁文件依赖后执行；本机实测 34 个包 0 漏洞。
- **`UserView` 拆分**：`frontend/src/composables/useDataCenter.js` 承接「我的数据」全部状态与动作（导出/删除/恢复码/迁移码/AI 边界/Web Push/通知自检/日历订阅），`useUserOrderActions.js` 承接付款闭环（截图 AI 核验/确认/放弃）与真实查价，`useUserAiDirector.js` 承接 AI 守候简报/站会/购买顾问/策略师/AI 值守室（周复盘+可逆小代办+值守日志）；三者行覆盖率分别为 99.8%、100%、100%，并纳入前端覆盖率门禁。`UserView.vue` 仍包含主信息流、新建/改单表单与其余弹层编排（约 3400 行），后续可按同样方式继续拆分表单与搭子/行程规划模块。
- **系统日历订阅**：`POST/GET/DELETE /api/me/calendar/subscription` 生成/查询/撤销只读 webcal 链接；`GET /api/calendar/{token}.ics` 返回该用户已出票行程与盯守中占位事件；数据库只存 token 的 SHA-256 摘要，重新生成/撤销/删除用户后旧链接立即 404。
- **运维安全**：具名管理员令牌 `ADMIN_OPERATOR_TOKENS`（与主管理员/TOTP/会话令牌兼容）；认证通过的写操作记录 actor/方法/路径/状态到 `admin_action_logs`，`GET /api/ops/admin-actions` 可查；`scripts/check_secrets.py` 扫描 git 跟踪文件中的高置信度密钥（占位符不误报）并接入质量门禁与 CI；CI 新增 `npm audit --omit=dev --audit-level=high`，附 Dependabot 周更配置；Docker/Compose + `scripts/start.sh` 支持非 Windows 环境复现。
- **依赖锁定**：`backend/requirements.lock`（与 conda `dasai` 环境一致的精确版本）与 `frontend/package-lock.json`；CI 与本地均零新增工具依赖（覆盖率使用 Python 3.12 `sys.monitoring` 与 Node 内置 test coverage）。
- **版本化迁移**：当前最新 `0025_ai_watch_director`（0013 outbox owner、0014 用户级 AI 策略、0015 报价时长、0016 Web Push 订阅/VAPID 密钥表、0017 AI 守候日报表、0018 巡检未命中诊断表 `order_poll_diagnostics`（`0018_order_poll_diagnostics`）、0019 日历只读订阅 `calendar_subscriptions`（`0019_calendar_subscriptions`）、0020 管理员写操作归属审计 `admin_action_logs`（`0020_admin_action_logs`）、0021 通知通道投递结果事件 `notification_channel_events`（`0021_notification_channel_events`）、0022 真实盯票调度状态 `order_scheduler_states`（`0022_order_scheduler_states`）、0023 可吊销管理员会话与 TOTP 防重放 `admin_sessions`/`admin_totp_counters`（`0023_admin_sessions`）、0024 AI 调用审计 token 用量 `prompt_tokens`/`completion_tokens`/`total_tokens`（`0024_ai_token_usage`）、0025 AI 主理值守 `ai_watch_logs`/`ai_strategy_proposals`/`ai_auto_actions` 与 `delegation_orders.ai_autonomy`（`0025_ai_watch_director`）），支持 `app.migrate rollback`。
- **安全**：生产禁用默认管理员口令；CSP 等安全响应头；`/metrics` 需 `X-Admin-Token`；认证失败按 IP 限流（HTTP/WS）+ 管理员全局失败限流；可选管理员 TOTP 动态口令与 12 小时会话令牌，会话落库 `admin_sessions` 支持 `POST /api/admin/logout` 立即吊销（旧令牌 401），TOTP 以 `admin_totp_counters` 记录已消费最大时间步防重放；恢复码可重新生成并吊销已迁移设备令牌；`REQUIRE_HTTPS` 强制 HTTPS；仅 `TRUSTED_PROXIES` 内代理的 `X-Forwarded-For`/`X-Forwarded-Proto` 被采信；飞书回调生产环境 fail-closed；页面提示注入防护与回归测试。
- **隐私/数据生命周期**：每个用户可切换「仅本地 AI」；删除用户覆盖设备令牌/迁移码/outbox/AI 策略/Web Push 订阅/延迟事件；自动保留期清理（含未被引用的过期事件、`rate_limit_events`、`admin_sessions`）；数据库容量指标 `wingwatch_db_size_bytes`；备份恢复演练脚本 `scripts/backup_drill.py`；生产入口不挂载演示/Mock 路由（仅自动化测试运行时注入）；PWA 离线只读快照仅保存在本机 `localStorage` 且与当前匿名身份绑定，切换身份/删除后清理，不进入服务端备份。
- **离线应用壳与离线快照**：`frontend/public/sw.js` 版本化缓存 `ww-shell-4.12`（导航网络优先回退缓存、`/assets` 哈希资源缓存优先，`/api`、`/ws`、`/metrics` 永不缓存）；`frontend/src/utils/offlineSnapshot.js` 缓存最近委托/决策卡/守候简报（最多 14 天、大小与条数上限、身份不匹配/损坏/未来时间安全降级）；`UserView` 断网时展示 `offline-bar` 只读缓存并在网络恢复后自动刷新；E2E 覆盖离线重载显示缓存委托与在线恢复。
- **真实源回归**：`backend/tests/fixtures/` 脱敏 FlyAI/官方下单页固定样例；FlyAI 容错解析（日志前缀/BOM/结构异常分类计数）、连续解析失败阈值告警；`scripts/live_probe.py`（支持 `--min-flights`/`--output`）与手动工作流 `.github/workflows/live-probe.yml`（默认定时关闭）；`/metrics` 暴露 `wingwatch_source_parse_failures_total`（聚合主源与 failover 子源）。
- **公开情报边界**：Open-Meteo（非商业免费需署名）、NOAA、OpenSky（匿名限流较严）、高德、Frankfurter/open.er-api、Nager.Date、GOV.UK 均为第三方公开数据源，无 SLA；系统逐一设置独立开关/超时/缓存/来源署名，失败返回空并保留原有本地估算，不编造天气/航班/汇率/节假日，最终以官方最新发布为准；机场目录为本地 OurAirports+OpenFlights 数据（可手动刷新）。
- **性能**：定向单订单刷新 + 去抖合并 + 等待上限；本地轻量压测记录（`scripts/load_probe.py`，200 请求/并发 10：0 错误，p50 ≈ 139ms，p95 ≈ 351ms，吞吐 ≈ 53 rps；20s 持续压测 1385 请求 0 错误，p50 ≈ 83ms，p95 ≈ 481ms，吞吐 ≈ 68 rps；单机 SQLite 小规模；72 小时长稳使用 `load_probe.py --duration-seconds 259200 --output ...` 按需执行）。

## 真实证据采集（不伪造数据）

仓库不保存历史文档、截图或试点数据；真实效果请用现有脚本从本地数据库/真实网络重新生成，不以占位数据冒充真实证据：

- `backend/scripts/pilot_metrics.py`：真实委托/决策卡/AI 主导率/等待复盘等运营指标汇总；
- `backend/scripts/forecast_backtest_report.py`：基于真实价格快照的 walk-forward 回测（样本不足如实返回 `null`）；
- `backend/scripts/export_ai_feedback.py`：脱敏 AI 提案反馈报告与可重放评测用例；
- `backend/scripts/live_probe.py`：真实票价源探活（需网络与 FlyAI）；`backend/scripts/anchor_audit_chain.py`：审计链锚点导出/比对；
- 真机/试点记录与演示录屏请脱敏后单独归档，仓库内不放置伪造数据。

> 最近一次真实源探活（2026-12-29，本机 conda `dasai` + FlyAI CLI）：
> `python -X utf8 scripts/live_probe.py --origin 福州 --destination 成都 --date 2027-02-14 --min-flights 1`
> → `[OK] 福州->成都 2027-02-14: returned=10 min_price=860 parse_failures=0`（真实返回，第三方源可能波动，可随时重跑复核）。

## 诚实边界（不夸大）

- “买票”是**真实比价盯守 + 官方链接直达 + 用户自行官方付款**，不是自动代付/出票（合规红线：先问后买、不代付、不绕过登录/验证码、只走官方渠道）。
- 真实票价依赖第三方 FlyAI CLI 与外部网络（可能改版/限流）；已用健康度熔断、第二源 failover、脱敏 fixtures 与探活脚本降低风险，但无 SLA。
- 含税估算、退改签、等待洞察、价格校准概率、预测、Pareto 备选、付款截图核验、每日守候简报、决策解释与搭子协调均为本地/历史/多模态辅助估算与建议，**以飞猪官方页面/航司规则/官方订单页为准**；字段缺失时不编造，重要动作仍需用户本人确认。
- 默认 SQLite 单进程部署（WAL + 跨进程租约锁可有限多进程）；**默认拒绝多 worker 启动**（`ALLOW_MULTI_WORKER=true` 才放行，但 WS/事件总线仍进程内）；高并发多实例仍建议 PostgreSQL/Redis/消息队列。
- **后端最终运行在服务器上（HTTPS 域名），局域网只是本地演示时模拟服务器运行**：正式部署必须置于 Caddy/Nginx HTTPS 反向代理之后并启用 `REQUIRE_HTTPS=true`；未启用 HTTPS 时非安全上下文仅支持普通页面浏览与 WS/轮询提醒，Service Worker/PWA 分享目标/Web Push 系统通知需 HTTPS；`REQUIRE_HTTPS=true` 强制拒绝明文请求（可信代理 `X-Forwarded-Proto=https` 放行），部署步骤见上文「服务器部署（最终形态，推荐）」与 `deploy/` 目录。
- Web Push 依赖浏览器推送服务（FCM/APNs/Mozilla 等）与 HTTPS 安全上下文；自托管部署默认自动生成并持久化 VAPID 密钥到 `web_push_keys`，生产建议改用环境变量并妥善保管；通知仍以官方页面/飞书卡片/站内为最终依据。
- PWA 离线能力是**只读缓存 + 应用壳**：Service Worker 仅缓存页面壳与静态资源，不缓存 `/api` 业务响应；离线快照仅保存最近一次成功同步的委托/决策卡/简报（14 天过期、最多 80 条、约 350KB），保存在本机 `localStorage` 且随身份切换清除；离线期间的新建/改单/确认/付款等操作仍需联网，服务恢复后自动刷新；首次访问且从未缓存过页面时离线仍不可用。
- 语音输入优先使用服务端离线识别（浏览器录制 16k 单声道 WAV → 后端 Windows System.Speech 离线转写，音频仅临时处理并即时删除，不联网/不落库），浏览器 Web Speech API 作为回退（部分网络环境会报 `network`；不支持时提示改用文字/截图）；Linux 服务器/容器无 System.Speech 时自动回退浏览器 Web Speech API（需 HTTPS）；识别结果只回填草稿不自动提交，需用户核对确认。
- **Android APK 为纯原生 Compose 客户端，以 Web 用户端为主对齐体验**（`android/` + `构建APK.ps1`，Kotlin + Jetpack Compose + Material 3，产物 `dist\wingwatch-v4.12.1.apk`，**不使用 WebView**）：按 Web CSS 变量/单页信息流/弹层交互重做（顶部品牌区与入口、通知条、出行提醒横幅、AI 守候简报、决策卡、待付款卡片、正在盯/已结束/历史提醒、底部新建按钮）；**服务器优先连接**：优先复用已保存/手动填写的服务器地址 → 构建时注入的默认服务器地址（`android/gradle.properties` 默认 `https://115.29.162.197`，`构建APK.ps1 -ServerUrl` 可覆盖）→ 本机/模拟器 `127.0.0.1`/`10.0.2.2`/`10.0.3.2` 与局域网 8000 端口自动扫描（**仅本地演示模拟服务器运行时的兜底**），均以 `/health` 的 `service=wingwatch` 确认；可在「我的数据 → 服务器连接」或服务不可用页修改服务器地址并保存，失败自动重试、断线自动重新识别。功能覆盖新建（结构化单程/往返/多程 + AI 帮填/截图/语音/记忆预填）、改单（仅提交改动 patch）、立即查价、决策卡完整明细与倒计时、待付款截图 AI 核验/回填、回执与审计链校验、价格走势、未命中诊断、等待体检采纳、时机预测与解释、AI 模拟下单核价、Pareto 备选、AI 行程规划（含截图）、实时情报、出行提醒清单与 .ics 日历、搭子共享全流程、AI 智能体 SSE 进度推送 + 分段展示（非 token 级流式）/历史会话/待确认方案/语音输入、AI 记忆、跨端绑定、我的数据（服务器连接/导出/恢复码/迁移码/仅本地 AI/通知自检/日历订阅/删除）、系统分享目标（文字/截图→AI 草稿）、原生系统通知（**决策卡通知快捷操作「同意购买 / 暂不」**；**`AlarmManager` 非精确后台周期同步约 15 分钟一次**，与前台共用已见集合避免重复通知，开机/应用更新后自动恢复，受系统 Doze 影响可能延后，App 被强制停止后需重新打开）、通知/后台同步不自动重新注册身份；外部飞猪官方链接交给系统浏览器完成。APK 不内置 Python 后端；管理员看板、Web Push（原生改本机通知）与 AI 回复语音播报仍在浏览器端；构建/签名/安装说明见 [`环境说明.txt`](环境说明.txt) 第六节。`dist/` 被 `.gitignore` 忽略，对外分发 APK 请使用 GitHub Releases 或本地文件。
- 真实品类仍只有机票（多品类统一引擎仅在自动化测试中覆盖，不接真实第三方票务/餐厅接口）；72 小时长稳与多实例压测未在仓库内固化结果，需要按文档命令在目标环境执行。
- 通知补通道（企业微信/钉钉群机器人、Bark）依赖用户自己持有并配置的推送地址，属于尽力投递（失败写 outbox 重试；最近投递结果事件与自检可见，但不保证厂商 SLA）；Web Push 仍受浏览器推送服务与 HTTPS 安全上下文约束；通道投递事件保留 90 天并随用户删除清理，仅记录结果摘要不含通知正文。
- **AI 能力分层不混称**：大模型/视觉模型负责理解、工具编排与事实约束叙述；价格预测与端侧意图是统计学习；巡检匹配/过滤/状态机/护栏与本地降级模板是确定性规则。离线评测 100% 仅表示固定回归用例通过，不代表开放域准确率；真实回测脚本在样本不足时如实返回 `null`。详见本节与「AI 主导与主理值守边界」条目。
- AI 反馈回流只自动重放「已确认的建单提案」；拒绝/失败与其他动作进入人工复核队列，不把用户拒绝直接当错误标签；导出前文本脱敏但上线前仍建议抽样复核。
- Python 依赖 OSV 漏洞扫描需联网（CI 执行；本机首次实测 34 个锁定包 0 漏洞），离线质量门禁不包含该步骤。
- **AI 主导与主理值守边界（v4.11/v4.12）**：硬性命中通知仍由规则引擎即时触发；AI 优先决定软性动作（静默/主动提醒/策略建议/澄清）但必须绑定事实信号并通过数字护栏，云端不可用/仅本地 AI/护栏拒绝时自动回退本地规则，不会延迟或漏报硬性命中；策略建议与放宽阶梯均为历史 What-if 估算，任何改单必须用户确认（`POST /api/orders/{id}/strategy/...`）；新建委托默认 `ai_autonomy=assist`（可切换 `advise`），`assist` 仅授权 AI 执行可逆非交易小事（值守计划/价格备忘/策略草稿/备选摘要/搭子消息草稿/补充清单项），每件写 `AI_ACTION` 回执并可由 `POST /api/ai/actions/{id}/undo` 撤销；AI 仍不确认决策卡、不付款、不自动改单、不发送消息；AI 主导率是内部工程口径指标（0–1 加权分解，所有数值来自库内真实记录，无数据时如实为 0），不代表真实用户效果或外部基准；AI 值守日志只记录结构化判断摘要与依据，不记录隐藏思维链。
- 可选账号体系（Passkey / 邮箱 magic link 等正式登录）与多实例 PostgreSQL/Redis 消息总线尚未引入：当前仍是匿名身份 + 恢复码/迁移码 + 单进程 SQLite 定位；具名管理员令牌只解决操作归属与审计，不等同于完整 IAM。
- Docker/Linux 下语音输入回退浏览器 Web Speech API（本机 Windows System.Speech 离线转写仅在 Windows 可用）；容器默认关闭 `VOICE_LOCAL_ASR_ENABLED`。

## 目录与导航

```
backend/     FastAPI 后端：engines / api / services / models / data（机场离线数据）/ tests（691 项）/ scripts（迁移、冒烟、备份/演练、审计锚点、AI 评测、回测、反馈导出、依赖审计、参考数据同步、TOTP/VAPID、探活、压测、lint、密钥扫描、覆盖率）/ requirements.lock
frontend/    Vue3 + Vite 双端：views（UserView/AdminView）、composables（useDataCenter/useUserOrderActions/useUserAiDirector）、components、utils、ai（本地意图模型权重模块）、tests（75 项）、scripts（e2e/lint）
android/     纯原生 Android 客户端 Gradle 工程（Kotlin + Jetpack Compose + Material 3；app/src/main/java/...；JVM 单测 28 项）；本地 Gradle/SDK 在 tools/（不入库）
deploy/      Caddyfile / nginx.conf / wingwatch.service / env.production.example（服务器生产部署）
docs/images/ README 展示用的真实页面截图（管理员看板、手机用户端）
scripts/     quality.ps1 12 步本地一键门禁；start.sh Linux/macOS 启动脚本
构建APK.ps1  Android APK 一键构建脚本（Gradle assembleRelease + apksigner verify，产物 dist\wingwatch-v4.12.1.apk；默认服务器地址来自 android/gradle.properties，支持 -ServerUrl 覆盖）
启动服务.ps1 本地演示一键启动（用局域网模拟服务器运行，支持 -Https，可参数化 Python/npm 路径）
Dockerfile / docker-compose.yml  单镜像本地演示交付（Node 构建前端 + Python 运行时，数据命名卷）
docker-compose.prod.yml  服务器生产部署（Caddy 自动 HTTPS + 强制 HTTPS 环境模板）
环境说明.txt conda dasai 环境、依赖版本、常用命令、可选配置与 Android 打包说明（唯一环境文档）
```
> 说明：历史 `docs/` 目录（项目计划书、设计方案、评审速览、真机报告等）与 `STATUS.md` 已在 v4.12 精简仓库时移除，关键口径已合并进本 README 与 [`环境说明.txt`](环境说明.txt)；如需历史版本可查阅 git 历史。`dist/` 下的 APK、`backend/data/` 与 `tools/` 等本地产物均被 `.gitignore` 忽略，对外分发 APK 请使用 GitHub Releases 或本地构建。

| 导航 | 内容 |
|---|---|
| [评审快速路径](#评审快速路径) | 3 步启动、质量门禁、演示路线与可复现验证命令 |
| [一分钟了解](#一分钟了解) | 能力总览表（真实盯票 / 公开情报 / 人机确认闭环 / AI 原生 / 跨端 / 审计 / 工程化 / Android） |
| [60 秒启动](#60-秒启动) | 服务器部署、本地演示与 Android APK 构建 |
| [验证过的使用流程](#验证过的使用流程) | 真实模式与 AI/跨端亮点操作步骤 |
| [架构总览](#架构总览) / [工程化与质量门禁](#工程化与质量门禁) | 架构图、测试基线、门禁与运维脚本 |
| [真实证据采集（不伪造数据）](#真实证据采集不伪造数据) | 真实指标、回测、AI 反馈导出与探活脚本 |
| [诚实边界（不夸大）](#诚实边界不夸大) | 能力边界与不宣称事项 |
| [`环境说明.txt`](环境说明.txt) | conda `dasai` 环境、依赖版本、常用命令、可选配置与 Android 打包 |

- **0022 迁移**：`0022_order_scheduler_states` 新增 `order_scheduler_states` 表，持久化真实盯票每单 `last_polled_at`，进程重启/多实例共享同一巡检节奏。
- **0023 迁移**：`0023_admin_sessions` 新增 `admin_sessions`（jti/actor/created_at/expires_at/revoked_at）与 `admin_totp_counters`（密钥指纹/已消费最大时间步）表，支持管理员会话立即吊销与 TOTP 防重放；过期会话与数据库限流事件纳入保留期清理。
- **0024 迁移**：`0024_ai_token_usage` 为 `ai_invocations` 增加 `prompt_tokens`/`completion_tokens`/`total_tokens`（旧行默认 0）；DeepSeek JSON 与 SSE 流式响应（`stream_options.include_usage`）及多模态响应回填真实 token 用量，AI 审计统计/运营面板展示 Token 用量与配置单价后的估算成本；`AI_DAILY_CLOUD_TOKEN_LIMIT` 与调用次数配额并行生效（超限 429）。
- **AI 成本可观测**：`AIAuditService.record(usage=...)` 记录云端模型返回的 token 用量（缺失按 0，不估算编造）；`GET /api/ai/ops` 返回 `audit.tokens`、`audit.cost.configured/estimated_usd` 与 `quota.daily_cloud_token_limit`；`AI_PRICE_PROMPT_PER_MTOK`/`AI_PRICE_COMPLETION_PER_MTOK` 留空时不估算金额；`AIQuotaGuard` 同时检查每日调用次数与每日 token 上限。
- **等待成绩单**：`app/services/wait_recap.py` + `GET /api/me/wait-recap`（用户仅本人；管理员需显式 `user_id`），按委托汇总守候时长（激活/创建至终态或当前）、巡检轮次、决策卡确认/拒绝/过期/待确认与确认率、实付金额，以及按“首次观察价 × 已付款张数 − 实付金额”估算的节省金额（无快照/未付款不计算，返回 null；负值计入多付）；用户端「我的数据」展示汇总与逐单明细。纯只读汇总、零云端调用、不新增数据库表。

