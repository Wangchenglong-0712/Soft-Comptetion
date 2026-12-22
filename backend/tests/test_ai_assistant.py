"""AI 草稿（本地端侧模型 / 云端降级 / 多模态）与 AI 审计测试（零网络）。"""

from __future__ import annotations

from app.config import Settings
from app.engines.order_parser import OrderParser
from app.services.ai_assistant import AIAssistantService
from app.services.ai_audit import AIAuditService
from app.services.llm_client import DeepSeekClient, LLMError
from app.services.local_ai import LocalAIEngine
from app.services.preference_memory import PreferenceMemoryService


class FakeLLM:
    model = "mock-cloud-llm"

    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = 0

    def parse_json(self, system_prompt, user_prompt):
        self.calls += 1
        if self.error:
            raise self.error
        return self.payload


class FakeVision:
    model = "mock-vision"

    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = 0

    def extract_json(self, system_prompt, user_prompt, image_b64, media_type="image/png"):
        self.calls += 1
        if self.error:
            raise self.error
        return self.payload


def test_local_intent_model_and_draft_offline():
    engine = LocalAIEngine()
    assert engine.available is True
    info = engine.info()
    assert info["available"] is True
    assert info["version"] == "ww-local-intent-v1"
    assert info["train_accuracy"] >= 0.9
    # 独立留出评估集：训练样本从 57 扩充后应保持可泛化，而非只背训练集
    assert info["trained_samples"] >= 100
    assert info["eval_samples"] >= 50
    assert info["eval_accuracy"] >= 0.85
    assert info["eval_macro_f1"] >= 0.8
    assert set(info["eval_per_label"]) == {"create", "query", "cancel", "update", "other"}

    assert engine.predict_intent("帮我蹲福州到成都的机票")["intent"] == "create"
    assert engine.predict_intent("我的委托")["intent"] == "query"
    assert engine.predict_intent("取消委托3")["intent"] == "cancel"
    assert engine.predict_intent("预算改成700")["intent"] == "update"

    draft = engine.draft_flight_spec("帮我蹲明天福州飞成都的晚班直飞机票，预算800，两张")
    spec = draft["spec"]
    assert spec["category"] == "flight"
    assert spec["conditions"]["route"] == "福州-成都"
    assert spec["conditions"]["time_pref"] == "晚"
    assert spec["conditions"]["direct_only"] == "true"
    assert spec["budget_max"] == 800
    assert spec["quantity"] == 2
    assert "date" in spec["conditions"]


