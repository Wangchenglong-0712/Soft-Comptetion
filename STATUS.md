# 望航 WingWatch — 当前状态与验收记录

> 最近更新：2026-12-28。`VERSION` 为单一版本来源（当前 `4.11.0`）。

## 0. v4.11 AI 主理值守：事件驱动值守回合 / 策略师 / 购买顾问 / 站会 / 周复盘 / 分级授权与可逆小代办（2026-12-28）

- **产品升级**：从「带 AI 功能的盯票工具」升级为「AI 主理的长期候补管家」——AI 负责目标理解、策略制定、事件判断、解释沟通、复盘学习；规则负责事实计算与安全边界；用户保留改单、确认决策卡与付款的最终确认。
- **迁移 `0025_ai_watch_director`**：新增 `ai_watch_logs`（值守回合日志）、`ai_strategy_proposals`（待确认/已采纳策略建议）、`ai_auto_actions`（可逆小代办）三表与 `delegation_orders.ai_autonomy`（默认 `advise`，可选 `assist`）；支持回滚；`audit_chain.export_user`/删除/批量清理覆盖新表；回执审计链新增 `AI_ACTION` / `AI_ACTION_UNDONE`。
- **1) 事件驱动 AI 值守回合**：`backend/app/services/ai_watch.py`；真实巡检完成后 `RealFlightPoller.set_poll_listener` 触发 `on_poll`，决策卡生成后 `MonitorEngine.add_card_listener` 触发 `on_card_hit`，Sweeper 每轮调用 `ai_watch.tick()`（按 `AI_WATCH_MIN_INTERVAL_MINUTES` 限频）。本地确定性判断 / 云端结构化 JSON（数字事实护栏 + 硬策略约束：云端不能把策略建议变成自动改单、pending card 必为 `card_advice`、仅价格下降时可 `notify`）/ 失败或仅本地 AI 自动回退；硬性命中仍由规则即时通知。每次回合写 `ai_watch_logs` 与 AI 审计 `watch_round`，通知冷却 `AI_WATCH_NOTIFY_COOLDOWN_MINUTES`，价格变化阈值 `AI_WATCH_PRICE_DROP_NOTIFY_PCT`。
- **2) AI 策略师**：`backend/app/services/watch_strategy.py`；`GET /api/orders/{id}/strategy-plan` 返回主策略/放宽阶梯/历史备选/待确认建议（复用 WaitInsight What-if、价格预测、Pareto 备选）；`POST /api/orders/{id}/strategy/proposals` 生成待确认调整建议（证据不足不生成）；`POST .../proposals/{pid}/accept|reject` 与 `POST .../strategy/plan/apply` 由用户确认后走 `OrderService.update_order` 改单并写 `UPDATED` 回执 + 审计 `adopted=True`；可选云端叙述（`strategy_plan`，数字护栏）。
- **3) AI 购买顾问**：`backend/app/services/purchase_advisor.py`；`GET /api/orders/{id}/purchase-advice`（`purchase_advice` 审计），复用决策解释 + 历史备选 + 卡片倒计时，输出推荐/依据/风险/备选对比；只读建议，不确认卡片/不付款；前端 `DecisionCardItem` 内嵌展示，Android `DecisionCardView` 内嵌 `PurchaseAdviceBlock`。
- **4) 每日 AI 值守站会 + 每周等待复盘 + 可见偏好学习**：`services/standup.py` + `/api/ai/standup`、`/api/ai/standup/reply`（稳定 `standup-<hash>` 会话、聚合简报/日志/待确认策略/偏好观察；回复走同一智能体与待确认方案，「把预算改成 900」只出待确认改单）；`wait_recap.build_weekly_review` + `GET /api/me/wait-recap/weekly`（近 7 天巡检/决策卡确认率/实付/未命中主因/AI 值守/策略/小代办统计，零云端）；`PreferenceMemoryService` 从明确改单回执提炼观察（`GET /api/me/preferences/observations` + `accept`/`dismiss`，不把拒绝决策卡当错误标签）。
- **5) 分级授权 + AI 可逆小代办**：`services/ai_auto_actions.py`，`PATCH /api/orders/{id}/autonomy`；仅在 `ai_autonomy=assist` 时自动整理备选摘要（命中）、写不自动发送的搭子消息草稿（有共享时）、付款确认后按天气事实补充出行清单项；每条写 `AI_ACTION` 回执与 `ai_auto_action` 审计，`GET /api/ai/actions` 列表 + `POST /api/ai/actions/{id}/undo` 一键撤销（`AI_ACTION_UNDONE`）；不自动改单/确认卡/发消息/付款。
- **6) AI 主入口 + 管理端 AI 值守室**：PWA `StandupPanel.vue` 替换首页简报并整合站会/日志/待确认方案/回复，`StrategySheet.vue`、`AIHubSheet.vue`、新建委托与委托卡片分级授权、管理端「AI 审计」新增 AI 值守室面板（`GET /api/ai/watch/room` 展示回合指标/日志/策略/小代办 + 推送实时更新）；Android 新增 `UiAiDirector.kt` 对应站会动态/回复、AI 策略师、购买顾问、AI 值守室、分级授权与动作撤销；版本升至 4.11.0（versionCode=5），PWA 缓存 `ww-shell-4.11`。
- **验证证据**：新增 `backend/tests/test_ai_watch_director.py`（8 项：策略计划/采纳拒绝/plan apply/云端护栏/购买顾问/值守策略/卡命中/云端值守回退/tick 限频）、`backend/tests/test_ai_director_flows.py`（6 项：分级授权+卡命中可逆动作+撤销/advise 不自动动作/付款清单补充+撤销/站会回复确认/周复盘统计/偏好观察采纳忽略）；前端 `components.test.mjs` 新增 4 项（StandupPanel/StrategySheet/AIHubSheet/购买顾问）；Android `LogicTest` 新增 1 项；后端 **684 passed / 88 个测试文件**，行覆盖率 88.2%（≥80% 门禁），前端 **54 passed** 且生产构建通过，Android JVM 单测 7 项通过、Release APK 构建签名校验通过，浏览器 E2E PASS。
- **诚实边界**：AI 值守回合不延迟/不漏报硬性命中；放宽/策略/周复盘是历史估算或本地汇总，不构成价格保证；`assist` 只做可逆非交易小事且可撤销；AI 仍不自动改单、不确认决策卡、不发送消息、不付款；未做真实用户规模验证与真实 2–3 周回测，相关证据模板仍见 `docs/evidence/README.md`。

