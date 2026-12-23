"""本地长期记忆检索测试：本人历史数据检索、用户隔离、智能体工具、会话长期摘要与数据主权。"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.enums import ReceiptAction
from app.models import AgentSession, TripPlan
from app.services.clock import now_utc
from app.services.history_memory import HistoryMemoryService, tokenize

from test_shared_delegation import _create_watching_order, _register


def _seed_history(runtime, user_id: str, order_id: int) -> None:
    with runtime.session_factory.begin() as session:
        from app.models import Receipt

        session.add(
            Receipt(
                order_id=order_id,
                action=ReceiptAction.PAYMENT_CONFIRMED,
                detail={"order_no": "FLIGGY20261222", "paid_amount": 1600, "quantity": 2},
                created_at=now_utc(),
            )
        )
        session.add(
            TripPlan(
                order_id=order_id,
                user_id=user_id,
                source="local_model",
                payload={
                    "plan": {
                        "summary": "福州-成都 · 2027-02-14",
                        "timeline": [{"time": "出发前", "title": "在线值机"}],
                        "tips": ["带身份证", "提前 2 小时到机场"],
                    },
                    "facts": {"route": "福州-成都", "date": "2027-02-14", "notes": "和朋友一起吃火锅"},
                },
                created_at=now_utc(),
            )
        )


def test_tokenize_handles_chinese_and_english_numbers():
    tokens = tokenize("上次福州飞成都 FLIGGY20261222 ¥1600")
    assert "福州" in tokens and "成都" in tokens and "成都" in tokens
    assert "fliggy20261222" in tokens
    assert tokenize("") == []


def test_history_memory_search_isolation_and_api(user_client, runtime, client):
    owner, owner_h = _register(user_client)
    order = _create_watching_order(user_client, owner_h)
    _seed_history(runtime, owner["user_id"], order["id"])

    res = user_client.get("/api/ai/memory/search", params={"q": "福州 成都"}, headers=owner_h)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["count"] >= 1
    types = {item["type"] for item in body["results"]}
    assert "order" in types
    assert any(item["order_id"] == order["id"] for item in body["results"])
    assert body["note"]

    # 英文/数字关键词命中回执（单号与金额）
    res2 = user_client.get("/api/ai/memory/search", params={"q": "FLIGGY20261222"}, headers=owner_h).json()
    assert any(item["type"] == "receipt" for item in res2["results"])
    # 行程备注命中行程规划
    res3 = user_client.get("/api/ai/memory/search", params={"q": "火锅"}, headers=owner_h).json()
    assert any(item["type"] == "trip_plan" for item in res3["results"])
    # 无命中返回空
    empty = user_client.get("/api/ai/memory/search", params={"q": "区块链量子"}, headers=owner_h).json()
    assert empty["count"] == 0 and empty["results"] == []

    # 用户隔离：其他用户检索不到
    _other, other_h = _register(user_client)
    other = user_client.get("/api/ai/memory/search", params={"q": "福州 成都"}, headers=other_h).json()
    assert other["count"] == 0
    assert other["searched_docs"] == 0
    # 未登录 401；管理员必须指定 user_id
    assert user_client.get("/api/ai/memory/search", params={"q": "福州"}).status_code == 401
    assert client.get("/api/ai/memory/search", params={"q": "福州"}).status_code == 400
    admin = client.get(
        "/api/ai/memory/search", params={"q": "福州", "user_id": owner["user_id"]}
    )
    assert admin.status_code == 200 and admin.json()["count"] >= 1
    summary = user_client.get("/api/ai/memory/summary", headers=owner_h).json()
    assert summary["by_type"]["order"] >= 1
    assert summary["by_type"]["receipt"] >= 1

    # 数据删除后历史检索清空（不新增表，随既有表清理）
    deleted = user_client.delete("/api/me/data", params={"confirm": "true"}, headers=owner_h)
    assert deleted.status_code == 200, deleted.text
    after = runtime.history_memory.search(owner["user_id"], "福州")
    assert after["count"] == 0


def test_agent_search_my_history_tool_and_session_summary(user_client, runtime, client):
    owner, owner_h = _register(user_client)
    order = _create_watching_order(user_client, owner_h)
    _seed_history(runtime, owner["user_id"], order["id"])

    res = user_client.post(
        "/api/agent/run",
        json={"text": "我上次福州飞成都的委托是什么"},
        headers=owner_h,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    steps = [step.get("name") for step in (body.get("steps") or []) if step.get("type") == "tool"]
    assert "search_my_history" in steps
    assert body["proposals"] == []
    assert "本地历史" in body["reply"]
    assert "福州" in body["reply"]
    caps = client.get("/api/agent/capabilities").json()
    assert any(tool["name"] == "search_my_history" for tool in caps["tools"])
    status = user_client.get("/api/ai/status").json()
    assert "local_history_memory" in status["features"]
    assert status["history_memory"]["enabled"] is True

    # 会话长期摘要压缩：把最近轮次窗口设为 1，跑两轮后较早轮次压缩进 long_term_summary
    runtime.settings.ai_agent_history_turns = 1
    first = user_client.post(
        "/api/agent/run", json={"text": "我的委托"}, headers=owner_h
    ).json()
    sid = first["session_id"]
    second = user_client.post(
        "/api/agent/run",
        json={"text": "预测一下时机", "session_id": sid},
        headers=owner_h,
    )
    assert second.status_code == 200, second.text
    with runtime.session_factory() as session:
        row = session.scalars(
            select(AgentSession).where(AgentSession.session_id == sid)
        ).first()
        assert row is not None
        summary = (row.context or {}).get("long_term_summary") or ""
        assert "我的委托" in summary
        assert row.turn_count == 2


def test_history_memory_service_rejects_empty_user_and_respects_limit(runtime):
    service = HistoryMemoryService(runtime.session_factory)
    try:
        service.search("", "福州")
    except ValueError as exc:
        assert "user_id" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("空 user_id 应拒绝")
    result = service.search("u_none", "福州", limit=100)
    assert result["count"] == 0
    assert result["searched_docs"] == 0
