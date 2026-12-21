"""P2-2 多模态 AI 行程规划测试（本地规划 / 云端数字护栏 / 视觉降级 / 接口）。"""

from __future__ import annotations

from datetime import timedelta

from app.config import Settings
from app.models import DelegationOrder, FlightOfferSnapshot
from app.services.ai_audit import AIAuditService
from app.services.clock import now_utc
from app.services.local_ai import LocalAIEngine
from app.services.trip_planning import TripPlanningService


def _register(client):
    reg = client.post("/api/users/register").json()
    return reg, {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def _create_flight_order(client, headers):
    spec = client.post(
        "/api/orders/parse",
        json={"text": "帮我蹲2月14日福州到成都的晚班直飞机票，预算800，两张"},
        headers=headers,
    ).json()["spec"]
    spec["user_id"] = headers["X-User-Id"]
    spec["conditions"]["live_only"] = "true"
    res = client.post("/api/orders", json=spec, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["order"]


def _add_offer(runtime, order):
    with runtime.session_factory.begin() as session:
        session.add(
            FlightOfferSnapshot(
                route=order["conditions"]["route"],
                date=order["conditions"]["date"],
                flight_no="MF1001",
                airline="厦航",
                journey_type="直达",
                depart_time="19:30",
                cabin_class="经济舱",
                seats=3,
                price=760,
                price_basis="final",
                source="flyai",
                observed_at=now_utc(),
            )
        )


def test_trip_plan_api_local_fallback_and_facts(user_client, runtime):
    _, headers = _register(user_client)
    order = _create_flight_order(user_client, headers)
    _add_offer(runtime, order)

    res = user_client.post(
        f"/api/orders/{order['id']}/trip-plan",
        json={"notes": "住春熙路，晚上想吃火锅"},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()["trip_plan"]
    plan = body["plan"]
    assert plan["source"] == "local_model"
    assert plan["model"] == "local-trip-planner-v1"
    assert body["facts"]["flight_no"] == "MF1001"
    assert body["facts"]["depart_time"] == "19:30"
    assert body["facts"]["distance_km"] and body["facts"]["distance_km"] > 1000
    assert "直线距离" in (body["facts"]["map_note"] or "")
    assert any("住春熙路" in item["detail"] for item in plan["timeline"])
    assert plan["tips"]
    assert "不构成" not in body["disclaimer"] or "官方" in body["disclaimer"]
    assert body["image_note"] is None
    assert body["image_used"] is False

    latest = user_client.get(f"/api/orders/{order['id']}/trip-plan", headers=headers).json()["trip_plan"]
    assert latest["id"] == body["id"]
    assert latest["plan"]["summary"] == plan["summary"]

    # 上传图片但未配置视觉模型：明确提示未识别，不编造
    with_img = user_client.post(
        f"/api/orders/{order['id']}/trip-plan",
        json={"notes": "带爸妈", "image_base64": "aGVsbG8=", "image_media_type": "image/png"},
        headers=headers,
    ).json()["trip_plan"]
    assert with_img["image_used"] is False
    assert "未配置多模态模型" in with_img["image_note"] or "图片识别失败" in with_img["image_note"]

    # 其他用户不可访问
    _, other = _register(user_client)
    assert user_client.get(f"/api/orders/{order['id']}/trip-plan", headers=other).status_code == 404
    assert user_client.post(f"/api/orders/{order['id']}/trip-plan", json={}, headers=other).status_code == 404


class FakeLLM:
    model = "mock-cloud"

    def __init__(self, output=None, error=None):
        self.output = output
        self.error = error

    def chat_json(self, system_prompt, user_prompt):
        if self.error:
            raise self.error
        return self.output


class FakeVision:
    model = "mock-vision"

    def __init__(self, payload=None):
        self.payload = payload

    def extract_json(self, system_prompt, user_prompt, image_b64, media_type="image/png"):
        return self.payload


def _order_for_service(session_factory, user_id="u_tp") -> int:
    with session_factory.begin() as session:
        order = DelegationOrder(
            user_id=user_id,
            target="福州-成都",
            category="flight",
            conditions={"route": "福州-成都", "date": "2027-02-14", "live_only": "true"},
            quantity=1,
            budget_max=900,
            valid_until=now_utc() + timedelta(days=5),
        )
        session.add(order)
        session.flush()
        return order.id


def test_trip_plan_cloud_llm_grounding_guard_and_vision(session_factory):
    order_id = _order_for_service(session_factory)
    settings = Settings(database_url="sqlite://", ai_vision_api_key="vk")
    audit = AIAuditService(session_factory)
    local = LocalAIEngine()

    # 正常：数字都来自事实（2027-02-14、900）→ 采用云端增强
    good = FakeLLM(
        output={
            "summary": "2027-02-14 福州到成都，预算 900 内出行",
            "tips": ["提前 2 小时到机场"],
            "timeline_additions": [
                {"time": "2027-02-14 17:00", "title": "出发去机场", "detail": "预留地面交通时间"}
            ],
            "checklist_additions": ["身份证"],
        }
    )
    service = TripPlanningService(
        session_factory, settings, llm=good, local_engine=local, audit=audit
    )
    result = service.build_plan(order_id)
    assert result["plan"]["source"] == "cloud_llm"
    assert result["plan"]["summary"].startswith("2027-02-14")
    assert result["plan"]["model"] == "mock-cloud"

    # 幻觉：编造事实外的数字 1234 → 拒绝并回退本地规划
    hallucinated = FakeLLM(
        output={
            "summary": "票价仅 1234 元，赶紧买",
            "tips": ["立刻付款"],
            "timeline_additions": [],
            "checklist_additions": [],
        }
    )
    service_bad = TripPlanningService(
        session_factory, settings, llm=hallucinated, local_engine=local, audit=audit
    )
    result_bad = service_bad.build_plan(order_id)
    assert result_bad["plan"]["source"] == "local_model"
    assert "事实之外的数字" in (result_bad["fallback_reason"] or "")

    # 视觉模型：提取图片事实并写入时间线
    vision = FakeVision(
        payload={
            "recognized_text": "酒店：春熙路某酒店",
            "facts": [{"title": "酒店", "detail": "春熙路附近入住"}],
            "notes": "",
        }
    )
    service_vision = TripPlanningService(
        session_factory,
        settings,
        llm=None,
        vision=vision,
        local_engine=local,
        audit=audit,
    )
    result_v = service_vision.build_plan(order_id, notes="", image_b64="aGVsbG8=")
    assert result_v["image_used"] is True
    assert result_v["facts"]["image_facts"][0]["title"] == "酒店"
    assert any(item["time"] == "图片信息" for item in result_v["plan"]["timeline"])
    assert result_v["plan"]["source"] == "local_model"

    # 云端调用审计记录
    invocations = audit.list_invocations()["invocations"]
    assert any(item["purpose"] == "trip_plan_narrative" for item in invocations)
    assert any(item["purpose"] == "trip_plan_vision" for item in invocations)
