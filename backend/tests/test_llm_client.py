"""DeepSeek 客户端测试：httpx.MockTransport 模拟，绝不触网。"""

import json

import httpx
import pytest

from app.config import Settings
from app.services.llm_client import (
    DeepSeekClient,
    LLMError,
    VisionClient,
    chat_json_with_usage,
    empty_usage,
    extract_json_with_usage,
    merge_usage,
    normalize_usage,
)


def make_client(handler) -> tuple[DeepSeekClient, list[httpx.Request]]:
    captured: list[httpx.Request] = []
    settings = Settings(deepseek_api_key="sk-test", deepseek_base_url="http://testserver")

    def wrapped(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return handler(request)

    http = httpx.Client(transport=httpx.MockTransport(wrapped), base_url="http://testserver")
    return DeepSeekClient(settings, http), captured


def test_parse_json_success_and_request_shape():
    payload = {"target": "梵高光影艺术展", "quantity": 2}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(payload)}}]}
        )

    client, captured = make_client(handler)
    assert client.parse_json("你是解析器", "用户：帮我蹲票") == payload

    request = captured[0]
    assert request.url.path == "/chat/completions"
    assert request.headers["Authorization"] == "Bearer sk-test"
    body = json.loads(request.content)
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["content"] == "你是解析器"


def test_http_error_raises_llm_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "bad key"})

    client, _ = make_client(handler)
    with pytest.raises(LLMError):
        client.parse_json("sys", "user")


def test_malformed_content_raises_llm_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "不是JSON"}}]})

    client, _ = make_client(handler)
    with pytest.raises(LLMError):
        client.parse_json("sys", "user")


def test_missing_choices_raises_llm_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    client, _ = make_client(handler)
    with pytest.raises(LLMError):
        client.parse_json("sys", "user")


def test_chat_with_tools_streams_sse_deltas_and_accumulates_tool_calls():
    sse_lines = [
        'data: {"choices":[{"delta":{"content":"正在"}}]}',
        'data: {"choices":[{"delta":{"content":"查询"}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","function":{"name":"get_order","arguments":"{\\"order_id\\":"}}]}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":" 7}"}}]},"finish_reason":"tool_calls"}]}',
        "data: [DONE]",
    ]
    sse = "\n\n".join(sse_lines) + "\n\n"
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            content=sse.encode("utf-8"),
        )

    client, _ = make_client(handler)
    parts: list[str] = []
    result = client.chat_with_tools(
        [{"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "get_order"}}],
        on_delta=parts.append,
    )
    assert parts == ["正在", "查询"]
    assert result["content"] == "正在查询"
    assert result["tool_calls"] == [
        {"id": "call_1", "name": "get_order", "arguments": {"order_id": 7}}
    ]
    assert result["finish_reason"] == "tool_calls"
    body = json.loads(captured[0].content)
    assert body["stream"] is True
    # 请求带 include_usage 以获取流式 token 用量；服务端未返回 usage 时保持 0，不编造
    assert body["stream_options"] == {"include_usage": True}
    assert result["usage"] == empty_usage()


def test_normalize_and_merge_usage_handles_aliases_and_invalid_values():
    assert normalize_usage(None) == empty_usage()
    assert normalize_usage({"prompt_tokens": "12", "completion_tokens": 3}) == {
        "prompt_tokens": 12,
        "completion_tokens": 3,
        "total_tokens": 15,
    }
    assert normalize_usage({"input_tokens": 5, "output_tokens": 4, "total_tokens": 9}) == {
        "prompt_tokens": 5,
        "completion_tokens": 4,
        "total_tokens": 9,
    }
    assert normalize_usage({"prompt_tokens": -2, "completion_tokens": "bad"}) == empty_usage()
    merged = merge_usage({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}, {"prompt_tokens": 3, "completion_tokens": 2})
    assert merged == {"prompt_tokens": 13, "completion_tokens": 7, "total_tokens": 20}


def test_chat_json_with_usage_and_vision_extract_json_with_usage():
    usage_payload = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"ok": True})}}],
                "usage": usage_payload,
            },
        )

    client, _ = make_client(handler)
    data, usage = client.chat_json_with_usage("sys", "user")
    assert data == {"ok": True}
    assert usage == usage_payload
    # 向后兼容：chat_json 仍只返回解析后的 JSON
    assert client.chat_json("sys", "user") == {"ok": True}

    settings = Settings(
        ai_vision_api_key="sk-vision", ai_vision_base_url="http://testserver"
    )
    captured: list[httpx.Request] = []

    def vision_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "```json\n{\"recognized_text\": \"ok\"}\n```"}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 6, "total_tokens": 36},
            },
        )

    vision_http = httpx.Client(
        transport=httpx.MockTransport(vision_handler), base_url="http://testserver"
    )
    vision = VisionClient(settings, vision_http)
    vision_data, vision_usage = vision.extract_json_with_usage("sys", "user", "aGVsbG8=", "image/png")
    assert vision_data == {"recognized_text": "ok"}
    assert vision_usage == {"prompt_tokens": 30, "completion_tokens": 6, "total_tokens": 36}
    assert logged_payload(vision_http, captured) is not None
    assert vision.extract_json("sys", "user", "aGVsbG8=") == {"recognized_text": "ok"}


def logged_payload(_http, captured):
    assert captured and captured[0].url.path == "/chat/completions"
    return json.loads(captured[0].content)


def test_stream_usage_chunk_is_captured():
    sse_lines = [
        'data: {"choices":[{"delta":{"content":"好"}}]}',
        'data: {"choices":[],"usage":{"prompt_tokens":20,"completion_tokens":5,"total_tokens":25}}',
        "data: [DONE]",
    ]
    sse = "\n\n".join(sse_lines) + "\n\n"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            content=sse.encode("utf-8"),
        )

    client, _ = make_client(handler)
    parts: list[str] = []
    result = client.chat_with_tools(
        [{"role": "user", "content": "hi"}], None, on_delta=parts.append
    )
    assert parts == ["好"]
    assert result["usage"] == {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}


def test_usage_helpers_tolerate_legacy_test_stubs():
    class ParseOnly:
        def parse_json(self, system_prompt, user_prompt):
            return {"category": "flight"}

    class ChatOnly:
        def chat_json(self, system_prompt, user_prompt):
            return {"headline": "ok"}

    class VisionStub:
        def extract_json(self, system_prompt, user_prompt, image_b64, media_type="image/png"):
            return {"recognized_text": "stub"}

    assert chat_json_with_usage(ParseOnly(), "s", "u") == ({"category": "flight"}, empty_usage())
    assert chat_json_with_usage(ChatOnly(), "s", "u") == ({"headline": "ok"}, empty_usage())
    assert extract_json_with_usage(VisionStub(), "s", "u", "aGVsbG8=") == (
        {"recognized_text": "stub"},
        empty_usage(),
    )