def test_ai_draft_api_uses_local_model_when_no_cloud_key(user_client, client):
    status = user_client.get("/api/ai/status").json()
    assert status["cloud_llm_available"] is False
    assert status["weather_available"] is False
    assert status["local_model"]["available"] is True
    assert status["local_model"]["version"] == "ww-local-intent-v1"
    assert "local_fallback_model" in status["features"]

    reg = user_client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    res = user_client.post(
        "/api/ai/draft",
        json={"text": "帮我蹲明天福州飞成都的晚班直飞机票，预算800，两张"},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    draft = body["draft"]
    assert draft["source"] == "local_model"
    assert draft["provider"] == "local"
    assert draft["model"] == "ww-local-intent-v1"
    assert draft["spec"]["category"] == "flight"
    assert draft["spec"]["conditions"]["route"] == "福州-成都"
    assert draft["spec"]["budget_max"] == 800
    assert draft["spec"]["quantity"] == 2
    assert draft["missing_fields"] == []
    assert body["invocation_id"] is not None

    # 管理端 AI 审计与统计
    invocations = client.get("/api/ai/invocations").json()["invocations"]
    assert any(item["purpose"] == "ai_draft" and item["mode"] == "local" for item in invocations)
    stats = client.get("/api/ai/stats").json()
    assert stats["total"] >= 1
    assert stats["by_mode"].get("local", 0) >= 1

    # 用户端也能查看自己的 AI 调用（透明可控）
    mine = user_client.get("/api/ai/me/invocations", headers=headers).json()
    assert any(item["purpose"] == "ai_draft" for item in mine["invocations"])

    # 空输入与非法图片
    assert user_client.post("/api/ai/draft", json={"text": ""}, headers=headers).status_code == 422
    bad_img = user_client.post(
        "/api/ai/draft",
        json={"image_base64": "not-base64", "image_media_type": "text/plain"},
        headers=headers,
    )
    assert bad_img.status_code == 422


def test_cloud_llm_then_local_fallback_and_vision_in_service(session_factory):
    settings = Settings(database_url="sqlite://")
    audit = AIAuditService(session_factory)
    local = LocalAIEngine()

    # 云端成功
    cloud_payload = {
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14", "time_pref": "晚"},
        "quantity": 2,
        "budget_max": 800,
        "alternatives": [],
        "valid_until": None,
        "follow_up_questions": [],
    }
    fake_llm = FakeLLM(payload=cloud_payload)
    parser = OrderParser(fake_llm)
    assistant = AIAssistantService(
        settings, parser=parser, llm=fake_llm, local_engine=local, audit=audit
    )
    result = assistant.draft(text="帮我蹲2月14日福州到成都的晚班机票，预算800，两张")["draft"]
    assert result["source"] == "cloud_llm"
    assert result["provider"] == "deepseek"
    assert result["model"] == "mock-cloud-llm"
    assert result["spec"]["conditions"]["date"] == "2027-02-14"
    assert fake_llm.calls == 1

    # 云端失败 → 本地端侧模型兜底，并记录 fallback 原因
    failing_llm = FakeLLM(error=LLMError("network down"))
    assistant2 = AIAssistantService(
        settings,
        parser=OrderParser(failing_llm),
        llm=failing_llm,
        local_engine=local,
        audit=audit,
    )
    result2 = assistant2.draft(text="帮我蹲明天福州飞成都的机票，预算800，两张")["draft"]
    assert result2["source"] == "local_model"
    assert result2["fallback_reason"] and "network down" in result2["fallback_reason"]
    invocations = audit.list_invocations()["invocations"]
    assert any(item["purpose"] == "ai_draft" and item["mode"] == "local" for item in invocations)

    # 多模态：图片识别 + 文字合并
    vision_settings = Settings(database_url="sqlite://", ai_vision_api_key="vk-test")
    fake_vision = FakeVision(
        payload={
            "recognized_text": "2月14日 福州到成都 MF1001",
            "route": "福州-成都",
            "date": "2027-02-14",
            "flight_no": "MF1001",
            "time_pref": "晚",
            "notes": "",
        }
    )
    assistant3 = AIAssistantService(
        vision_settings,
        parser=OrderParser(None),
        llm=None,
        vision=fake_vision,
        local_engine=local,
        audit=audit,
    )
    result3 = assistant3.draft(
        text="", image_b64="aGVsbG8=", image_media_type="image/png"
    )["draft"]
    assert result3["image_used"] is True
    assert result3["source"] == "cloud_vision"
    assert result3["spec"]["conditions"]["route"] == "福州-成都"
    assert result3["spec"]["conditions"]["date"] == "2027-02-14"
    assert result3["spec"]["conditions"]["flight_no"] == "MF1001"
    assert fake_vision.calls == 1
    assert any(
        item["purpose"] == "multimodal_intake" for item in audit.list_invocations()["invocations"]
    )

    # 视觉模型失败优雅降级并提示
    bad_vision = FakeVision(error=LLMError("vision boom"))
    assistant4 = AIAssistantService(
        vision_settings,
        parser=OrderParser(None),
        llm=None,
        vision=bad_vision,
        local_engine=local,
        audit=audit,
    )
    result4 = assistant4.draft(text="明天福州飞成都 预算800 两张", image_b64="aGVsbG8=")["draft"]
    assert result4["image_used"] is False
    assert "vision boom" in (result4["image_note"] or "")
    assert result4["source"] == "local_model"


def test_vision_defaults_to_deepseek_flash_and_reuses_deepseek_key():
    import httpx

    from app.services.llm_client import VisionClient

    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"recognized_text":"MF1001"}'}}]},
        )

    settings = Settings(
        deepseek_api_key="sk-deepseek-test",
        deepseek_base_url="http://testserver",
        ai_vision_base_url="http://testserver",
        ai_vision_api_key=None,
    )
    # 仅当 base_url 指向 DeepSeek 时才复用 DEEPSEEK_API_KEY
    settings_deepseek = Settings(
        deepseek_api_key="sk-deepseek-test",
        ai_vision_api_key=None,
    )
    assert settings_deepseek.ai_vision_model == "deepseek-flash"
    assert settings_deepseek.ai_vision_base_url == "https://api.deepseek.com"

    deepseek_settings = Settings(
        deepseek_api_key="sk-deepseek-test",
        ai_vision_base_url="https://api.deepseek.com",
        ai_vision_api_key=None,
        ai_vision_model="deepseek-flash",
    )
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://testserver")
    client = VisionClient(deepseek_settings, http)
    assert client.configured is True
    assert client.model == "deepseek-flash"
    data = client.extract_json("sys", "识别图片", "aGVsbG8=", "image/png")
    assert data["recognized_text"] == "MF1001"
    request = captured[0]
    assert request.url.path == "/chat/completions"
    assert request.headers["Authorization"] == "Bearer sk-deepseek-test"
    import json as _json

    body = _json.loads(request.content)
    assert body["model"] == "deepseek-flash"
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][1]["content"][1]["type"] == "image_url"

    # 独立的非 DeepSeek 视觉 Key 不会被 DeepSeek Key 误用
    other = VisionClient(settings, http)
    assert other.configured is False


