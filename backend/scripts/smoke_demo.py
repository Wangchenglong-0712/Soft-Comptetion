"""演示自检：机票故事线一条命令跑通完整闭环（REST + WebSocket 实时推送）。

用法（先在 backend/ 启动服务：uvicorn app.main:app --port 8000）：
    C:/miniconda3/envs/dasai/python.exe -X utf8 scripts/smoke_demo.py

可用环境变量覆盖：WINGWATCH_BASE_URL（默认 http://127.0.0.1:8000）、
WINGWATCH_ADMIN_TOKEN（默认 wingwatch-admin，需与 backend/.env 的 ADMIN_TOKEN 一致）。

彩排前跑一遍，链路健康才开演；任何一步失败立即退出码 1。
"""

from __future__ import annotations

import json
import os
import sys
import threading

import httpx
from websockets.sync.client import connect as ws_connect

BASE = (
    os.environ.get("WINGWATCH_BASE_URL") or os.environ.get("W4U_BASE_URL", "http://127.0.0.1:8000")
).rstrip("/")
WS_URL = BASE.replace("http://", "ws://").replace("https://", "wss://") + "/ws"
ADMIN_TOKEN = (
    os.environ.get("WINGWATCH_ADMIN_TOKEN")
    or os.environ.get("W4U_ADMIN_TOKEN")
    or "wingwatch-admin"
)

MAIN_TEXT = "帮我蹲2月14日MU5108福州到成都的晚班机票，预算800，两张，2月10日前有效"
SOON_TEXT = "帮我蹲后天MU5209福州到成都的特价机票，预算800，一张，出现先问我"


def create_watching(client: httpx.Client, text: str, user_id: str) -> dict:
    spec = client.post("/api/orders/parse", json={"text": text}).json()["spec"]
    spec["user_id"] = user_id
    order = client.post("/api/orders", json=spec).json()["order"]
    client.post(f"/api/orders/{order['id']}/activate")
    return order