## 0. v4.10 AI token 成本可观测 + 等待成绩单（2026-12-28）

- **Token 用量回填**：DeepSeek JSON 调用（`chat_json_with_usage`）、SSE 流式 function calling（请求带 `stream_options.include_usage`，解析末尾 usage 块）与视觉模型（`extract_json_with_usage`）返回的 usage 归一为 `prompt_tokens`/`completion_tokens`/`total_tokens`（缺失/非法按 0，不编造）；智能体多步工具循环累计到 `AgentRunState.usage` 并写入 `agent_run` 审计；AI 帮填、守候日报、决策解释、搭子协调、行程规划、付款截图核验、模拟下单核价等云端调用均透传 usage。
- **迁移 `0024_ai_token_usage`**：`ai_invocations` 增加 `prompt_tokens`/`completion_tokens`/`total_tokens`（旧行默认 0），支持回滚（回滚删列）。
- **成本与配额**：`AIAuditService.stats()` 新增 `tokens`、`cost`（按 `AI_PRICE_PROMPT_PER_MTOK` / `AI_PRICE_COMPLETION_PER_MTOK` 估算，未配置单价时 `configured=false` 且不估算金额）及按用途/按日 token 聚合；`AIQuotaGuard` 支持 `AI_DAILY_CLOUD_TOKEN_LIMIT` 每日 token 上限（与调用次数并行，超限 429 并提示「仅本地 AI」），`GET /api/ai/ops` 返回 token 配额与单价；管理端 AI 审计面板展示总 Token、估算成本、每日 Token 上限与逐条 token（入/出）明细。
- **等待成绩单**：新增只读服务 `backend/app/services/wait_recap.py` 与 `GET /api/me/wait-recap`（用户仅本人；管理员需显式 `user_id`），汇总守候时长、巡检轮次、决策卡确认/拒绝/过期/待确认与确认率、实付金额（未回填实付按锁价），对机票委托按“激活后同航线同日期最早真实快照 × 已付款张数 − 实付金额”估算节省金额（无快照/未付款/非机票返回 `null`，不编造；负值计入多付）；不写库、零云端调用、不新增表。用户端「我的数据」新增「等待成绩单」区块（`frontend/src/utils/waitRecap.js` 纯函数 + `UserDataSheet` 展示 + `useDataCenter.loadWaitRecap` 接入打开/刷新）。
- **Android 后台触达与通知快捷操作（零新增依赖）**：新增 `BackgroundSync.kt`（`BackgroundSyncLogic.plan` 纯逻辑 + `LocalNotifier` 统一通知/深链/操作按钮 + `BackgroundSync` AlarmManager 非精确重复约 15 分钟一次 + `SyncReceiver`/`BootReceiver`/`NotificationActionReceiver`）；前台与后台共用按用户隔离的本机已见集合（首次基线不补发旧通知）避免重复提醒；决策卡通知添加「同意购买 / 暂不」按钮，后台线程调用既有确认/拒绝接口且显式禁止 401 自动重新注册身份；开机/应用更新后恢复定时；受系统 Doze 影响可能延后、App 被强制停止后需重新打开（无 FCM 凭据，未接入 FCM）；已重新构建签名 APK（`dist\wingwatch-v4.11.0.apk`，7.62 MB）并校验权限/包信息。
- **真实试点准备**：`scripts/pilot_metrics.py` 新增 AI token 汇总与可选单价估算成本（`ai.tokens` / `ai.estimated_cost_usd`）、实付总额与张数（`real_price_history.paid_total/paid_quantity`），仍只读 SQLite、无数据如实返回 0/null；新增证据目录 `docs/evidence/README.md` 与 `pilot_sessions_template.csv`（仅模板/说明，不含伪造真实数据）及评审一页入口 `docs/评审速览.md`。
- **验证证据**：新增 `backend/tests/test_ai_token_usage.py`（7 项，含 pilot_metrics token/实付汇总）、`backend/tests/test_wait_recap.py`（2 项：汇总口径/权限隔离）、`frontend/tests/wait-recap.test.mjs`（4 项）与 `components.test.mjs` 等待成绩单 SSR 用例（1 项）；`test_llm_client.py` 新增 4 项；Android `LogicTest.kt` 新增 2 项后台同步基线/去重逻辑单测（共 6 项，离线 `testDebugUnitTest` 通过）；迁移回滚用例覆盖 0024。后端 **684 passed / 88 测试文件**，前端 **54 passed**。

