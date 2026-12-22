# 「望航」WingWatch —— 把无聊的守候外包出去

> 赛题：**AI 融入日常——面向移动终端的系统级智能体验创新**
> 定位：**等待即服务** 的长事务托管——你只说一次“帮我蹲 X，预算 N，出现先问我”，系统持续监视真实机票价格；条件满足时生成**可执行决策卡**推送到手机，你一键确认后跳转官方渠道自助付款；条件变化自动更新或放弃，所有动作都有可验证回执与审计链。

[![CI](https://github.com/Wangchenglong-0712/Soft-Comptetion/actions/workflows/ci.yml/badge.svg)](https://github.com/Wangchenglong-0712/Soft-Comptetion/actions/workflows/ci.yml)

| 管理员看板（PC） | 手机决策卡（`/demo` 演示沙箱） |
|---|---|
| ![管理员看板](docs/images/admin-dashboard.png) | ![手机决策卡](docs/images/mobile-demo-card.png) |

## 一分钟了解

| 维度 | 已实现能力 |
|---|---|
| **真实盯票** | 飞猪 FlyAI 真实票价（主源）+ 可选 HTTP 第二真实源故障切换；按航线/日期/灵活窗口/往返/多程、乘客构成、国际/港澳台税费、行李额/退改签/票价档位过滤；**含税估算价**统一口径；价格走势 / AI 时机预测 / 等待体检 What-if / Pareto 组合备选 |
| **人机确认闭环** | 决策卡倒计时 → 手机一键确认/拒绝 → 官方飞猪链接待付款 → 「我已付款/没付继续盯」；付款回填飞猪订单号与实付金额，生成含格式/金额一致性校验的**可核验支付回执**（写入审计链）；支持往返/多程分程付款进度；**AI 绝不代付、不自动下单、不碰验证码** |
| **隔离的真实模式 vs 演示沙箱** | 用户端 `/u` 只创建 `live_only` 真实委托（服务端强制），忽略任何 Mock 注入；独立 `/demo` 手机演示沙箱使用 `demo_*` 身份 + Mock 事件，与真实数据完全隔离；`/api/demo/reset|seed` 只清理演示身份；新增**多品类 Mock 演示**（机票 3 条 + 展览退票/餐厅空位各 1 条，复用统一委托/规则/执行引擎） |
| **AI 原生的可信协同** | AI 帮填（文本/截图/系统分享/语音转文字）、多模态行程规划、长期偏好记忆、AI 智能体（18+ 工具、云端 function calling + 本地规划器降级、待确认方案）、AI 模拟下单核价（只读打开官方下单页观察费用，证据/上下界护栏，来源可解释）；**每用户「仅本地 AI」开关** + **每日云端调用配额**（`AI_DAILY_CLOUD_CALL_LIMIT`，成本护栏）；固定脱敏离线 AI 评测集（意图/解析/护栏/本地智能体）纳入质量门禁 |
| **跨应用/跨设备** | 飞书应用机器人（绑定码、对话建单、**交互卡片按钮**确认/不要了/已付款）、Webhook/飞书群机器人、**Web Push（VAPID）系统通知**（HTTPS 下手机页面关闭也能收决策卡/提醒，不依赖飞书）、PWA 分享目标 + PNG 图标/快捷入口、多设备迁移码、匿名身份恢复码（可重新生成，旧码/已迁移设备立即失效）；统一 `InteractionAdapter` 契约 + 通用 HMAC 签名入站参考适配器 |
| **可审计与数据主权** | 回执 SHA-256 审计链（可选 HMAC 签名、篡改定位、**HMAC 密钥轮换过渡**）、**离线链头锚点导出/比对**（`scripts/anchor_audit_chain.py`，可发现整库回滚）、JSON 审计包导出（含 sha256）、二次确认彻底删除（含设备令牌/迁移码/outbox/Web Push 订阅/AI 策略/延迟事件）、演示重置前自动备份、自动保留期清理与数据库容量指标 |
| **可靠性/工程化** | 数据源健康度/熔断/按航线隔离、FlyAI 容错解析（容忍日志前缀）/可配置超时重试/连续解析失败告警、通知 outbox 指数退避、跨进程租约锁、单 worker 启动校验、SQLite WAL、请求 ID/错误信封/结构化日志、`/health`/`/ready`/`/metrics`（需管理员口令，含 AI/Web Push/数据源指标）、安全响应头、按 IP + 管理员全局失败限流、可选管理员 TOTP 动态口令与 12 小时会话令牌、强制 HTTPS 选项、可信代理客户端 IP、SQLite 在线备份/恢复与**备份恢复演练脚本**、数据库迁移支持回滚 |
| **设备端/安全上下文** | 本地 HTTPS 一键启动（`.\启动演示.ps1 -Https`，自签名证书含 localhost/LAN SAN）；HTTPS 下手机可启用 Service Worker、Web Push 系统通知、PWA 分享目标 |

## 60 秒启动（Windows / PowerShell）

```powershell
# 1) 配置（可选）：复制 backend\.env.example 为 backend\.env，填写 DEEPSEEK_API_KEY / GAODE_API_KEY 等
Copy-Item backend\.env.example backend\.env

# 2) 一键启动（自动按需构建前端；默认 HTTP 局域网访问）
.\启动演示.ps1

# 手机需要 PWA 分享/系统通知（Service Worker 需安全上下文）时：
.\启动演示.ps1 -Https
# 首次访问手机需信任 backend\data\certs\dev.crt（自签名开发证书，仅限局域网演示）
```

- 用户端（真实模式，手机）：`http://<本机IP>:8000/u`（HTTPS 时为 `https://`）
- 手机演示沙箱（Mock 数据隔离）：`http://<本机IP>:8000/demo`（`POST /api/sandbox/session?mock_categories=true` 可额外预置展览/餐厅 Mock 委托）
- 管理员端（PC）：`http://<本机IP>:8000/admin`（口令见 `backend/.env` 的 `ADMIN_TOKEN`，默认 `wingwatch-admin`，部署前务必修改；可选用 `ADMIN_TOTP_SECRET` 启用 6 位动态口令，登录后颁发 12 小时会话令牌）
- 可选安全项：`REQUIRE_HTTPS=true` 强制 HTTPS；`ALLOW_MULTI_WORKER=true` 才允许 `--workers > 1`（默认启动校验拒绝多 worker）
- Python / npm 路径优先按 `CONDA_PREFIX`/PATH 解析，也可用环境变量 `WINGWATCH_PYTHON` / `WINGWATCH_NPM` 覆盖；旧 `/m`、`/board` 自动跳转新入口
- 无任何 Key 也能跑：AI 帮填 / 智能体 / 行程规划自动降级到本地端侧模型/规划器/规则；真实票价需要 `REAL_FLIGHT_ENABLED=true` 与本机 FlyAI CLI（见 `环境说明.txt`）

## 验证过的演示剧本

> 完整脚本与验收清单见 [`docs/演示与验收.md`](docs/演示与验收.md)；该剧本已被浏览器 E2E（桌面 + 手机视口）自动验证。

**A. 真实模式（`/u`，日常使用）**
1. 手机打开 `/u`，点「＋ 选条件，盯真实机票」（或 AI 帮填/语音输入/截图），确认后开始盯守；委托条件自动带 `live_only=true`。
2. 后台认证每 30 分钟自动巡检，也可点委托下方「立即查真实价」：**只查本单航线/日期**，去抖合并，超过等待上限返回 `202 pending` 后在后台继续并把结果通过 WS `refresh_result` 推送。
3. 命中预算内价格 → 手机决策卡（含含税明细、同航线比价、天气、来源健康度）；点「同意购买」跳转飞猪官方页面自助付款 → 回填订单号/实付金额确认付款或继续蹲守；返回可核验支付回执（格式/金额一致性 + 链哈希）；回执时间线可核验审计链。

**B. 演示沙箱（`/demo`，Mock 现场演示）**
1. 手机打开 `/demo`：自动创建 `demo_*` 身份并预置 3 条演示委托（不写入真实数据，不覆盖 `/u` 身份）。
2. 管理员端点「注入主航班降价」→ 手机秒级出现决策卡（带同航线比价）；点「同意购买」→ 模拟成交；不会有真实支付。
3. 点「重置演示数据」→ 仅重建当前演示身份的数据；真实用户数据保持不变。
4. 管理员端可看板注入涨价/时段不符/黄牛拦截/只剩一张/短窗超时释放；点「预置多品类 Mock」或 `POST /api/demo/seed-multicategory` 可预置 5 条委托（机票 3 + 展览退票/餐厅空位各 1）并注入跨品类事件；`/api/demo/reset|seed|seed-multicategory` 只作用于演示身份。

**C. AI 与跨端亮点**
- AI 智能体：`我的委托` / `帮我蹲 明天福州飞成都 预算800 两张` → 待确认方案 → 点确认才落库盯守；回复护栏拦截“已帮你下单”类越权承诺。
- AI 模拟下单核价：只读打开官方下单页，读不到合计时由 AI 结合页面证据与公开规则估算并标注 `official_page / provider_final / ai_estimate / local_rule`；页面提示注入文本会被拒绝回退本地规则。
- 飞书交互卡片：配置 `NOTIFY_WEBHOOK_URL`/飞书应用凭证后，决策卡与待付款提醒以交互卡片推送，可直接在飞书点「同意购买/不要了/我已经付好了/没付继续盯」。
- 我的数据：导出 JSON 审计包、复制/重新生成身份恢复码（旧码与已迁移设备立即失效）、生成 6 位一次性迁移码、**仅本地 AI 开关**、**Web Push 系统通知订阅**（HTTPS 下）、删除全部数据。

## 架构总览

```mermaid
flowchart LR
  subgraph Clients[交互适配器层]
    U[手机 /u 真实模式]
    D[手机 /demo 演示沙箱]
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
    DATA[(SQLite WAL<br/>迁移 0016)]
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
# 完整质量门禁（编译 + 迁移 + 后端 lint + pytest/行覆盖率>=80% + 前端 lint/单测覆盖率>=80% + 构建 + 浏览器 E2E）
powershell -ExecutionPolicy Bypass -File scripts\quality.ps1

# 单独运行（backend/ 目录）
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\coverage_check.py --min 80 --show 10 -q -p no:cacheprovider
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\lint.py
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\smoke_demo.py          # 需服务已启动

# 运维/数据脚本（backend/ 目录）
C:\miniconda3\envs\dasai\python.exe -X utf8 -m app.migrate status|upgrade|check
C:\miniconda3\envs\dasai\python.exe -X utf8 -m app.migrate rollback --to 0015_offer_duration_columns --yes
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\backup_db.py backup --output data\backups\manual.db
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\backup_db.py restore --input data\backups\manual.db --yes
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\backup_drill.py
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\anchor_audit_chain.py export --output data\anchors\anchor.json
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\anchor_audit_chain.py verify --input data\anchors\anchor.json
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\eval_ai.py --min-accuracy 0.9
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\admin_totp.py generate
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\gen_vapid_keys.py
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\prune_data.py --days 90 --dry-run
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\live_probe.py --origin 福州 --destination 成都 --date 2027-02-14
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\load_probe.py --base-url http://127.0.0.1:8000 --requests 200 --concurrency 10
C:\miniconda3\envs\dasai\python.exe -X utf8 scripts\load_probe.py --base-url http://127.0.0.1:8000 --duration-seconds 259200 --concurrency 10 --output data\soak_72h.json
```

- **测试基线**：后端 **553 项**零网络 pytest（64 个测试文件；LLM/天气/Webhook 全 MockTransport，业务库全内存 SQLite）+ 前端 **17 项** Node 单元测试（含核心组件 SSR 渲染测试） + 浏览器 E2E（管理员登录/多品类预置/详情/搜索/通知队列、用户迁移/恢复码轮换/智能体/**手机视口 `/demo` 决策卡确认/演示重置/Pareto 备选/仅本地 AI 开关/Web Push 入口**）。行覆盖率门禁：后端 app ≥ 80%，前端 utils ≥ 80%。
- **离线 AI 评测与文档一致性**：`scripts/eval_ai.py` 固定脱敏用例集（意图/规则解析/回复护栏/本地智能体）默认准确率 100%；`scripts/check_docs.py` 校验文档中的迁移版本/测试基线与关键能力口径一致。
- **依赖锁定**：`backend/requirements.lock`（与 conda `dasai` 环境一致的精确版本）与 `frontend/package-lock.json`；CI 与本地均零新增工具依赖（覆盖率使用 Python 3.12 `sys.monitoring` 与 Node 内置 test coverage）。
- **版本化迁移**：当前最新 `0016_web_push_subscriptions`（含 0013 outbox owner、0014 用户级 AI 策略、0015 报价时长、0016 Web Push 订阅/VAPID 密钥表），支持 `app.migrate rollback`。
- **安全**：生产禁用默认管理员口令；CSP 等安全响应头；`/metrics` 需 `X-Admin-Token`；认证失败按 IP 限流（HTTP/WS）+ 管理员全局失败限流；可选管理员 TOTP 动态口令与 12 小时会话令牌；恢复码可重新生成并吊销已迁移设备令牌；`REQUIRE_HTTPS` 强制 HTTPS；仅 `TRUSTED_PROXIES` 内代理的 `X-Forwarded-For`/`X-Forwarded-Proto` 被采信；飞书回调生产环境 fail-closed；页面提示注入防护与回归测试。
- **隐私/数据生命周期**：每个用户可切换「仅本地 AI」；删除用户覆盖设备令牌/迁移码/outbox/AI 策略/Web Push 订阅/延迟事件；演示重置前自动备份；自动保留期清理（含未被引用的过期事件）；数据库容量指标 `wingwatch_db_size_bytes`；备份恢复演练脚本 `scripts/backup_drill.py`。
- **真实源回归**：`backend/tests/fixtures/` 脱敏 FlyAI/官方下单页固定样例；FlyAI 容错解析（日志前缀/BOM/结构异常分类计数）、连续解析失败阈值告警；`scripts/live_probe.py`（支持 `--min-flights`/`--output`）与手动工作流 `.github/workflows/live-probe.yml`（默认定时关闭）；`/metrics` 暴露 `wingwatch_source_parse_failures_total`（聚合主源与 failover 子源）。
- **性能**：定向单订单刷新 + 去抖合并 + 等待上限；本地轻量压测记录见 [`docs/工程化说明.md`](docs/工程化说明.md)（200 请求/并发 10：0 错误，p50 ≈ 139ms，p95 ≈ 351ms，吞吐 ≈ 53 rps；20s 持续压测 1385 请求 0 错误，p50 ≈ 83ms，p95 ≈ 481ms，吞吐 ≈ 68 rps；单机 SQLite 演示规模；72 小时长稳使用 `load_probe.py --duration-seconds 259200 --output ...` 按需执行）。

## 诚实边界（不夸大）

- “买票”是**真实比价盯守 + 官方链接直达 + 用户自行官方付款**，不是自动代付/出票（合规红线：先问后买、不代付、不绕过登录/验证码、只走官方渠道）。
- 真实票价依赖第三方 FlyAI CLI 与外部网络（可能改版/限流）；已用健康度熔断、第二源 failover、脱敏 fixtures 与探活脚本降低风险，但无 SLA。
- 含税估算、退改签、等待洞察、价格预测、Pareto 备选均为本地/历史估算，**以飞猪官方页面/航司规则为准**；字段缺失时不编造。
- 默认 SQLite 单进程部署（WAL + 跨进程租约锁可有限多进程）；**默认拒绝多 worker 启动**（`ALLOW_MULTI_WORKER=true` 才放行，但 WS/事件总线仍进程内）；高并发多实例仍建议 PostgreSQL/Redis/消息队列。
- 手机通过局域网 HTTP 访问时不是安全上下文：Service Worker/PWA 分享目标/Web Push 系统通知需使用 `-Https` 并信任自签名证书（或受信任的反向代理证书）；未启用 HTTPS 时仅普通页面浏览与 WS/轮询提醒；`REQUIRE_HTTPS=true` 可强制拒绝明文请求（可信代理 `X-Forwarded-Proto=https` 放行）。
- Web Push 依赖浏览器推送服务（FCM/APNs/Mozilla 等）与 HTTPS 安全上下文；自托管演示默认自动生成并持久化 VAPID 密钥到 `web_push_keys`，生产建议改用环境变量并妥善保管；通知仍以官方页面/飞书卡片/站内为最终依据。
- 语音输入依赖浏览器 Web Speech API（兼容性因浏览器而异，不支持时自动提示改用文字/截图）；识别结果只回填草稿不自动提交。
- 原生 Android/TWA 壳与系统级快捷通知**经过评估暂未引入**（避免新增构建工具链/签名与商店依赖）；当前以 PWA + Web Push + 飞书交互卡片 + Webhook/系统通知覆盖移动端触达。
- 真实品类仍只有机票（展览退票/餐厅空位为 Mock 统一引擎演示，不接真实第三方票务/餐厅接口）；72 小时长稳与多实例压测未在仓库内固化结果，需要按文档命令在目标环境执行。

## 目录与文档

```
backend/     FastAPI 后端：engines / api / services / models / tests（553 项）/ scripts（迁移、冒烟、备份、备份演练、审计锚点、AI 评测、TOTP/VAPID 工具、训练、探活、压测、lint、覆盖率）/ requirements.lock
frontend/    Vue3 + Vite 双端：views（UserView/AdminView）、components（NewOrderSheet/ShareSheet/InsightSheet/TripPlanSheet/ForecastSheet/FareProbeSheet/AlternativesSheet/AgentChatSheet/UserDataSheet/UserOrderCard 等）、utils（order/options/voice/push）、tests、scripts（e2e/lint）
docs/        项目计划书 / 设计方案（历史稿）/ 智能体架构 / 工程化说明 / 演示与验收 / 隐私说明 / 一页纸介绍
scripts/     quality.ps1 本地一键门禁
启动演示.ps1 一键启动（支持 -Https，可参数化 Python/npm 路径）
环境说明.txt conda dasai 环境与依赖说明
```

| 文档 | 内容 |
|---|---|
| [`docs/项目计划书.md`](docs/项目计划书.md) | 需求/架构/数据模型/接口/算法/安全/工程/测试/部署/风险/迭代/已知限制（v4.0 基线 + v4.1 增补） |
| [`docs/智能体架构.md`](docs/智能体架构.md) | 声明式工作流、工具白名单、云端工具调用/本地规划器、护栏、待确认方案与扩展指南 |
| [`docs/工程化说明.md`](docs/工程化说明.md) | 质量门禁/覆盖率/迁移（含回滚）/可观测/AI 评测与配额/Web Push/审计锚点/outbox/备份恢复演练/自动保留/可信代理/HTTPS/压测记录 |
| [`docs/演示与验收.md`](docs/演示与验收.md) | 真实模式 + 演示沙箱 + 飞书/智能体/AI 开关的已验证演示脚本与验收命令 |
| [`docs/隐私说明.md`](docs/隐私说明.md) | 保存的数据、外部服务边界、仅本地 AI 开关、导出/删除/保留期权利 |
| [`docs/一页纸介绍.md`](docs/一页纸介绍.md) | 面向评委的一页纸概览 |
| [`docs/设计方案.md`](docs/设计方案.md) | v0.3 历史设计稿（已由项目计划书取代，仅保留早期思路） |
| [`环境说明.txt`](环境说明.txt) | conda `dasai` 环境、依赖版本、常用命令与可选配置 |
