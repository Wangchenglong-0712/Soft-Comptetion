"""演示自检：一条命令跑通完整闭环（REST + WebSocket 实时推送）。

用法（先在 backend/ 启动服务：uvicorn app.main:app --port 8000）：
    C:/miniconda3/envs/dasai/python.exe -X utf8 scripts/smoke_demo.py

彩排前跑一遍，链路健康才开演；任何一步失败立即退出码 1。
"""

from __future__ import annotations

import json
import sys
import threading

import httpx
from websockets.sync.client import connect as ws_connect

BASE = "http://127.0.0.1:8000"
WS_URL = "ws://127.0.0.1:8000/ws"

TICKET_TEXT = "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效"
FLIGHT_TEXT = "帮我蹲2月14日MU5108的机票，预算800，两张，出现先问我，2月13日前有效"


def main() -> int:
    received: list[dict] = []
    stop = threading.Event()

    def listen() -> None:
        try:
            with ws_connect(WS_URL) as sock:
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
    with httpx.Client(base_url=BASE, timeout=20) as client:
        client.post("/api/demo/reset")

        # 1) 一句话解析（演示模式为 DeepSeek 真调用）
        spec = client.post("/api/orders/parse", json={"text": TICKET_TEXT}).json()["spec"]
        print(
            f"[1] 解析: mode={spec['parse_mode']} target={spec['target']} "
            f"budget={spec['budget_max']} qty={spec['quantity']} valid={spec['valid_until']}"
        )
        spec["user_id"] = "u_demo"

        # 2) 创建 + 挂机：u_demo（演示成交）+ u_alice（仍在蹲守，演示黄牛拦截）
        order = client.post("/api/orders", json=spec).json()["order"]
        client.post(f"/api/orders/{order['id']}/activate")
        spec_alice = dict(spec)
        spec_alice["user_id"] = "u_alice"
        order_alice = client.post("/api/orders", json=spec_alice).json()["order"]
        client.post(f"/api/orders/{order_alice['id']}/activate")
        print(f"[2] 挂机: #{order['id']}(u_demo) + #{order_alice['id']}(u_alice) 「{order['target']}」")

        # 3) 注入官方退票 → 两个用户各得一张决策卡
        client.post("/api/demo/inject/refund_exhibition")
        cards = client.get("/api/cards").json()["cards"]
        card = next((c for c in cards if c["order_id"] == order["id"]), None)
        if card is None:
            print("!! 失败：注入退票后没有生成决策卡")
            return 1
        print(
            f"[3] 决策卡: {card['title']} (¥{card['price']} x {card['quantity']}, "
            f"确认窗口剩 {card['remaining_seconds']}s)"
        )

        # 4) 手机一键确认 → 官方渠道成交
        confirmed = client.post(f"/api/cards/{card['id']}/confirm").json()
        booking = confirmed["booking"]
        print(
            f"[4] 成交: {booking['order_no']} 总价 ¥{booking['total_price']} "
            f"→ 订单状态 {confirmed['order']['status']}"
        )

        # 5) 黄牛高价 → 规则拦截，手机不受打扰
        client.post("/api/demo/inject/scalper_high_price")
        receipts = client.get("/api/receipts").json()["receipts"]
        blocked = next(r for r in receipts if r["action"] == "blocked")
        print(f"[5] 拦截黄牛: {'；'.join(blocked['detail']['violations'])}")

        # 6) 机票降价但只剩一张 → 部分接受，自动更新继续蹲
        spec2 = client.post("/api/orders/parse", json={"text": FLIGHT_TEXT}).json()["spec"]
        spec2["user_id"] = "u_demo"
        order2 = client.post("/api/orders", json=spec2).json()["order"]
        client.post(f"/api/orders/{order2['id']}/activate")
        client.post("/api/demo/inject/flight_one_left")
        flight_card = client.get("/api/cards").json()["cards"][0]
        partial = client.post(f"/api/cards/{flight_card['id']}/confirm").json()
        print(
            f"[6] 部分接受: ¥{partial['booking']['total_price']} 成交 1 张, "
            f"继续蹲 {partial['order']['quantity']} 张 (状态 {partial['order']['status']})"
        )

        # 6.5) 成交订单导出日历（.ics）
        ics = client.get(f"/api/orders/{order['id']}/calendar.ics")
        assert ics.status_code == 200 and "BEGIN:VCALENDAR" in ics.text
        print(f"[6.5] 日历导出: /api/orders/{order['id']}/calendar.ics ✓ (含订单号 {booking['order_no']})")

        # 7) 短窗决策卡超时 → 自动释放回蹲（"你不确认，它绝不乱买"）
        spec3 = client.post("/api/orders/parse", json={"text": TICKET_TEXT}).json()["spec"]
        spec3["user_id"] = "u_bob"
        order3 = client.post("/api/orders", json=spec3).json()["order"]
        client.post(f"/api/orders/{order3['id']}/activate")
        client.post("/api/demo/inject/refund_exhibition?deadline_minutes=0")
        stats = client.post("/api/demo/sweep").json()["stats"]
        order3_now = client.get(f"/api/orders/{order3['id']}").json()["order"]
        bob_card = next(
            c for c in client.get("/api/cards").json()["cards"] if c["order_id"] == order3["id"]
        )
        if stats["cards_expired"] < 1 or order3_now["status"] != "watching" or bob_card["status"] != "expired":
            print(f"!! 失败：超时释放异常 stats={stats} order={order3_now['status']} card={bob_card['status']}")
            ok = False
        else:
            print(f"[7] 超时释放: 短窗卡过期 → 订单回蹲守 (清扫统计 {stats})")

        # 8) 真实世界点缀：后天出行机票 + 高德真实天气预报
        SOON_TEXT = "帮我蹲后天MU5209的特价机票，预算800，一张，出现先问我"
        spec4 = client.post("/api/orders/parse", json={"text": SOON_TEXT}).json()["spec"]
        spec4["user_id"] = "u_demo"
        order4 = client.post("/api/orders", json=spec4).json()["order"]
        client.post(f"/api/orders/{order4['id']}/activate")
        client.post("/api/demo/inject/flight_soon")
        cards = client.get("/api/cards").json()["cards"]
        soon_card = next(c for c in cards if c["order_id"] == order4["id"])
        if soon_card.get("weather"):
            print(f"[8] 真实天气: {soon_card['weather']} (高德 API 实时预报)")
        else:
            print("[8] 真实天气: 未取到（预报范围外或网络异常——点缀能力，不影响演示)")

        # 收尾：现场清空，方便下次彩排
        client.post("/api/demo/reset")

    stop.set()
    listener.join(timeout=3)

    counts: dict[str, int] = {}
    for msg in received:
        key = str(msg.get("type"))
        counts[key] = counts.get(key, 0) + 1
    print(f"[7] WS 实时消息统计: {counts}")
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
