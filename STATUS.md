# 望航 WingWatch — 当前状态与验收记录

> 最近更新：2026-12-28。`VERSION` 为单一版本来源（当前 `4.8.0`）。

## 1. 本轮已落实的审阅改进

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
- **版本/配置口径**：`VERSION` 单一来源并在文档门禁校验；`pyproject.toml` 补 `cryptography` 与测试可选依赖；`.env.example` 补 `DATABASE_URL` / DeepSeek / 限流字段；Android 默认 `4.8.0` / `versionCode=2`。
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

- 后端：`pytest` 全量（当前 652 项）+ 覆盖率门禁（≥80%）。
- 前端：lint、42 项 Node 单测、构建、E2E。
- Android：在 ASCII 临时目录执行 Gradle `testDebugUnitTest`（4 项逻辑单测），CI 已加入对应 Job。
- 安全/配置：密钥扫描、文档一致性（含版本一致性）、备份恢复演练、离线 AI 评测 61/61。
- 回测脚本：`python -X utf8 scripts/forecast_backtest_report.py --history-days 30`；仓库自带演示库无真实用户历史样本时返回 0 条，不应据此宣称预测准确率。

## 3. 仍需真实环境验证的边界（不冒充已完成）

- 真实用户规模测试（首次建单耗时、通知触达/误报率、确认率/节省金额）尚未开展，需要真实用户参与；当前本机库 `pilot_metrics.py` 实测 `users_with_orders=0`（脚本以 `--min-users 1` 返回非零），不能宣称已有真实用户效果。
- 真实价格预测效果需要 2–3 周真实快照积累；当前仓库库内没有足够样本。
- FlyAI / 第二真实源与容器生产环境真实票源连通性需要部署环境提供凭据/CLI；本仓库默认容器模板不包含 FlyAI CLI。
- Android 真机完整点击回归与 FCM 后台推送需要真机/推送密钥；当前环境 `adb devices` 无设备、无 AVD，仓库也无 `google-services.json`/Firebase 凭据，属于外部阻塞项；已补 JVM 单测、CI 构建测试与通知深链代码，但未声称完成真机全流程回归。
- 第二真实等待品类需要可稳定访问且合规的真实数据源/API 凭据（如演出/餐厅/酒店开放接口），当前仓库未提供此类凭据；为避免伪造“真实品类”，未用 Mock 冒充。真正端侧大模型（非现有轻量逻辑回归意图模型）需额外模型权重/运行时依赖，需先确认引入方式。
- 多进程/多实例调度：已完成持久化每单调度状态 + 既有数据库租约锁；真正多 worker 实时 WS/事件总线仍需 PostgreSQL LISTEN/NOTIFY 或 Redis 等外部依赖（需用户确认引入），完整方案对比见 `docs/多实例与事件总线评估.md`。第二真实等待品类仍是需真实数据源凭据的后续项。
