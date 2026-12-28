"""DeepSeek 客户端测试：httpx.MockTransport 模拟，绝不触网。"""

import json

import httpx
import pytest

from app.config import Settings
from app.services.llm_client import DeepSeekClient, LLMError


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
    assert json.loads(captured[0].content)["stream"] is True
