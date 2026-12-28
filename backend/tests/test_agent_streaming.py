"""智能体流式输出（SSE）与澄清追问测试（零网络）。"""

from __future__ import annotations

import json

from test_shared_delegation import _register


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for frame in text.split("\n\n"):
        if not frame.strip():
            continue
        event = "message"
        data_lines = []
        for line in frame.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((event, json.loads("\n".join(data_lines))))
    return events


def test_agent_stream_emits_status_steps_meta_deltas_and_done(user_client):
    _reg, headers = _register(user_client)
    res = user_client.post(
        "/api/agent/run/stream", json={"text": "我的委托"}, headers=headers
    )
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(res.text)
    names = [event for event, _ in events]
    assert names[0] == "status"
    assert "step" in names
    assert "meta" in names
    assert "delta" in names
    assert names[-1] == "done"
    deltas = "".join(data["text"] for event, data in events if event == "delta")
    done = events[-1][1]
    assert deltas == done["reply"]
    assert done["session_id"]
    assert done["mode"] in ("local", "cloud", "fallback")
    meta = next(data for event, data in events if event == "meta")
    assert "reply" not in meta
    assert meta["session_id"] == done["session_id"]
    steps = [data["step"] for event, data in events if event == "step"]
    assert any(step.get("name") == "list_orders" for step in steps)
    # 跟踪上下文：同一会话第二轮可复用 session_id
    res2 = user_client.post(
        "/api/agent/run/stream",
        json={"text": "预测一下时机", "session_id": done["session_id"]},
        headers=headers,
    )
    assert res2.status_code == 200
    done2 = _parse_sse(res2.text)[-1][1]
    assert done2["session_id"] == done["session_id"]


def test_agent_stream_forwards_real_llm_token_deltas(user_client, runtime):
    class StreamLLM:
        model = "fake-stream-llm"

        def chat_with_tools(self, messages, tools=None, temperature=0.1, on_delta=None):
            assert callable(on_delta)
            for part in ("你好", "，我是", "望航"):
                on_delta(part)
            return {
                "content": "你好，我是望航",
                "tool_calls": [],
                "finish_reason": "stop",
            }

    runtime.agent._llm = StreamLLM()  # noqa: SLF001
    _reg, headers = _register(user_client)
    res = user_client.post(
        "/api/agent/run/stream", json={"text": "你好"}, headers=headers
    )
    assert res.status_code == 200, res.text
    events = _parse_sse(res.text)
    delta_events = [data["text"] for event, data in events if event == "delta"]
    assert delta_events == ["你好", "，我是", "望航"]
    assert "".join(delta_events) == events[-1][1]["reply"]
    assert events[-1][1]["mode"] == "cloud"
    assert "delta_reset" not in [event for event, _ in events]


def test_agent_stream_requires_auth_and_reports_errors_as_sse(user_client):
    assert user_client.post("/api/agent/run/stream", json={"text": "我的委托"}).status_code == 401
    _reg, headers = _register(user_client)
    res = user_client.post(
        "/api/agent/run/stream",
        json={"text": "我的委托", "session_id": "ags_not_exist"},
        headers=headers,
    )
    assert res.status_code == 200
    events = _parse_sse(res.text)
    assert events[0][0] == "status"
    assert events[-1][0] == "error"
    assert events[-1][1]["status"] == 404


def test_agent_clarification_questions_surface_for_incomplete_request(user_client):
    _reg, headers = _register(user_client)
    res = user_client.post(
        "/api/agent/run", json={"text": "帮我蹲机票"}, headers=headers
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "needs_input"
    clarification = body["clarification"]
    assert clarification["needs_input"] is True
    assert clarification["questions"], "缺失航线/日期时应返回追问清单"
    assert "还需要补充" in body["reply"] or "补充" in body["reply"]
    # 正常查询不应带追问
    ok = user_client.post("/api/agent/run", json={"text": "我的委托"}, headers=headers).json()
    assert ok["status"] == "completed"
    assert ok["clarification"] == {"needs_input": False, "questions": []}
