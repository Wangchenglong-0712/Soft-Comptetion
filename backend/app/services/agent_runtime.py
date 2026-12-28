"""AI 智能体运行时：工具注册、规划-行动-观察循环、轨迹与护栏。

设计思想：
- 工作流不写死为 if/else 模板，而是声明「可用工具 + 目标 + 安全边界」；
- 云端 LLM 通过 OpenAI 兼容 function calling 自主决定调用哪些工具、调用几次；
- 每次工具调用都生成可审计步骤（参数摘要/耗时/结果摘要）；
- 修改类动作只允许通过 ``proposal`` 工具产出「待用户确认方案」，绝不自动落库/下单；
- 无云端模型或调用失败时回退到本地规划器（见 ``agent_local_planner``）。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.services.llm_client import LLMError, empty_usage, merge_usage

logger = logging.getLogger(__name__)

MAX_PROPOSALS_PER_RUN = 6


class AgentToolError(ValueError):
    """工具业务错误（会作为观察结果返回给模型/规划器，不中断整轮对话）。"""


def _clip(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else str(value if value is not None else "")
    text = " ".join(text.split())
    return text[:limit]


def _summarize_result(result: Any) -> str:
    if isinstance(result, dict):
        proposal = result.get("proposal")
        if isinstance(proposal, dict):
            return _clip("待确认方案：" + str(proposal.get("summary") or proposal.get("action")), 220)
        if result.get("needs_input"):
            questions = result.get("questions") or []
            if questions:
                return _clip("需要补充信息：" + "；".join(str(q) for q in questions[:3]), 220)
            return _clip("需要补充信息：" + str(result.get("reason") or ""), 220)
        for key in ("summary", "message", "reply", "error", "reason"):
            if result.get(key):
                return _clip(str(result[key]), 220)
        if result.get("orders") is not None:
            return f"返回 {len(result.get('orders') or [])} 条委托"
        compact = json.dumps(result, ensure_ascii=False, default=str)
        return _clip(compact, 200)
    if result is None:
        return ""
    return _clip(str(result), 200)


@dataclass
class AgentTool:
    """一个可被智能体调用的领域工具。

    ``kind``：
    - ``read``：只读查询（直接执行）；
    - ``proposal``：只生成待用户确认的方案，不产生副作用；
    - ``draft``：仅限受信任工作流（如飞书机器人）创建可撤销草稿的受控写工具。
    """

    name: str
    description: str
    parameters: dict
    handler: Callable[[dict], Any]
    kind: str = "read"

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass
class AgentRunState:
    """单轮智能体运行的可变状态：步骤轨迹、观察结果与待确认方案。"""

    steps: list[dict] = field(default_factory=list)
    observations: list[Any] = field(default_factory=list)
    proposals: list[dict] = field(default_factory=list)
    tool_calls: int = 0
    proposal_keys: set[str] = field(default_factory=set)
    # 云端多步工具循环累计的 token 用量（无云端/本地规划器时保持 0）
    usage: dict = field(default_factory=empty_usage)

    def observation_text(self) -> str:
        return json.dumps(self.observations, ensure_ascii=False, default=str)

    def add_proposal(self, proposal: dict) -> dict | None:
        """登记待确认方案；同一动作+载荷去重，超过单轮上限则丢弃。"""
        action = str(proposal.get("action") or "")
        if not action:
            return None
        canonical = json.dumps(
            {"action": action, "payload": proposal.get("payload") or {}},
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        if canonical in self.proposal_keys:
            return None
        if len(self.proposals) >= MAX_PROPOSALS_PER_RUN:
            return None
        self.proposal_keys.add(canonical)
        self.proposals.append(proposal)
        return proposal


class AgentEngine:
    """通用工具调用循环（规划 → 调用工具 → 观察 → 再规划/总结）。"""

    def __init__(
        self,
        *,
        max_steps: int = 6,
        max_tool_calls: int = 8,
        max_result_chars: int = 6000,
    ) -> None:
        self._max_steps = max(1, int(max_steps))
        self._max_tool_calls = max(1, int(max_tool_calls))
        self._max_result_chars = max(500, int(max_result_chars))

    @property
    def max_steps(self) -> int:
        return self._max_steps

    @property
    def max_tool_calls(self) -> int:
        return self._max_tool_calls

    def invoke_tool(
        self, tool: AgentTool, arguments: dict, state: AgentRunState
    ) -> tuple[bool, Any]:
        """执行一个工具，记录轨迹并收集观察结果与待确认方案。"""
        started = time.monotonic()
        args = arguments if isinstance(arguments, dict) else {}
        state.tool_calls += 1
        ok = True
        data: Any
        try:
            data = tool.handler(args)
        except AgentToolError as exc:
            ok, data = False, str(exc)
        except Exception as exc:  # noqa: BLE001  # 工具异常转为观察结果，不中断智能体循环
            logger.exception("智能体工具执行异常: %s", tool.name)
            ok, data = False, f"工具执行失败：{str(exc)[:160]}"
        latency_ms = int((time.monotonic() - started) * 1000)
        summary = _summarize_result(data) if ok else _clip(str(data), 220)
        step = {
            "step": len(state.steps) + 1,
            "type": "tool",
            "name": tool.name,
            "kind": tool.kind,
            "arguments": _clip(
                json.dumps(args, ensure_ascii=False, default=str), 300
            ),
            "status": "ok" if ok else "error",
            "latency_ms": latency_ms,
            "summary": summary,
        }
        state.steps.append(step)
        if ok:
            state.observations.append({"tool": tool.name, "data": data})
            if isinstance(data, dict) and isinstance(data.get("proposal"), dict):
                state.add_proposal(data["proposal"])
        else:
            state.observations.append({"tool": tool.name, "error": str(data)})
        return ok, data

    def record_final(self, state: AgentRunState, reply: str, *, note: str = "") -> None:
        state.steps.append(
            {
                "step": len(state.steps) + 1,
                "type": "final",
                "status": "ok",
                "summary": _clip(note or reply, 200),
            }
        )

    def run_cloud(
        self,
        *,
        llm,
        system_prompt: str,
        history: list[dict],
        user_text: str,
        tools: dict[str, AgentTool],
        state: AgentRunState,
        on_delta=None,
        on_delta_reset=None,
    ) -> dict:
        """运行云端 LLM 工具调用循环。失败抛出 ``LLMError`` 由上层降级。

        传入 on_delta 时启用真正的 LLM token 流式回调；若某轮流式输出了中间文本
        但最终决定调用工具，会通过 on_delta_reset 通知上游清空该段临时文本。
        """
        conversation: list[dict] = [{"role": "system", "content": system_prompt}]
        for item in history:
            role = item.get("role")
            content = item.get("content")
            if role in ("user", "assistant") and content:
                conversation.append({"role": role, "content": str(content)[:2000]})
        conversation.append({"role": "user", "content": user_text})
        schemas = [tool.schema() for tool in tools.values()]

        stream_kwargs = {"on_delta": on_delta} if callable(on_delta) else {}
        for _ in range(self._max_steps):
            response = llm.chat_with_tools(conversation, schemas, **stream_kwargs)
            state.usage = merge_usage(state.usage, response.get("usage"))
            content = str(response.get("content") or "").strip()
            calls = response.get("tool_calls") or []
            if calls and content and callable(on_delta_reset):
                on_delta_reset()
            if not calls:
                if not content:
                    raise LLMError("智能体模型返回空响应")
                self.record_final(state, content)
                return {
                    "reply": content,
                    "status": "completed",
                    "mode": "cloud",
                    "observations_text": state.observation_text(),
                }
            conversation.append(
                {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": [
                        {
                            "id": call["id"],
                            "type": "function",
                            "function": {
                                "name": call["name"],
                                "arguments": json.dumps(
                                    call.get("arguments") or {}, ensure_ascii=False
                                ),
                            },
                        }
                        for call in calls
                    ],
                }
            )
            for call in calls:
                name = str(call.get("name") or "")
                args = call.get("arguments") or {}
                tool = tools.get(name)
                if tool is None:
                    result: dict = {
                        "ok": False,
                        "error": f"工具不存在或不在当前工作流允许范围内: {name}",
                    }
                    state.steps.append(
                        {
                            "step": len(state.steps) + 1,
                            "type": "tool",
                            "name": name,
                            "kind": "denied",
                            "arguments": _clip(
                                json.dumps(args, ensure_ascii=False, default=str), 300
                            ),
                            "status": "denied",
                            "latency_ms": 0,
                            "summary": "工具不在当前工作流权限内，已拒绝",
                        }
                    )
                    state.observations.append({"tool": name, "error": result["error"]})
                elif state.tool_calls >= self._max_tool_calls:
                    result = {
                        "ok": False,
                        "error": "本轮工具调用次数已达上限，请基于已有信息总结并请用户确认",
                    }
                    state.steps.append(
                        {
                            "step": len(state.steps) + 1,
                            "type": "tool",
                            "name": name,
                            "kind": tool.kind,
                            "arguments": _clip(
                                json.dumps(args, ensure_ascii=False, default=str), 300
                            ),
                            "status": "limit",
                            "latency_ms": 0,
                            "summary": "达到单轮工具调用上限，已停止执行",
                        }
                    )
                else:
                    ok, data = self.invoke_tool(tool, args, state)
                    result = (
                        {"ok": True, "data": data} if ok else {"ok": False, "error": str(data)}
                    )
                conversation.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id") or name,
                        "name": name,
                        "content": json.dumps(result, ensure_ascii=False, default=str)[
                            : self._max_result_chars
                        ],
                    }
                )

        # 达到步骤上限：再给模型一次「不带工具」的收尾机会
        conversation.append(
            {
                "role": "user",
                "content": (
                    "已达到本轮步骤上限。请只基于以上工具结果给出简洁中文答复，不要再调用工具；"
                    "如仍有待确认方案，请明确提示用户确认。"
                ),
            }
        )
        try:
            final = llm.chat_with_tools(conversation, [], **stream_kwargs)
            state.usage = merge_usage(state.usage, final.get("usage"))
            content = str(final.get("content") or "").strip()
        except LLMError:
            content = ""
        if content:
            self.record_final(state, content, note="达到步骤上限后收尾总结")
            return {
                "reply": content,
                "status": "completed",
                "mode": "cloud",
                "observations_text": state.observation_text(),
            }
        return {
            "reply": "",
            "status": "completed",
            "mode": "cloud",
            "observations_text": state.observation_text(),
        }


__all__ = [
    "AgentEngine",
    "AgentRunState",
    "AgentTool",
    "AgentToolError",
    "MAX_PROPOSALS_PER_RUN",
]