## 0. v4.9 最终加固（2026-12-28）

- **可吊销管理员会话（迁移 `0023_admin_sessions`）**：`admin_sessions` 表持久化会话 jti/actor/过期/吊销时间；`POST /api/admin/session` 登录落库，`POST /api/admin/logout` 立即吊销（旧令牌访问 HTTP/WS 均 401）；合法 HMAC 签名但未落库/已吊销的令牌不可用；管理端退出调用 `adminLogout()`；`token_is_admin`/`require_admin`/`get_auth` 统一走 `resolve_admin_actor`。
- **TOTP 防重放**：`admin_totp_counters` 记录每密钥指纹已消费最大时间步；新增 `match_totp_counter`/`totp_secret_fingerprint`/`AdminSessionService.consume_totp`；登录与 `X-Admin-Token`+`X-Admin-TOTP` 直连均拒绝重放/旧时间步，错误口令不消费动态码。
- **PWA 离线应用壳 + 离线只读快照**：`frontend/public/sw.js` 使用版本化缓存 `ww-shell-4.11`（导航网络优先回退缓存、`/assets/*` 缓存优先、`/api`/`/ws`/`/metrics`/`sw.js` 永不缓存；保留分享目标与 Web Push）；新增 `frontend/src/utils/offlineSnapshot.js`（按身份绑定、14 天过期、80 条/350KB 上限、损坏/异常降级）并在 `UserView` 接入断网离线条与恢复网络自动刷新；切换身份/删除时清除旧快照；E2E 覆盖断网重载与在线恢复。
- **保留期补齐**：`prune_old_data` 新增清理 `rate_limit_events`（数据库限流旧桶）与过期 `admin_sessions`，更新保留期断言与结果计数。
- **文档/版本统一**：`VERSION`/Android/包版本升级至 `4.9.0`（Android `versionCode=3`）；清理 README/环境说明/计划书/一页纸/工程化说明中的旧测试计数与“当前最新 0021”陈旧表述，`check_docs.py` 增加 `0023` 与新能力词校验并拒绝陈旧迁移最新表述。
- **验证证据**：新增 `backend/tests/test_admin_sessions.py`（5 项）、`frontend/tests/offline-snapshot.test.mjs`（3 项）；后端 **684 passed / 88 测试文件**，前端 **54 passed**，覆盖率门禁 ≥80%，浏览器 E2E 覆盖管理端退出吊销与 PWA 离线/在线恢复（详见下方验证记录）。

## 1. 本轮已落实的审阅改进（v4.8 及之前）