def main() -> int:
    received: list[dict] = []
    stop = threading.Event()

    def listen() -> None:
        try:
            # 两端分离后：WS 首帧发送管理员口令鉴权，才能收到全量消息（card/blocked/event）
            with ws_connect(WS_URL) as sock:
                sock.send(json.dumps({"type": "auth", "admin_token": ADMIN_TOKEN}))
                while not stop.is_set():
                    try:
                        received.append(json.loads(sock.recv(timeout=1)))
                    except TimeoutError:
                        continue
        except Exception as exc:  # noqa: BLE001
            print(f"[ws] 连接失败: {exc}")

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()

    ok = True
    # 管理员端接口（/api/cards、/api/receipts、/api/demo/*）需带 X-Admin-Token
    headers = {"X-Admin-Token": ADMIN_TOKEN}
    with httpx.Client(base_url=BASE, timeout=60, headers=headers) as client:
        client.post("/api/demo/reset")

        # 1) 一句话解析（DeepSeek 真调用：航线/晚班偏好/预算/数量）
        spec = client.post("/api/orders/parse", json={"text": MAIN_TEXT}).json()["spec"]
        print(
            f"[1] 解析: mode={spec['parse_mode']} target={spec['target']} "
            f"route={spec['conditions'].get('route')} time_pref={spec['conditions'].get('time_pref')} "
            f"budget={spec['budget_max']} qty={spec['quantity']}"
        )

        # 2) 挂机：u_demo 演示成交 + u_alice 保持蹲守（演示涨价过滤/黄牛拦截）
        order = create_watching(client, MAIN_TEXT, "u_demo")
        order_alice = create_watching(client, MAIN_TEXT, "u_alice")
        print(f"[2] 挂机: #{order['id']}(u_demo) + #{order_alice['id']}(u_alice)")

        # 3) 主航班降价 → 决策卡（应含同航线竞品对比）
        client.post("/api/demo/inject/flight_price_drop")
        cards = client.get("/api/cards").json()["cards"]
        card = next((c for c in cards if c["order_id"] == order["id"]), None)
        if card is None:
            print("!! 失败：注入降价后没有生成决策卡")
            return 1
        comparisons = card.get("comparisons") or []
        has_compare = any(c.get("flight_no") == "MU5209" for c in comparisons)
        print(
            f"[3] 决策卡: {card['title']} (¥{card['price']} x {card['quantity']})"
            + (" · 竞品对比 ✓" if has_compare else "")
        )
        if not has_compare:
            print("!! 失败：决策卡缺少同航线竞品对比")
            ok = False

        # 4) 手机一键确认 → 官方渠道成交
        confirmed = client.post(f"/api/cards/{card['id']}/confirm").json()
        booking = confirmed["booking"]
        print(
            f"[4] 成交: {booking['order_no']} 总价 ¥{booking['total_price']} "
            f"→ 订单状态 {confirmed['order']['status']}"
        )

        # 5) 突发涨价 → 条件不满足，不打扰（u_alice 还在蹲）
        client.post("/api/demo/inject/flight_price_up")
        # 6) 早班时段不符 → 时段规则过滤（蹲晚班的不看早班）
        client.post("/api/demo/inject/flight_wrong_time")
        receipts = client.get("/api/receipts").json()["receipts"]
        blocked = [r for r in receipts if r["action"] == "blocked"]
        reasons = "；".join(v for r in blocked for v in r["detail"].get("violations", []))
        print(f"[5/6] 涨价+时段过滤: {reasons}")

        # 7) 黄牛"内部渠道"低价票 → 渠道拦截
        client.post("/api/demo/inject/scalper_flight")
        receipts = client.get("/api/receipts").json()["receipts"]
        scalper_blocked = [r for r in receipts if r["action"] == "blocked" and "渠道" in str(r["detail"])]
        print(f"[7] 黄牛拦截: 便宜 ¥{scalper_blocked[0]['detail']['violations'][0] if scalper_blocked else '—'}")

        # 8) 后天出行 + 高德真实天气 + 成交
        order_soon = create_watching(client, SOON_TEXT, "u_demo")
        client.post("/api/demo/inject/flight_soon")
        soon_card = next(
            c for c in client.get("/api/cards").json()["cards"] if c["order_id"] == order_soon["id"]
        )
        weather = soon_card.get("weather")
        print(f"[8] 真实天气: {weather or '（预报范围外/网络异常——点缀能力，不影响演示）'}")
        soon = client.post(f"/api/cards/{soon_card['id']}/confirm").json()
        print(f"    后天单成交: {soon['booking']['order_no']} ¥{soon['booking']['total_price']}")

        # 9) 短窗卡超时 → 自动释放回蹲（"你不确认，它绝不乱买"）
        order_bob = create_watching(client, MAIN_TEXT, "u_bob")
        client.post("/api/demo/inject/flight_price_drop?deadline_minutes=0")
        stats = client.post("/api/demo/sweep").json()["stats"]
        bob_now = client.get(f"/api/orders/{order_bob['id']}").json()["order"]
        if stats["cards_expired"] < 1 or bob_now["status"] != "watching":
            print(f"!! 失败：超时释放异常 stats={stats} order={bob_now['status']}")
            ok = False
        else:
            print(f"[9] 超时释放: 短窗卡过期 → 订单回蹲守 (清扫统计 {stats})")

        # 10) 成交订单导出日历
        ics = client.get(f"/api/orders/{order['id']}/calendar.ics")
        assert ics.status_code == 200 and "BEGIN:VCALENDAR" in ics.text
        print(f"[10] 日历导出: /api/orders/{order['id']}/calendar.ics ✓")

        # 11) W3 审计链：管理员一键核验全部回执哈希链
        verify = client.get("/api/receipts/verify").json()
        if not verify.get("valid") or int(verify.get("checked_count") or 0) < 1:
            print(f"!! 失败：审计链校验未通过 {verify}")
            ok = False
        else:
            print(f"[11] 审计链核验: valid=True · 已核验 {verify['checked_count']} 条回执 ✓")

        # 12) W3 数据源健康度与熔断状态
        health = client.get("/api/flight/health").json()
        source = (health.get("sources") or [{}])[0]
        print(
            f"[12] 数据源健康: {source.get('source')} state={source.get('state')} "
            f"连续失败={source.get('consecutive_failures')} 样本={source.get('sample_count')}"
        )

        # 13) W3 等待洞察 / What-if（预置演示历史报价 → 归因 + 放宽建议）
        seeded = client.post("/api/demo/seed").json()
        seeded_orders = client.get("/api/orders").json()["orders"]
        insight_order = next((o for o in seeded_orders if o["target"] == "福州-成都"), None)
        if insight_order is None:
            print("!! 失败：预置演示订单缺少航线级订单")
            ok = False
        else:
            insight = client.get(f"/api/orders/{insight_order['id']}/insights").json()
            dims = {s.get("dimension") for s in insight.get("what_if", [])}
            if (
                "不构成保证" not in str(insight.get("disclaimer"))
                or not {"budget", "date", "direct"}.issubset(dims)
            ):
                print(f"!! 失败：等待洞察返回不完整 dims={dims} disclaimer={insight.get('disclaimer')}")
                ok = False
            else:
                print(
                    f"[13] 等待体检: 历史候选 {insight['history']['candidate_count']} 条 · "
                    f"建议 {len(insight['what_if'])} 条 · 维度 {sorted(dims)} ✓"
                )
                print(f"     {insight['summary']}")
        _ = seeded

        # 14) W3 我的数据：导出 JSON 审计包（附 sha256）并二次确认删除
        reg = client.post("/api/users/register").json()
        user_headers = {
            "X-User-Id": reg["user_id"],
            "X-User-Secret": reg["user_secret"],
        }
        with httpx.Client(base_url=BASE, timeout=30, headers=user_headers) as uclient:
            me = uclient.get("/api/users/me")
            if me.status_code != 200 or me.json().get("user_id") != reg["user_id"]:
                print(f"!! 失败：用户身份校验异常 status={me.status_code}")
                ok = False
            else:
                print(f"[14a] 身份校验: user_id={me.json()['user_id']} ✓")
            # AI 智能体：工具调用/本地规划 → 待确认方案 → 用户确认后创建并开始盯守
            caps = uclient.get("/api/agent/capabilities")
            agent_run = uclient.post(
                "/api/agent/run",
                json={
                    "text": "帮我蹲明天福州飞成都的晚班直飞机票，预算800，两张",
                    "workflow": "order_intake",
                },
            )
            agent_body = agent_run.json() if agent_run.status_code == 200 else {}
            agent_proposal = (agent_body.get("proposals") or [None])[0]
            if caps.status_code != 200 or agent_run.status_code != 200 or not agent_proposal:
                print(
                    f"!! 失败：AI 智能体运行/方案生成异常 "
                    f"caps={caps.status_code} run={agent_run.status_code} body={agent_body}"
                )
                ok = False
            else:
                confirm = uclient.post(
                    f"/api/agent/sessions/{agent_body['session_id']}"
                    f"/proposals/{agent_proposal['proposal_id']}/confirm"
                )
                confirm_body = confirm.json() if confirm.status_code == 200 else {}
                agent_order = (confirm_body.get("result") or {}).get("order") or {}
                if confirm.status_code != 200 or agent_order.get("status") != "watching":
                    print(f"!! 失败：AI 智能体确认方案异常 status={confirm.status_code} body={confirm_body}")
                    ok = False
                else:
                    print(
                        f"[14b] AI 智能体: mode={agent_body.get('mode')} "
                        f"steps={len(agent_body.get('steps') or [])} → 确认后委托 "
                        f"#{agent_order.get('id')} watching ✓"
                    )
            exported = uclient.get("/api/me/export")
            pkg = exported.json() if exported.status_code == 200 else {}
            if exported.status_code != 200 or len(str(pkg.get("sha256") or "")) != 64:
                print(f"!! 失败：我的数据导出异常 status={exported.status_code}")
                ok = False
            else:
                print(f"[14] 我的数据导出: sha256={pkg['sha256'][:12]}… · 格式 {pkg.get('format')} ✓")
            removed = uclient.request("DELETE", "/api/me/data", json={"confirm": True})
            deleted_body = removed.json() if removed.status_code == 200 else {}
            deleted_counts = deleted_body.get("deleted") or {}
            if (
                removed.status_code != 200
                or deleted_body.get("status") != "deleted"
                or int(deleted_counts.get("agent_sessions") or 0) < 1
            ):
                print(f"!! 失败：我的数据删除异常 status={removed.status_code} body={deleted_body}")
                ok = False
            else:
                print(
                    f"     数据删除与匿名清理审计: receipt #{deleted_body.get('audit_receipt_id')} ✓ "
                    f"（含智能体会话 {deleted_counts.get('agent_sessions')} / 运行 {deleted_counts.get('agent_runs')}）"
                )

        # 15) 工程化加固：Prometheus 指标 / 通知 outbox / 订单分页过滤
        metrics = client.get("/metrics")
        if metrics.status_code != 200 or "wingwatch_up 1" not in metrics.text:
            print(f"!! 失败：/metrics 指标异常 status={metrics.status_code}")
            ok = False
        else:
            print("[15] 运维指标: /metrics Prometheus 文本 ✓")
        outbox = client.get("/api/ops/outbox")
        if outbox.status_code != 200 or "stats" not in outbox.json():
            print(f"!! 失败：/api/ops/outbox 异常 status={outbox.status_code}")
            ok = False
        else:
            stats = outbox.json()["stats"]
            print(
                f"[16] 通知 outbox: pending={stats.get('pending')} sent={stats.get('sent')} "
                f"dead={stats.get('dead')} ✓"
            )
        paged = client.get("/api/orders", params={"limit": 2, "offset": 0})
        if paged.status_code != 200 or "total" not in paged.json() or len(paged.json().get("orders", [])) > 2:
            print(f"!! 失败：订单分页异常 status={paged.status_code}")
            ok = False
        else:
            print(f"[17] 订单分页: total={paged.json()['total']} limit=2 ✓")

        # 收尾：现场清空，方便下次彩排
        client.post("/api/demo/reset")

    stop.set()
    listener.join(timeout=3)

    counts: dict[str, int] = {}
    for msg in received:
        key = str(msg.get("type"))
        counts[key] = counts.get(key, 0) + 1
    print(f"[ws] WS 实时消息统计: {counts}")
    if counts.get("reminder"):
        print(f"[提醒助手] 订票成功出行提醒已推送 x{counts['reminder']}")
    if not counts.get("card"):
        print("!! 失败：WebSocket 未收到 card 推送")
        ok = False
    if not counts.get("blocked"):
        print("!! 失败：WebSocket 未收到 blocked 推送")
        ok = False

    print("=== SMOKE PASS ===" if ok else "=== SMOKE FAIL ===")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
