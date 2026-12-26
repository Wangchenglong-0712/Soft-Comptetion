"""AI 主动守候日报（Ambient AI）：本地模板 / 云端事实校验降级 / 幂等定时 / 推送 / 数据主权测试。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.enums import OrderCategory, OrderStatus
from app.models import DailyBrief, DelegationOrder
from app.services.clock import now_utc
from app.services.daily_brief import DailyBriefService
from app.services.llm_client import LLMError

from factories import make_order

# 2026-12-23 00:30 UTC = 08:30 Asia/Shanghai（已过默认 8 点）
MORNING_UTC = datetime(2026, 12, 23, 0, 30)
# 2026-12-22 23:00 UTC = 2026-12-23 07:00 Asia/Shanghai（早于 8 点）
EARLY_UTC = datetime(2026, 12, 22, 23, 0)


class FakeLLM:
    model = "mock-brief-llm"

    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = 0
        self.last_user_prompt = ""

    def chat_json(self, system_prompt, user_prompt, **kwargs):
        self.calls += 1
        self.last_user_prompt = user_prompt
        if self.error:
            raise self.error
        return self.payload


class BriefRecorder:
    def __init__(self):
        self.items = []

    def notify_daily_brief(self, user_id, brief):
        self.items.append((user_id, brief))


def _make_user_order(runtime, *, target="福州-成都", date="2027-02-14", budget=800):
    user_id, _secret = runtime.user_service.register()
    with runtime.session_factory.begin() as session:
        order = make_order(
            user_id=user_id,
            category=OrderCategory.FLIGHT,
            target=target,
            quantity=2,
            budget_max=budget,
            conditions={"route": "福州-成都", "date": date},
            valid_until=now_utc() + timedelta(days=3),
        )
        order.status = OrderStatus.WATCHING
        session.add(order)
        session.flush()
        order_id = order.id
    return user_id, order_id


def _service(runtime, *, now=MORNING_UTC, llm=None, notifier=None):
    return DailyBriefService(
        runtime.session_factory,
        runtime.settings,
        notifier=notifier,
        forecast=runtime.forecast,
        llm=llm,
        audit=runtime.ai_audit,
        ai_policy=runtime.ai_policy,
        now_fn=lambda: now,
    )


def test_daily_brief_local_generation_persists_and_is_idempotent(runtime):
    user_id, order_id = _make_user_order(runtime)
    service = _service(runtime)
    brief = service.generate_for_user(user_id, force=True, persist=True, push=False)
    assert brief is not None
    assert brief["source"] == "local_model"
    assert brief["order_count"] == 1
    assert brief["brief_date"] == "2026-12-23"
    assert "1" in brief["headline"]
    item = brief["orders"][0]
    assert item["order_id"] == order_id
    assert item["target"] == "福州-成都"
    assert item["status_label"] == "蹲守中"
    assert item["suggestion"]
    assert brief["disclaimer"]
    assert brief["invocation_id"] is not None

    cached = service.generate_for_user(user_id, force=False)
    assert cached["cached"] is True
    assert cached["brief_id"] == brief["brief_id"]

    stats = service.tick()
    assert stats["generated"] == 0
    assert stats["skipped"] >= 1

    latest = service.latest_for_user(user_id)
    assert latest["brief_id"] == brief["brief_id"]
    assert latest["source"] == "local_model"

    invocations = runtime.ai_audit.list_invocations(user_id=user_id)["invocations"]
    row = next(i for i in invocations if i["purpose"] == "daily_brief")
    assert row["mode"] == "local"
    assert row["provider"] == "local"


def test_daily_brief_tick_respects_hour_and_pushes_once(runtime):
    user_id, _order_id = _make_user_order(runtime)
    recorder = BriefRecorder()
    early = _service(runtime, now=EARLY_UTC, notifier=recorder)
    assert early.tick()["generated"] == 0
    assert recorder.items == []

    morning = _service(runtime, now=MORNING_UTC, notifier=recorder)
    stats = morning.tick()
    assert stats["generated"] == 1
    assert len(recorder.items) == 1
    pushed_user, pushed_brief = recorder.items[0]
    assert pushed_user == user_id
    assert pushed_brief["order_count"] == 1
    # 同一本地日期再次 tick 不重复生成/推送
    stats2 = morning.tick()
    assert stats2["generated"] == 0
    assert len(recorder.items) == 1


def test_daily_brief_cloud_narrative_and_hallucination_fallback(runtime):
    user_id, order_id = _make_user_order(runtime, budget=800)
    good = FakeLLM(
        {
            "headline": "今日 1 个委托守候中",
            "summary": "福州-成都预算 800 元，2 张票继续蹲守，暂未命中符合条件报价。",
            "order_notes": [{"order_id": order_id, "note": "历史样本不足，继续积累报价"}],
            "suggestions": ["保持预算 800 元继续蹲守"],
        }
    )
    service = _service(runtime, llm=good)
    brief = service.generate_for_user(user_id, force=True)
    assert good.calls == 1
    assert brief["source"] == "cloud_llm"
    assert brief["provider"] == "deepseek"
    assert brief["mode"] == "cloud"
    assert brief["headline"] == "今日 1 个委托守候中"
    assert brief["orders"][0]["ai_note"] == "历史样本不足，继续积累报价"
    assert brief["suggestions"] == ["保持预算 800 元继续蹲守"]
    invocations = runtime.ai_audit.list_invocations(user_id=user_id)["invocations"]
    row = next(i for i in invocations if i["purpose"] == "daily_brief" and i["mode"] == "cloud")
    assert row["checks_passed"] is True

    bogus = FakeLLM(
        {
            "headline": "今日最低价 ¥9999",
            "summary": "已经帮你以 ¥8888 锁定机票",
            "order_notes": [],
            "suggestions": ["立刻付款"],
        }
    )
    service_bad = _service(runtime, llm=bogus)
    brief_bad = service_bad.generate_for_user(user_id, force=True)
    assert bogus.calls == 1
    assert brief_bad["source"] == "local_model"
    assert brief_bad["mode"] == "fallback"
    assert "事实之外的数字" in brief_bad["fallback_reason"]
    assert "9999" not in brief_bad["headline"]

    error_llm = FakeLLM(error=LLMError("upstream timeout"))
    brief_err = _service(runtime, llm=error_llm).generate_for_user(user_id, force=True)
    assert brief_err["mode"] == "fallback"
    assert brief_err["source"] == "local_model"


def test_daily_brief_grounding_accepts_full_facts_and_number_formatting(runtime):
    user_id, order_id = _make_user_order(runtime, budget=1200)

    class GroundedLLM(FakeLLM):
        def chat_json(self, system_prompt, user_prompt, **kwargs):
            self.calls += 1
            self.last_user_prompt = user_prompt
            import json as _json

            facts = _json.loads(user_prompt)
            item = facts["orders"][0]
            return {
                "headline": f"今天共 {facts['order_count']} 个委托守候中",
                "summary": (
                    f"{item['target']} 预算 ¥{item['budget_max']:,.2f}，"
                    f"{item['quantity']} 张，有效期至 {item['valid_until_local']}"
                ),
                "order_notes": [{"order_id": item["order_id"], "note": "继续蹲守并等待报价"}],
                "suggestions": ["保持预算继续蹲守"],
            }

    scoped = GroundedLLM()
    service = _service(runtime, llm=scoped)
    brief = service.generate_for_user(user_id, force=True)
    assert brief["source"] == "cloud_llm"
    assert brief["mode"] == "cloud"
    assert brief["headline"] == "今天共 1 个委托守候中"
    assert "1,200.00" in brief["summary"]
    assert '"valid_until_local"' in scoped.last_user_prompt
    assert '"order_count"' in scoped.last_user_prompt
    assert brief["orders"][0]["ai_note"] == "继续蹲守并等待报价"


def test_daily_brief_rejection_records_unexpected_numbers_in_audit(runtime):
    user_id, _order_id = _make_user_order(runtime, budget=800)
    bogus = FakeLLM(
        {
            "headline": "今日最低价 ¥9999，预测准确率 98.5%",
            "summary": "已经帮你锁定机票并自动付款",
            "order_notes": [],
            "suggestions": ["立刻付款"],
        }
    )
    service = _service(runtime, llm=bogus)
    brief = service.generate_for_user(user_id, force=True)
    assert brief["source"] == "local_model"
    assert brief["mode"] == "fallback"
    invocations = runtime.ai_audit.list_invocations(user_id=user_id)["invocations"]
    row = next(i for i in invocations if i["purpose"] == "daily_brief" and i["mode"] == "fallback")
    assert row["checks_passed"] is False
    assert row["detail"]["unexpected_numbers"] == ["98.5", "9999"]
    assert "9999" not in brief["headline"]


def test_daily_brief_respects_local_only_policy_and_quota(runtime):
    user_id, _order_id = _make_user_order(runtime)
    fake = FakeLLM(
        {
            "headline": "今日 1 个委托守候中",
            "summary": "继续蹲守",
            "order_notes": [],
            "suggestions": [],
        }
    )
    runtime.ai_policy.set(user_id, cloud_ai_enabled=False)
    service = _service(runtime, llm=fake)
    brief = service.generate_for_user(user_id, force=True)
    assert fake.calls == 0
    assert brief["source"] == "local_model"
    assert brief["mode"] == "local"
    assert "仅本地 AI" in brief["fallback_reason"]

    runtime.ai_policy.set(user_id, cloud_ai_enabled=True)
    runtime.settings.ai_daily_cloud_call_limit = 0  # 0 表示不限制
    # 直接构造一个已达到配额的场景：用 FakeLLM 但把今日已用次数塞满
    from app.models import AIInvocation

    with runtime.session_factory.begin() as session:
        for _ in range(2):
            session.add(
                AIInvocation(
                    user_id=user_id,
                    purpose="ai_draft",
                    provider="deepseek",
                    model="mock",
                    mode="cloud",
                    status="ok",
                    created_at=now_utc(),
                )
            )
    runtime.settings.ai_daily_cloud_call_limit = 1
    service2 = _service(runtime, llm=fake)
    brief2 = service2.generate_for_user(user_id, force=True)
    assert fake.calls == 0
    assert "上限" in brief2["fallback_reason"]


def test_daily_brief_api_auth_generate_and_status(runtime, user_client):
    user_id, _order_id = _make_user_order(runtime)
    # 未登录不可用
    assert user_client.get("/api/ai/daily-brief").status_code == 401
    # API 注册新用户并建单
    reg = user_client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    # 新用户没有委托：生成返回 brief=null
    empty = user_client.post("/api/ai/daily-brief/generate", headers=headers)
    assert empty.status_code == 200, empty.text
    assert empty.json()["brief"] is None
    assert "没有进行中的委托" in empty.json()["message"]

    with runtime.session_factory.begin() as session:
        order = make_order(
            user_id=reg["user_id"],
            category=OrderCategory.FLIGHT,
            target="上海-北京",
            quantity=1,
            budget_max=1200,
            conditions={"route": "上海-北京", "date": "2027-02-20"},
            valid_until=now_utc() + timedelta(days=3),
        )
        order.status = OrderStatus.WATCHING
        session.add(order)
    generated = user_client.post("/api/ai/daily-brief/generate", headers=headers)
    assert generated.status_code == 200, generated.text
    brief = generated.json()["brief"]
    assert brief["order_count"] == 1
    got = user_client.get("/api/ai/daily-brief", headers=headers).json()
    assert got["brief"]["brief_id"] == brief["brief_id"]
    assert got["schedule"]["enabled"] is True
    status = user_client.get("/api/ai/status").json()
    assert "daily_brief" in status["features"]
    assert status["daily_brief"]["enabled"] is True


def test_daily_brief_included_in_export_and_deletion(runtime, user_client):
    reg = user_client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    with runtime.session_factory.begin() as session:
        order = make_order(
            user_id=reg["user_id"],
            category=OrderCategory.FLIGHT,
            target="广州-成都",
            quantity=1,
            budget_max=700,
            conditions={"route": "广州-成都", "date": "2027-03-01"},
            valid_until=now_utc() + timedelta(days=3),
        )
        order.status = OrderStatus.WATCHING
        session.add(order)
    res = user_client.post("/api/ai/daily-brief/generate", headers=headers)
    assert res.status_code == 200
    exported = user_client.get("/api/me/export", headers=headers).json()
    assert len(exported["data"]["daily_briefs"]) == 1
    deleted = user_client.request(
        "DELETE", "/api/me/data", params={"confirm": "true"}, headers=headers
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"]["daily_briefs"] == 1
    with runtime.session_factory() as session:
        from sqlalchemy import select

        rows = session.scalars(select(DailyBrief).where(DailyBrief.user_id == reg["user_id"])).all()
        assert rows == []