- **质量门禁可重复通过**：演示/测试日期不再硬编码 `2026-12-26` / `2027-02-14`，改为按当前上海日期派生；WebSocket 测试接收加 5s 超时，避免回归时阻塞整个测试进程。
- **PWA 静态资源**：单端口模式挂载 `dist` 根目录全部静态文件（含 PNG 图标 / Apple touch icon / Service Worker），缺失静态资源返回 404 而不是 `index.html`。
- **首次查价**：用户端/飞书确认激活机票委托后立即后台触发一次定向查价（结果经 WS `refresh_result` 推送）。
- **改价回填**：待付款期间官方调价后允许按实际支付金额回填，回执记录 `price_changed` / `variance` / `amount_matches`，不再 409 拒绝；Web/Android 同步。
- **AI 配额与仅本地 AI 全链路**：`/api/orders/parse`、文本改单、`/api/ai/draft`、飞书机器人、巡检自动 fare-probe 均纳入每日云端配额/用户 AI 策略；策略读取失败改为 fail-closed；匿名解析/草稿被拒绝。新增 `AIQuotaGuard` 原子预留（并发请求也计入上限，响应中间件统一释放），飞书/巡检自动核价复用同一容量判断。
- **真正 token 级流式**：DeepSeek 客户端支持 `stream=True` SSE 解析并逐 token 回调；AgentEngine/AgentService 透传增量，`/api/agent/run/stream` 在工具/生成期间实时推送 `delta`（工具中间文本用 `delta_reset` 清理）；本地规划器仍保持渐进分段展示。
- **持久化调度**：新增 `order_scheduler_states`（迁移 `0022_order_scheduler_states`）持久化每单 `last_polled_at`，进程重启/多实例共享巡检节奏，取消/过期单自动清理。
- **真实源就绪状态**：`/api/status` 新增 `real_flight_source_ready` / `real_flight_source_reason` / `real_flight_source_detail` / `real_flight_ready`；容器生产模板默认关闭真实源。
- **付款截图核验语义**：仅“单号有效 + 金额一致 + 明确已支付 + 平台可识别”才 `verified=true`；否则为“字段一致，待人工确认”。
- **预测口径**：样本充分性改为至少 3 个自然日；校准方法改名为 `score_sigmoid_backtest_shrink` 并注明非标准 Platt；回测增加 naive persistence 基线（`naive_mae` 等）；预测弹层显示冷启动积累进度。
- **可信边界**：SSRF 防护（FareProbe 仅允许官方域名、逐跳校验重定向、拒绝内网/带凭据 URL）；支付回执允许记录差额；审计锚点支持合法追加/前缀校验，仅回滚或前缀不一致才判定失败。
- **通知深链**：Web 用户端消费 `?order=&card=` 定位/展开目标；Android 通知携带订单/卡片 extras，打开 App 后展开对应记录。
- **Web 身份同步**：401 自动重注册、恢复码/迁移码、删除重建后统一身份事件同步 `userId`、WS 与页面数据；避免旧 `user_id` query 与 headers 不一致。
- **AI 透明账本**：用户端「我的数据」新增 AI 行为账本（用途/模式/时间/摘要/统计）并可手动刷新。
- **移动端减负**：顶部入口收拢为“AI 助手 / 我的 / 更多”；新建委托高级偏好/有效期/通知折叠；订单卡片主操作仅保留查看/改单/取消（其余收进“更多工具”）；关键按钮触控热区增大。
- **Android 工程化**：新增 JVM 单元测试（支付金额校验 + URL/HTTPS 策略）、CI Android Job；发布包默认禁止明文流量（仅 localhost/模拟器回环允许 HTTP），公网 HTTP 在地址解析与网络层均被拒绝；通知点击深链。
- **版本/配置口径**：`VERSION` 单一来源并在文档门禁校验；`pyproject.toml` 补 `cryptography` 与测试可选依赖；`.env.example` 补 `DATABASE_URL` / DeepSeek / 限流字段；Android 默认 `4.9.0` / `versionCode=3`。
- **AI 审计统计缓存**：`AIAuditService.stats()` 增加短 TTL 缓存并在写入/采纳/删除时失效，降低 `/metrics` 重复抓取开销。
- **LLM 客户端退避重试**：DeepSeek/Vision 客户端对网络抖动与 408/429/5xx 做有限次 jitter 退避重试（`DEEPSEEK_MAX_RETRIES` / `DEEPSEEK_BACKOFF_SECONDS`），4xx 鉴权/参数错误立即失败。
- **SQLite 外键**：连接初始化启用 `PRAGMA foreign_keys=ON`。
- **SSE 表述诚实化**：云端 LLM 为真正 token 级流式；本地规划器/降级回复为“执行进度推送 + 完成后分段展示”，文档已区分。
- **大文件拆分（两阶段）**：
  - `real_flight.py` 拆出 `flight_sources.py`（数据源适配/解析/故障切换）与 `flight_payment_monitor.py`（待付款行情/链接变化监测），行数降至约 1476；
  - `audit_chain.py` 拆出 `audit_chain_core.py`（哈希/HMAC/追加/校验原语）；
  - `UserView.vue` 样式外置 `user-view.css`，付款闭环/查价逻辑拆到 `composables/useUserOrderActions.js`（截图核验、改价差异回填、付款确认/放弃、定向查价），行数降至约 3204；旧导入/行为保持兼容。