def test_vision_client_parses_markdown_fenced_json():
    import httpx

    from app.services.llm_client import VisionClient

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '```json\n{"recognized_text": "福州-成都", "route": "福州-成都"}\n```'
                        }
                    }
                ]
            },
        )

    settings = Settings(
        deepseek_api_key="sk-deepseek-test",
        ai_vision_base_url="https://api.deepseek.com",
        ai_vision_api_key=None,
    )
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://testserver")
    client = VisionClient(settings, http)
    assert client.extract_json("sys", "识别", "aGVsbG8=")["route"] == "福州-成都"


def test_runtime_wires_deepseek_flash_vision_with_cloud_llm(session_factory):
    from sqlalchemy.orm import sessionmaker

    from app.runtime import build_runtime

    settings = Settings(
        database_url="sqlite://",
        deepseek_api_key="sk-deepseek-test",
        ai_vision_api_key=None,
        background_sweeper_enabled=False,
    )
    rt = build_runtime(session_factory, settings=settings, with_llm=True)
    assert rt.vision is not None
    assert rt.vision.model == "deepseek-flash"
    assert rt.vision.configured is True
    status = rt.assistant.status()
    assert status["vision_available"] is True
    assert status["vision_model"] == "deepseek-flash"
    assert status["vision_provider"] == "deepseek"
    # 测试/未启用云端时 with_llm=False 不装配视觉客户端，避免误触网络
    rt_off = build_runtime(session_factory, settings=settings, with_llm=False)
    assert rt_off.vision is None
    assert rt_off.assistant.status()["vision_available"] is False


def test_env_file_path_is_fixed_to_backend_directory():
    from pathlib import Path

    from app.config import Settings

    env_file = Path(str(Settings.model_config.get("env_file")))
    assert env_file.is_absolute()
    assert env_file.name == ".env"
    assert env_file.parent.name == "backend"


def test_cloud_client_sends_expected_request():
    import json
    import httpx

    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps({"summary": "ok"}, ensure_ascii=False)}}
                ]
            },
        )

    settings = Settings(deepseek_api_key="sk-test", deepseek_base_url="http://testserver")
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://testserver")
    client = DeepSeekClient(settings, http)
    assert client.chat_json("sys", "user") == {"summary": "ok"}
    assert client.model == settings.deepseek_model
    assert captured[0].url.path == "/chat/completions"
