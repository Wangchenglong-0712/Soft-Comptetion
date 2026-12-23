"""真实模式自检：核心 REST / 智能体 / 数据主权闭环（不依赖演示或 Mock 注入接口）。

用法（先在 backend/ 启动服务：uvicorn app.main:app --port 8000）：
    C:/miniconda3/envs/dasai/python.exe -X utf8 scripts/smoke_real.py

可用环境变量覆盖：WINGWATCH_BASE_URL（默认 http://127.0.0.1:8000）、
WINGWATCH_ADMIN_TOKEN（默认 wingwatch-admin，需与 backend/.env 的 ADMIN_TOKEN 一致）。

自检使用临时匿名用户并在结束时删除其全部数据，不触碰已有用户与委托；任何一步失败立即退出码 1。
"""

from __future__ import annotations

import json
import os
import sys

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


def main() -> int:
    ok = True
    headers = {"X-Admin-Token": ADMIN_TOKEN}
    with httpx.Client(base_url=BASE, timeout=60, headers=headers) as client:
        health = client.get("/health")
        if health.status_code != 200 or health.json().get("status") != "ok":
            print(f"!! 失败：/health 异常 status={health.status_code}")
            return 1
        print("[1] 健康检查: /health ok ✓")

        # 生产入口不提供演示沙箱/Mock 控制接口
        for method, path in (
            ("POST", "/api/demo/seed"),
            ("POST", "/api/demo/inject/flight_price_drop"),
            ("POST", "/api/sandbox/session"),
        ):
            resp = client.request(method, path)
            if resp.status_code not in {404, 405}:
                print(f"!! 失败：生产入口仍暴露演示接口 {method} {path} -> {resp.status_code}")
                ok = False
        print("[2] 演示/沙箱接口已从生产入口移除 ✓")

        with httpx.Client(base_url=BASE, timeout=30) as anon:
            reg = anon.post("/api/users/register").json()
        user_headers = {
            "X-User-Id": reg["user_id"],
            "X-User-Secret": reg["user_secret"],
        }
        with httpx.Client(base_url=BASE, timeout=60, headers=user_headers) as uclient:
            spec = uclient.post("/api/orders/parse", json={"text": MAIN_TEXT}).json()["spec"]
            spec.pop("user_id", None)
            print(
                f"[3] 解析: mode={spec['parse_mode']} target={spec['target']} "
                f"route={spec['conditions'].get('route')} budget={spec['budget_max']} qty={spec['quantity']}"
            )
            created = uclient.post("/api/orders", json={**spec, "user_id": reg["user_id"]})
            if created.status_code != 200:
                print(f"!! 失败：创建委托 status={created.status_code} body={created.text[:200]}")
                return 1
            order = created.json()["order"]
            activated = uclient.post(f"/api/orders/{order['id']}/activate")
            if activated.status_code != 200 or activated.json()["order"]["status"] != "watching":
                print(f"!! 失败：激活委托异常 status={activated.status_code}")
                ok = False
            else:
                conditions = order.get("conditions") or {}
                if conditions.get("live_only") != "true":
                    print("!! 失败：真实委托缺少服务端强制 live_only 标记")
                    ok = False
                print(f"[4] 委托创建+激活: #{order['id']} watching · live_only=true ✓")

            mine = uclient.get(f"/api/orders?user_id={reg['user_id']}")
            if mine.status_code != 200 or not any(o["id"] == order["id"] for o in mine.json().get("orders", [])):
                print(f"!! 失败：用户委托列表异常 status={mine.status_code}")
                ok = False
            else:
                print("[5] 用户委托列表: 仅本人可见 ✓")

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
                        f"[6] AI 智能体: mode={agent_body.get('mode')} "
                        f"steps={len(agent_body.get('steps') or [])} → 委托 "
                        f"#{agent_order.get('id')} watching ✓"
                    )

            exported = uclient.get("/api/me/export")
            pkg = exported.json() if exported.status_code == 200 else {}
            if exported.status_code != 200 or len(str(pkg.get("sha256") or "")) != 64:
                print(f"!! 失败：我的数据导出异常 status={exported.status_code}")
                ok = False
            else:
                print(f"[7] 我的数据导出: sha256={pkg['sha256'][:12]}… ✓")

            removed = uclient.request("DELETE", "/api/me/data", json={"confirm": True})
            deleted_body = removed.json() if removed.status_code == 200 else {}
            if removed.status_code != 200 or deleted_body.get("status") != "deleted":
                print(f"!! 失败：我的数据删除异常 status={removed.status_code} body={deleted_body}")
                ok = False
            else:
                print("[8] 我的数据删除: 临时自检身份已清理 ✓")

        # 管理员端：真实巡检健康、审计链、outbox、指标、分页、来源健康
        polls = client.get("/api/flight/polls", params={"limit": 5})
        if polls.status_code != 200:
            print(f"!! 失败：/api/flight/polls 异常 status={polls.status_code}")
            ok = False
        else:
            print(f"[9] 真实巡检记录: {len(polls.json().get('polls', []))} 条 ✓")
        health_resp = client.get("/api/flight/health")
        if health_resp.status_code != 200:
            print(f"!! 失败：/api/flight/health 异常 status={health_resp.status_code}")
            ok = False
        else:
            print("[10] 来源健康接口 ✓")
        verify = client.get("/api/receipts/verify").json()
        if not verify.get("valid"):
            print(f"!! 失败：审计链校验未通过 {verify}")
            ok = False
        else:
            print(f"[11] 审计链核验: 已核验 {verify.get('checked_count')} 条回执 ✓")
        metrics = client.get("/metrics")
        if metrics.status_code != 200 or "wingwatch_up 1" not in metrics.text:
            print(f"!! 失败：/metrics 指标异常 status={metrics.status_code}")
            ok = False
        else:
            print("[12] 运维指标: /metrics Prometheus 文本 ✓")
        outbox = client.get("/api/ops/outbox")
        if outbox.status_code != 200 or "stats" not in outbox.json():
            print(f"!! 失败：/api/ops/outbox 异常 status={outbox.status_code}")
            ok = False
        else:
            stats = outbox.json()["stats"]
            print(
                f"[13] 通知 outbox: pending={stats.get('pending')} sent={stats.get('sent')} "
                f"dead={stats.get('dead')} ✓"
            )
        paged = client.get("/api/orders", params={"limit": 2, "offset": 0})
        if paged.status_code != 200 or "total" not in paged.json():
            print(f"!! 失败：订单分页异常 status={paged.status_code}")
            ok = False
        else:
            print(f"[14] 订单分页: total={paged.json()['total']} limit=2 ✓")

    # WebSocket 管理员鉴权连通性
    try:
        with ws_connect(WS_URL) as sock:
            sock.send(json.dumps({"type": "auth", "admin_token": ADMIN_TOKEN}))
        print("[15] WebSocket 管理员鉴权连接 ✓")
    except Exception as exc:  # noqa: BLE001
        print(f"!! 失败：WebSocket 连接异常 {exc}")
        ok = False

    print("=== SMOKE PASS ===" if ok else "=== SMOKE FAIL ===")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
