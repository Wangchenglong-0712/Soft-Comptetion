# 真实场景验证证据目录（Evidence）

本目录用于保存**真实用户试点、真实快照回测、真机回归、演示录屏**等可复核证据的脱敏汇总。
当前仓库内**尚未产生真实用户证据**（`STATUS.md` 如实记录 `users_with_orders=0`），请勿在此提交伪造或演示库生成的“真实数据”。

## 提交规则（隐私优先）

- 只提交**汇总/聚合**结果（JSON/CSV/截图），不要提交任何密钥、手机号、邮箱、证件号、订单号原文、精确用户标识；
- 截图需打码用户标识、订单号、支付账号等敏感信息；
- 每个文件保留生成日期与执行命令，便于复核；
- 真实用户参与前请告知数据用途，并允许用户使用「我的数据 → 删除我的全部数据」随时退出。

## 1. 小规模真实用户试点（建议 5–10 人，1–2 周）

可复用的会话记录表头见 [`pilot_sessions_template.csv`](pilot_sessions_template.csv)（只保留汇总行或脱敏行）。
试点结束后在部署环境执行（只读 SQLite，不修改数据）：

```powershell
cd backend
python -X utf8 scripts/pilot_metrics.py --min-users 5 --min-confirmation-rate 0.5 --output ..\docs\evidence\pilot_metrics_YYYYMMDD.json
```

- 未达到 `--min-users` 时脚本返回非零，这是如实门禁，不要绕过；
- 若已配置 `AI_PRICE_PROMPT_PER_MTOK` / `AI_PRICE_COMPLETION_PER_MTOK`，输出包含 token 用量估算成本；
- 节省金额口径以 `GET /api/me/wait-recap` 为准（管理员需带 `X-Admin-Token` 并显式 `user_id`），保存每位参与者的脱敏汇总（可只保留 `summary` 字段与 `orders[].saved_amount/paid_total/reference_price/wait_hours`）。

建议至少记录的指标：
首次建单完成率与耗时中位数、任务理解度（1–5）、通知触达率（按通道）、决策卡确认/拒绝/过期率、误报/打扰率、7 日留存、若有真实付款：实付金额与估算节省金额。

## 2. 真实价格快照回测（需 2–3 周真实巡检）

```powershell
cd backend
python -X utf8 scripts/forecast_backtest_report.py --db data\wait4you.db --history-days 30 --output ..\docs\evidence\forecast_backtest_YYYYMMDD.json
```

- 仅在 `orders_sufficient > 0` 时引用方向准确率、MAE/MAPE、Brier 与校准分箱；
- 必须同时报告 `naive_mae` 与 `mae_skill_vs_naive`，若未优于 naive 基线请如实写明“未证明优于 naive”。

## 3. Android 真机回归（需真机 + HTTPS 服务器）

检查清单（详细说明见 `docs/用户验证方案.md` §3 与 `docs/APK打包说明.md`）：

- [ ] 安装 `构建APK.ps1` 产物，连接 HTTPS 服务器；
- [ ] 新建委托 → 激活 → 真实巡检结果可见；
- [ ] 决策卡到达时通知栏出现，直接点「同意购买」「暂不」验证结果与失败提示；
- [ ] 后台 15 分钟周期同步（`AlarmManager` 非精确；受 Doze 影响可能延后）与开机后恢复；
- [ ] 待付款回填差异金额、支付截图核验、恢复码/迁移码、删除数据；
- [ ] 记录脱敏后的系统通知截图与 `adb logcat` 错误摘要（可选）。

## 4. 演示录屏（3 分钟脚本）

1. 手机 `/u`（或 Android App）一句话建单 → 展示含税明细与预算；
2. 命中 → 决策卡倒计时 → 通知栏/飞书确认 → 官方飞猪链接（只跳转，不代付）；
3. 回填实付/订单号 → 可核验支付回执与审计链校验；
4. 展示未命中诊断、等待成绩单与「我的数据 → 等待成绩单」估算节省；
5. 彩蛋：断网重载 PWA 离线只读快照；讲清 AI 不代付、不自动下单的合规边界。

## 5. 当前已固定的离线验证证据（非真实用户效果）

- 质量门禁命令：`powershell -ExecutionPolicy Bypass -File scripts\quality.ps1`（后端 670 项零网络 pytest + 覆盖率 ≥80%、前端 50 项 Node 单测、离线 AI 评测、备份恢复演练、文档一致性、构建与浏览器 E2E）；
- 端侧/自动化结果见 `STATUS.md` 与 `docs/工程化说明.md`；离线评测 100% 仅表示固定回归用例通过，不代表开放域准确率。