- **Runtime 分组重构**：`Runtime` 不再平铺 58 个字段，拆为 `RuntimeCore / RuntimeMessaging / RuntimeOrders / RuntimeAI / RuntimePlatform`（`runtime_groups.py`），保留 `rt.xxx` 兼容访问与 `group_of()` 查询；服务装配整体移到 `runtime_factory.py`，`runtime.py` 仅保留 5 组容器与兼容入口（139 行）。
- **端侧离线草稿**：新增 `frontend/src/utils/offlineDraft.js`，服务端/网络不可用时浏览器本地规则 + 端侧意图模型抽取航线/日期/预算/张数/偏好并回填表单（不自动提交），使 PWA 离线也能完成建单草稿。
- **真实试点指标脚本**：新增只读 `backend/scripts/pilot_metrics.py`（用户数/委托/确认率/通知成功率/AI 模式/真实快照天数），带 `--min-users` 与确认率门禁，无真实数据时如实返回 0/null。

## 2. 验证方式与证据

在仓库根目录（PowerShell，全部使用 conda `dasai` 环境）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\quality.ps1
```

- 后端：`pytest` 全量（当前 684 项 / 88 个测试文件，含新增 `test_admin_sessions.py`）+ 覆盖率门禁（≥80%）；文档一致性、密钥扫描、备份恢复演练、离线 AI 评测 61/61。
- 前端：lint（含 `public/sw.js` 语法检查）、54 项 Node 单测（含 `offline-snapshot.test.mjs`）、构建、E2E（新增管理端退出后旧会话令牌 401、PWA 断网重载离线壳/快照、恢复网络自动刷新）。
- Android：在 ASCII 临时目录执行 Gradle `testDebugUnitTest`（6 项逻辑单测，含后台同步基线与去重），CI 已加入对应 Job；`构建APK.ps1` 完整构建与签名校验通过。
- 安全/配置：密钥扫描、文档一致性（含版本一致性）、备份恢复演练、离线 AI 评测 61/61。
- 回测脚本：`python -X utf8 scripts/forecast_backtest_report.py --history-days 30`；仓库自带演示库无真实用户历史样本时返回 0 条，不应据此宣称预测准确率。

## 3. 仍需真实环境验证的边界（不冒充已完成）

- 真实用户规模测试（首次建单耗时、通知触达/误报率、确认率/节省金额）尚未开展，需要真实用户参与；当前本机库 `pilot_metrics.py` 实测 `users_with_orders=0`（脚本以 `--min-users 1` 返回非零），不能宣称已有真实用户效果。
- 真实价格预测效果需要 2–3 周真实快照积累；当前仓库库内没有足够样本。
- FlyAI / 第二真实源与容器生产环境真实票源连通性需要部署环境提供凭据/CLI；本仓库默认容器模板不包含 FlyAI CLI。
- Android 真机完整点击回归与 FCM 后台推送需要真机/推送密钥；当前环境 `adb devices` 无设备、无 AVD，仓库也无 `google-services.json`/Firebase 凭据，属于外部阻塞项；已补 JVM 单测（含后台同步逻辑）、CI 构建测试、通知深链与通知操作按钮代码，并已用 `AlarmManager` 非精确周期同步（约 15 分钟一次，受 Doze 影响可能延后）实现无 FCM 的后台触达兜底，但未声称完成真机全流程回归。
- 第二真实等待品类需要可稳定访问且合规的真实数据源/API 凭据（如演出/餐厅/酒店开放接口），当前仓库未提供此类凭据；为避免伪造“真实品类”，未用 Mock 冒充。真正端侧大模型（非现有轻量逻辑回归意图模型）需额外模型权重/运行时依赖，需先确认引入方式。
- 多进程/多实例调度：已完成持久化每单调度状态 + 既有数据库租约锁；真正多 worker 实时 WS/事件总线仍需 PostgreSQL LISTEN/NOTIFY 或 Redis 等外部依赖（需用户确认引入），完整方案对比见 `docs/多实例与事件总线评估.md`。第二真实等待品类仍是需真实数据源凭据的后续项。
