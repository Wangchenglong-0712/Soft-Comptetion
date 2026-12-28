"""AI 智能体编排服务：多轮会话记忆、云端/本地规划、待确认方案与审计。

工作流不是写死的固定脚本：每轮由工作流声明允许的工具集合，云端模型自主决定调用顺序；
无云端模型或调用失败时由本地规划器在同一套工具/权限/护栏下兜底。
所有修改类动作只产出待确认方案，必须由用户调用确认接口后才执行。
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from datetime import timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.api.serialize import order_out
from app.engines.state_machine import InvalidTransitionError
from app.enums import OrderCategory
from app.models import AgentRun, AgentSession, DelegationOrder
from app.services.agent_guardrails import sanitize_agent_reply
from app.services.agent_local_planner import VERSION as LOCAL_PLANNER_VERSION
from app.services.agent_local_planner import LocalAgentPlanner
from app.services.agent_runtime import AgentEngine, AgentRunState
from app.services.agent_tools import AgentOrderSpec, AgentToolDeps, build_agent_tools
from app.services.agent_workflows import (
    PUBLIC_WORKFLOW_IDS,
    WORKFLOWS,
    build_system_prompt,
    get_workflow,
    public_workflow_catalog,
)
from app.services.ai_policy import cloud_allowed_for
from app.services.clock import now_utc, shanghai_now, utc_to_local
from app.services.llm_client import LLMError
from app.services.local_ai import LocalAIEngine
from app.services.order_service import DuplicateActiveOrderError, OrderEditError
from app.services.order_validation import validate_flight_conditions
from app.services.reminder_assistant import ReminderAssistantError
from app.services.shared_delegation import ShareError, SharePermissionError

logger = logging.getLogger(__name__)

DISCLAIMER = "AI 只提供信息查询与待确认方案；修改类操作需你点击确认后才会生效，我不会代付或自动下单。"

TOOL_LABELS = {
    "list_orders": "查询委托列表",
    "get_order": "查看委托详情",
    "get_decision_card": "查看决策卡",
    "list_pending_cards": "待确认决策卡",
    "get_price_forecast": "预测蹲守时机",
    "get_wait_insight": "等待体检",
    "get_price_trend": "价格走势",
    "get_trip_reminder": "出行清单",
    "plan_trip": "行程规划",
    "get_preferences": "偏好记忆",
    "get_share_consensus": "搭子共识",
    "mediate_share_consensus": "AI 搭子协调",
    "search_my_history": "本地历史检索",
    "probe_fare_total": "AI 模拟下单核价",
    "parse_order_request": "解析委托草稿",
    "propose_create_order": "生成创建方案",
    "propose_order_update": "生成改单方案",
    "propose_activate_order": "生成开始盯守方案",
    "propose_cancel_order": "生成取消方案",
    "propose_apply_share_consensus": "生成共识改单方案",
    "propose_reminder_item": "清单补充建议",
    "create_order_draft": "创建委托草稿",
}


class AgentError(ValueError):
    """智能体业务错误（输入非法/功能关闭等）。"""


class AgentNotFoundError(LookupError):
    """会话/方案/资源不存在（或归属不符，避免枚举探测）。"""


class AgentConflictError(ValueError):
    """方案已处理/状态冲突/执行条件不满足。"""


def _new_id(prefix: str) -> str:
    return f"{prefix}{secrets.token_hex(8)}"


def _proposal_key(proposal: dict) -> str:
    return json.dumps(
        {"action": proposal.get("action"), "payload": proposal.get("payload") or {}},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )


def _audit_conditions(proposal: dict) -> dict:
    """待确认方案的关键条件快照（仅用于会话审计/反馈回流，不含原始输入）。"""
    payload = proposal.get("payload") if isinstance(proposal.get("payload"), dict) else {}
    spec = payload.get("spec") if isinstance(payload.get("spec"), dict) else {}
    conditions = spec.get("conditions") if isinstance(spec.get("conditions"), dict) else {}
    return dict(conditions)


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _iso_local(value) -> str | None:
    return utc_to_local(value).strftime("%Y-%m-%d %H:%M") if value else None


def _compact_steps(steps: list[dict]) -> list[dict]:
    compact = []
    for step in steps[:40]:
        item = {
            "step": step.get("step"),
            "type": step.get("type"),
            "status": step.get("status"),
        }
        if step.get("name"):
            item["name"] = step.get("name")
        if step.get("kind"):
            item["kind"] = step.get("kind")
        if step.get("summary"):
            item["summary"] = str(step.get("summary"))[:160]
        compact.append(item)
    return compact


class AgentService:
    def __init__(
        self,
        deps: AgentToolDeps,
        *,
        llm: Any = None,
        local_engine: LocalAIEngine | None = None,
        ws_notifier: Any = None,
        ai_policy=None,
        now_fn=None,
    ) -> None:
        self._deps = deps
        self._settings = deps.settings
        self._llm = llm
        self._local = local_engine or LocalAIEngine(enabled=deps.settings.local_ai_enabled)
        self._ws = ws_notifier
        self._ai_policy = ai_policy
        self._now_fn = now_fn or now_utc
        self._enabled = bool(deps.settings.ai_agent_enabled)
        self._engine = AgentEngine(
            max_steps=deps.settings.ai_agent_max_steps,
            max_tool_calls=deps.settings.ai_agent_max_tool_calls,
        )
        self._planner = LocalAgentPlanner(self._engine, local_engine=self._local)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _cloud_allowed(self, user_id: str | None) -> bool:
        return cloud_allowed_for(self._ai_policy, user_id)

    # ---------- 对外信息 ----------

    def capabilities(self) -> dict:
        return {
            "enabled": self._enabled,
            "mode": "cloud_llm" if self._llm is not None else "local_planner",
            "cloud_llm_available": self._llm is not None,
            "cloud_model": getattr(self._llm, "model", None) if self._llm is not None else None,
            "local_planner": LOCAL_PLANNER_VERSION,
            "max_steps": self._settings.ai_agent_max_steps,
            "max_tool_calls": self._settings.ai_agent_max_tool_calls,
            "workflows": public_workflow_catalog(),
            "tools": [{"name": name, "label": label} for name, label in TOOL_LABELS.items()],
            "safety": [
                "只读工具按当前用户隔离",
                "修改类动作只生成待确认方案，用户点击确认后才执行",
                "绝不代付/自动下单/自动确认决策卡",
                "金额与工具结果一致性护栏 + 全链路步骤审计",
            ],
            "disclaimer": DISCLAIMER,
        }

    # ---------- 会话与记忆 ----------

    @staticmethod
    def channel_session_id(channel_key: str, user_id: str) -> str:
        digest = hashlib.sha256(f"{channel_key}|{user_id}".encode("utf-8")).hexdigest()[:16]
        return f"bot-{digest}"

    @staticmethod
    def standup_session_id(user_id: str) -> str:
        """每日值守站会的稳定会话 ID（按用户隔离，保留多轮上下文与待确认方案）。"""
        digest = hashlib.sha256(f"standup|{user_id}".encode("utf-8")).hexdigest()[:16]
        return f"standup-{digest}"

    def ensure_session(
        self,
        user_id: str,
        session_id: str,
        *,
        workflow: str = "concierge",
        title: str = "每日值守站会",
        default_order_id: int | None = None,
    ) -> str:
        """创建或复用指定 ID 的会话（用于每日值守站会等固定入口），并补全默认委托上下文。"""
        if not self._enabled:
            raise AgentError("AI 智能体未启用")
        now = self._now_fn()
        with self._deps.session_factory.begin() as session:
            row = session.scalars(
                select(AgentSession).where(AgentSession.session_id == session_id)
            ).first()
            if row is not None:
                if row.user_id != user_id:
                    raise AgentNotFoundError("会话不存在或已失效")
                ctx = dict(row.context or {})
                if ctx.get("last_order_id") is None and default_order_id is not None:
                    ctx["last_order_id"] = int(default_order_id)
                    row.context = ctx
                    row.updated_at = now
                return session_id
            context: dict = {"pending_proposals": [], "recent_actions": []}
            if default_order_id is not None:
                context["last_order_id"] = int(default_order_id)
            session.add(
                AgentSession(
                    session_id=session_id,
                    user_id=user_id,
                    title=title[:40],
                    workflow=workflow,
                    channel="api",
                    status="active",
                    context=context,
                    turn_count=0,
                    created_at=now,
                    updated_at=now,
                )
            )
        return session_id

    def _profile_summary(self, user_id: str) -> str:
        try:
            profile = self._deps.preferences.get_profile(user_id)
        except Exception:  # noqa: BLE001
            return ""
        entries = profile.get("entries") or {}
        lines = []
        for key, value in list(entries.items())[:8]:
            if isinstance(value, dict):
                lines.append(f"- {value.get('label') or key}: {value.get('value')}（置信度{value.get('confidence')}）")
            else:
                lines.append(f"- {key}: {value}")
        return "\n".join(lines)

    def _history_for_session(self, session_id: str) -> list[dict]:
        turns = max(0, int(self._settings.ai_agent_history_turns))
        if not turns:
            return []
        with self._deps.session_factory() as session:
            rows = list(
                session.scalars(
                    select(AgentRun)
                    .where(AgentRun.session_id == session_id)
                    .order_by(AgentRun.id.desc())
                    .limit(turns)
                ).all()
            )
        history: list[dict] = []
        for row in reversed(rows):
            if row.input_text:
                history.append({"role": "user", "content": row.input_text[:600]})
            if row.reply:
                history.append({"role": "assistant", "content": row.reply[:1200]})
        return history

    # ---------- 主入口：运行一轮智能体 ----------

    def run(
        self,
        *,
        user_id: str,
        text: str,
        session_id: str | None = None,
        workflow: str | None = None,
        channel: str = "api",
        allow_cloud: bool = True,
        on_delta=None,
        on_delta_reset=None,
    ) -> dict:
        if not self._enabled:
            raise AgentError("AI 智能体未启用")
        clean = str(text or "").strip()
        if not clean:
            raise AgentError("请输入你的需求")
        max_chars = int(self._settings.ai_agent_max_text_chars)
        if len(clean) > max_chars:
            raise AgentError(f"输入过长，请控制在 {max_chars} 字以内")
        try:
            wf = get_workflow(workflow, channel=channel)
        except ValueError as exc:
            raise AgentError(str(exc)) from exc

        started = time.monotonic()
        now = self._now_fn()
        run_id = _new_id("run_")
        # 1) 加载或创建会话
        with self._deps.session_factory.begin() as session:
            row: AgentSession | None = None
            if session_id:
                row = session.scalars(
                    select(AgentSession).where(AgentSession.session_id == session_id)
                ).first()
                if row is not None and row.user_id != user_id:
                    raise AgentNotFoundError("会话不存在")
                if row is None and not (
                    (channel == "feishu" and session_id.startswith("bot-"))
                    or session_id.startswith("standup-")
                ):
                    raise AgentNotFoundError("会话不存在或已失效")
            if row is None:
                row = AgentSession(
                    session_id=session_id or _new_id("ags_"),
                    user_id=user_id,
                    title=clean[:40],
                    workflow=wf.id,
                    channel=channel,
                    status="active",
                    context={"pending_proposals": [], "recent_actions": []},
                    turn_count=0,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                session.flush()
            else:
                if workflow:
                    row.workflow = wf.id
                row.updated_at = now
            sess_id = row.session_id
            context = dict(row.context or {})
            pending = [dict(item) for item in (context.get("pending_proposals") or [])]
            if context.get("last_order_id") is not None:
                try:
                    context["last_order_id"] = int(context["last_order_id"])
                except (TypeError, ValueError):
                    context.pop("last_order_id", None)
        history = self._history_for_session(sess_id)

        # 2) 构建当前工作流可见工具与提示词
        all_tools = build_agent_tools(self._deps, user_id=user_id, channel=channel)
        tools = {
            name: all_tools[name] for name in wf.tool_names() if name in all_tools
        }
        state = AgentRunState()
        system_prompt = build_system_prompt(
            wf,
            profile_summary=self._profile_summary(user_id),
            memory_summary=str(context.get("long_term_summary") or ""),
            pending_proposals=pending,
            now=now,
        )

        # 3) 云端工具调用循环优先；失败/未配置走本地规划器兜底
        fallback_reason: str | None = None
        mode = "local"
        provider = "local"
        model = LOCAL_PLANNER_VERSION
        result: dict
        cloud_allowed = bool(allow_cloud) and self._cloud_allowed(user_id)
        cloud_attempted = self._llm is not None and cloud_allowed
        if self._llm is not None and not cloud_allowed:
            fallback_reason = (
                "用户已开启仅本地 AI，跳过云端调用"
                if not allow_cloud
                else "云端配额受限，跳过云端调用"
            )
        if cloud_attempted:
            try:
                result = self._engine.run_cloud(
                    llm=self._llm,
                    system_prompt=system_prompt,
                    history=history,
                    user_text=clean,
                    tools=tools,
                    state=state,
                    on_delta=on_delta,
                    on_delta_reset=on_delta_reset,
                )
                if not str(result.get("reply") or "").strip():
                    raise LLMError("智能体模型未返回有效答复")
                mode, provider, model = (
                    "cloud",
                    "deepseek",
                    getattr(self._llm, "model", self._settings.deepseek_model),
                )
            except LLMError as exc:
                fallback_reason = str(exc)[:240]
                logger.warning("智能体云端运行失败，降级本地规划器: %s", exc)
                if state.steps or state.tool_calls or state.proposals:
                    # 已发生工具调用/方案生成：不重跑本地规划器，避免重复写入或重复方案
                    result = {
                        "reply": "",
                        "status": "completed",
                        "mode": "cloud",
                        "observations_text": state.observation_text(),
                        "context_updates": {},
                        "needs_input": False,
                    }
                else:
                    state = AgentRunState()
                    try:
                        result = self._planner.run(
                            text=clean,
                            tools=tools,
                            state=state,
                            channel=channel,
                            workflow=wf.id,
                            last_order_id=context.get("last_order_id"),
                        )
                    except Exception as planner_exc:  # noqa: BLE001
                        logger.exception("本地智能体规划器失败")
                        result = {
                            "reply": f"智能体暂时不可用：{str(planner_exc)[:120]}",
                            "status": "error",
                            "mode": "local",
                            "observations_text": state.observation_text(),
                            "context_updates": {},
                        }
                mode, provider, model = "fallback", "local", LOCAL_PLANNER_VERSION
        else:
            try:
                result = self._planner.run(
                    text=clean,
                    tools=tools,
                    state=state,
                    channel=channel,
                    workflow=wf.id,
                    last_order_id=context.get("last_order_id"),
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("本地智能体规划器失败")
                fallback_reason = str(exc)[:200]
                result = {
                    "reply": f"智能体暂时不可用：{str(exc)[:120]}",
                    "status": "error",
                    "mode": "local",
                    "observations_text": state.observation_text(),
                    "context_updates": {},
                }

        # 4) 登记待确认方案（与已有 pending 去重，单会话有上限）
        run_proposals: list[dict] = []
        pending_by_key = {_proposal_key(item): item for item in pending if item.get("status") == "pending"}
        for raw in state.proposals:
            proposal = _json_safe(raw)
            if not proposal.get("action"):
                continue
            key = _proposal_key(proposal)
            existing = pending_by_key.get(key)
            if existing is not None:
                proposal = existing
            else:
                proposal.update(
                    {
                        "status": "pending",
                        "created_at": now.isoformat(),
                        "run_id": run_id,
                    }
                )
                pending.append(proposal)
                pending_by_key[key] = proposal
            if not any(item.get("proposal_id") == proposal.get("proposal_id") for item in run_proposals):
                run_proposals.append(proposal)
        max_pending = int(self._settings.ai_agent_max_pending_proposals)
        pending = [item for item in pending if item.get("status") == "pending"]
        if len(pending) > max_pending:
            pending = pending[-max_pending:]

        # 5) 组织答复 + 护栏（越权承诺/金额幻觉）+ 追溯上下文
        raw_reply = str(result.get("reply") or "").strip()
        if not raw_reply:
            if run_proposals:
                raw_reply = "已生成待确认方案：" + "；".join(
                    str(item.get("summary") or "") for item in run_proposals[:3]
                ) + "。请核对后点击确认；我不会代付或自动下单。"
            elif state.steps:
                raw_reply = (
                    "已完成查询："
                    + "；".join(
                        str(step.get("summary") or "")
                        for step in state.steps
                        if step.get("type") == "tool" and step.get("status") == "ok"
                    )[:300]
                    + "。"
                )
            else:
                raw_reply = "我暂时没拿到有效结果，请换个说法再试。"
        observations_text = str(result.get("observations_text") or state.observation_text())
        reply, guardrails = sanitize_agent_reply(
            raw_reply,
            observations_text=observations_text,
            user_text=clean,
            proposals=run_proposals,
            steps=state.steps,
        )
        if not guardrails["passed"] and state.steps:
            last_final = next(
                (step for step in reversed(state.steps) if step.get("type") == "final"), None
            )
            if last_final is not None:
                last_final["summary"] = ("[护栏替换] " + reply)[:200]
        status = (
            "proposed"
            if run_proposals
            else ("needs_input" if result.get("needs_input") else str(result.get("status") or "completed"))
        )
        if status not in ("completed", "proposed", "needs_input", "error"):
            status = "completed"
        # 澄清追问：从工具观察结果收集 questions（如缺航线/日期/数量），供前端展示为可补充项
        questions: list[str] = []
        for observation in state.observations:
            data = observation.get("data") if isinstance(observation, dict) else None
            if isinstance(data, dict):
                for question in data.get("questions") or []:
                    text = str(question).strip()
                    if text and text not in questions:
                        questions.append(text[:160])
        if result.get("questions"):
            for question in result.get("questions") or []:
                text = str(question).strip()
                if text and text not in questions:
                    questions.append(text[:160])
        clarification = {
            "needs_input": status == "needs_input",
            "questions": questions[:5],
        }

        # 上下文更新：last_order_id（从工具观察/方案载荷/本地规划器回传中推断）
        context_updates = dict(result.get("context_updates") or {})
        for observation in state.observations:
            data = observation.get("data") if isinstance(observation, dict) else None
            if isinstance(data, dict):
                if data.get("order_id") is not None:
                    try:
                        context_updates["last_order_id"] = int(data["order_id"])
                    except (TypeError, ValueError):
                        pass
                order_obj = data.get("order")
                if isinstance(order_obj, dict) and order_obj.get("id") is not None:
                    try:
                        context_updates["last_order_id"] = int(order_obj["id"])
                    except (TypeError, ValueError):
                        pass
        for proposal in run_proposals:
            payload = proposal.get("payload") or {}
            if payload.get("order_id") is not None:
                try:
                    context_updates["last_order_id"] = int(payload["order_id"])
                except (TypeError, ValueError):
                    pass

        # 6) 轨迹/来源/耗时与 AI 审计
        sources = []
        seen_tools: set[str] = set()
        for step in state.steps:
            if step.get("type") == "tool" and step.get("name") and step.get("name") not in seen_tools:
                seen_tools.add(step["name"])
                sources.append(
                    {
                        "type": "tool",
                        "name": step["name"],
                        "label": TOOL_LABELS.get(step["name"], step["name"]),
                        "status": step.get("status"),
                    }
                )
        plan = [f"workflow:{wf.id}"] + [
            f"tool:{step.get('name')}:{step.get('status')}"
            for step in state.steps
            if step.get("type") == "tool"
        ] + ["final"]
        latency_ms = int((time.monotonic() - started) * 1000)
        last_order_id = context_updates.get("last_order_id", context.get("last_order_id"))
        invocation_id = None
        if self._deps.audit is not None:
            invocation_id = self._deps.audit.record(
                purpose="agent_run",
                provider=provider,
                model=str(model),
                mode=mode,
                status="ok" if guardrails["passed"] and status != "error" else "fallback",
                latency_ms=latency_ms,
                user_id=user_id,
                order_id=int(last_order_id) if isinstance(last_order_id, int) else None,
                input_summary=clean,
                output_summary=reply,
                checks_passed=bool(guardrails["passed"]),
                detail={
                    "run_id": run_id,
                    "session_id": sess_id,
                    "workflow": wf.id,
                    "channel": channel,
                    "steps": _compact_steps(state.steps),
                    "proposals": [
                        {"action": item.get("action"), "summary": str(item.get("summary") or "")[:120]}
                        for item in run_proposals
                    ],
                    "guardrails": guardrails,
                    "fallback_reason": fallback_reason,
                },
                usage=getattr(state, "usage", None),
            )

        # 7) 持久化运行记录与会话上下文
        with self._deps.session_factory.begin() as session:
            sess_row = session.scalars(
                select(AgentSession).where(AgentSession.session_id == sess_id)
            ).first()
            if sess_row is not None:
                ctx = dict(sess_row.context or {})
                ctx["pending_proposals"] = pending
                if context_updates.get("last_order_id") is not None:
                    ctx["last_order_id"] = context_updates["last_order_id"]
                sess_row.context = ctx
                sess_row.workflow = wf.id
                sess_row.turn_count = int(sess_row.turn_count or 0) + 1
                sess_row.updated_at = now
                if not sess_row.title:
                    sess_row.title = clean[:40]
            run_row = AgentRun(
                run_id=run_id,
                session_id=sess_id,
                user_id=user_id,
                channel=channel,
                workflow=wf.id,
                input_text=clean[:1000],
                reply=reply[:4000],
                status=status,
                mode=mode,
                provider=provider,
                model=str(model),
                plan=plan,
                steps=_json_safe(state.steps),
                sources=sources,
                proposals=_json_safe(
                    [
                        {
                            "proposal_id": item.get("proposal_id"),
                            "action": item.get("action"),
                            "summary": item.get("summary"),
                            "status": item.get("status", "pending"),
                        }
                        for item in run_proposals
                    ]
                ),
                guardrails=guardrails,
                fallback_reason=fallback_reason,
                latency_ms=latency_ms,
                invocation_id=invocation_id,
                created_at=now,
            )
            session.add(run_row)
            session.flush()
            # 较早轮次本地压缩为长期摘要（不调用云端，不增加存储表）
            if sess_row is not None:
                recent_window = max(1, int(self._settings.ai_agent_history_turns or 6))
                all_runs = list(
                    session.scalars(
                        select(AgentRun)
                        .where(AgentRun.session_id == sess_id)
                        .order_by(AgentRun.id.asc())
                    ).all()
                )
                older = all_runs[:-recent_window] if len(all_runs) > recent_window else []
                if older:
                    lines = [
                        f"用户：{str(item.input_text or '')[:70]} → 助手：{str(item.reply or '')[:110]}"
                        for item in older[-8:]
                    ]
                    ctx = dict(sess_row.context or {})
                    ctx["long_term_summary"] = "；".join(lines)[:800]
                    sess_row.context = ctx

        return {
            "run_id": run_id,
            "session_id": sess_id,
            "workflow": wf.id,
            "workflow_title": wf.title,
            "reply": reply,
            "status": status,
            "mode": mode,
            "provider": provider,
            "model": str(model),
            "planned": cloud_attempted,
            "plan": plan,
            "steps": state.steps,
            "sources": sources,
            "proposals": run_proposals,
            "guardrails": guardrails,
            "clarification": clarification,
            "fallback_reason": fallback_reason,
            "latency_ms": latency_ms,
            "invocation_id": invocation_id,
            "disclaimer": DISCLAIMER,
        }

    # ---------- 方案确认 / 拒绝（human-in-the-loop） ----------

    def _load_owned_session(self, session, user_id: str, session_id: str) -> AgentSession:
        row = session.scalars(
            select(AgentSession).where(AgentSession.session_id == session_id)
        ).first()
        if row is None or row.user_id != user_id:
            raise AgentNotFoundError("会话不存在")
        return row

    def confirm_proposal(self, user_id: str, session_id: str, proposal_id: str) -> dict:
        if not self._enabled:
            raise AgentError("AI 智能体未启用")
        now = self._now_fn()
        proposal: dict
        with self._deps.session_factory.begin() as session:
            sess = self._load_owned_session(session, user_id, session_id)
            ctx = dict(sess.context or {})
            pending = [dict(item) for item in (ctx.get("pending_proposals") or [])]
            found = next(
                (item for item in pending if item.get("proposal_id") == proposal_id), None
            )
            if found is None:
                raise AgentNotFoundError("待确认方案不存在或已处理")
            if found.get("status") != "pending":
                raise AgentConflictError("该方案正在处理或已处理，请刷新后查看")
            found["status"] = "confirming"
            ctx["pending_proposals"] = pending
            sess.context = ctx
            sess.updated_at = now
            proposal = dict(found)

        action = str(proposal.get("action") or "")
        payload = dict(proposal.get("payload") or {})
        result_payload: dict = {}
        summary = ""
        try:
            if action == "create_order":
                spec_data = dict(payload.get("spec") or {})
                spec_obj = AgentOrderSpec.model_validate(spec_data)
                if spec_obj.category is not OrderCategory.FLIGHT:
                    raise AgentConflictError("目前仅支持机票委托")
                cond = validate_flight_conditions(
                    dict(spec_obj.conditions or {}), today=shanghai_now().date()
                )
                cond["live_only"] = "true"
                spec_obj.conditions = cond
                if spec_obj.valid_until is not None:
                    if spec_obj.valid_until.tzinfo is not None:
                        spec_obj.valid_until = spec_obj.valid_until.astimezone(
                            timezone.utc
                        ).replace(tzinfo=None)
                    if spec_obj.valid_until <= now_utc():
                        raise AgentConflictError("委托有效期已过，请重新生成方案")
                try:
                    order = self._deps.order_service.create_from_spec(spec_obj, user_id=user_id)
                except DuplicateActiveOrderError as exc:
                    raise AgentConflictError(str(exc)) from exc
                order = self._deps.order_service.activate(order.id)
                if self._ws is not None:
                    try:
                        self._ws.push_order_update(order)
                    except Exception:  # noqa: BLE001
                        logger.exception("推送智能体建单更新失败（忽略）")
                summary = f"已创建并开始盯守委托 #{order.id}：{order.target}"
                result_payload = {
                    "order": order_out(order),
                    "changes": {"created": True, "activated": True},
                }
            elif action == "update_order":
                order_id = int(payload.get("order_id") or 0)
                if order_id <= 0:
                    raise AgentConflictError("方案缺少委托单号")
                with self._deps.session_factory() as session:
                    order = session.get(DelegationOrder, order_id)
                    if order is None or order.user_id != user_id:
                        raise AgentNotFoundError(f"委托单不存在: #{order_id}")
                patch = dict(payload.get("patch") or {})
                if not patch:
                    raise AgentConflictError("方案没有可应用的修改")
                try:
                    order, changes = self._deps.order_service.update_order(
                        order_id,
                        patch,
                        text=str(payload.get("text") or "AI 智能体改单"),
                        parse_mode=str(payload.get("parse_mode") or "llm"),
                    )
                except OrderEditError as exc:
                    raise AgentConflictError(str(exc)) from exc
                if self._ws is not None:
                    try:
                        self._ws.push_order_update(order)
                    except Exception:  # noqa: BLE001
                        logger.exception("推送智能体改单更新失败（忽略）")
                summary = f"已更新委托 #{order.id}：{order.target}（{len(changes)} 项变更）"
                result_payload = {"order": order_out(order), "changes": changes}
            elif action == "cancel_order":
                order_id = int(payload.get("order_id") or 0)
                if order_id <= 0:
                    raise AgentConflictError("方案缺少委托单号")
                with self._deps.session_factory() as session:
                    order = session.get(DelegationOrder, order_id)
                    if order is None or order.user_id != user_id:
                        raise AgentNotFoundError(f"委托单不存在: #{order_id}")
                try:
                    order = self._deps.order_service.cancel(order_id)
                except InvalidTransitionError as exc:
                    raise AgentConflictError(str(exc)) from exc
                if self._ws is not None:
                    try:
                        self._ws.push_order_update(order)
                    except Exception:  # noqa: BLE001
                        logger.exception("推送智能体取消委托更新失败（忽略）")
                summary = f"已取消委托 #{order.id}：{order.target}"
                result_payload = {"order": order_out(order), "cancelled": True}
            elif action == "activate_order":
                order_id = int(payload.get("order_id") or 0)
                if order_id <= 0:
                    raise AgentConflictError("方案缺少委托单号")
                with self._deps.session_factory() as session:
                    order = session.get(DelegationOrder, order_id)
                    if order is None or order.user_id != user_id:
                        raise AgentNotFoundError(f"委托单不存在: #{order_id}")
                try:
                    order = self._deps.order_service.activate(order_id)
                except InvalidTransitionError as exc:
                    raise AgentConflictError(str(exc)) from exc
                if self._ws is not None:
                    try:
                        self._ws.push_order_update(order)
                    except Exception:  # noqa: BLE001
                        logger.exception("推送智能体开始盯守更新失败（忽略）")
                summary = f"已开始盯守委托 #{order.id}：{order.target}"
                result_payload = {"order": order_out(order), "activated": True}
            elif action == "apply_share_consensus":
                order_id = int(payload.get("order_id") or 0)
                if order_id <= 0:
                    raise AgentConflictError("方案缺少委托单号")
                with self._deps.session_factory() as session:
                    order = session.get(DelegationOrder, order_id)
                    if order is None or order.user_id != user_id:
                        raise AgentNotFoundError(f"委托单不存在: #{order_id}")
                try:
                    applied = self._deps.shared_delegation.apply_consensus(order_id, user_id)
                except (SharePermissionError, PermissionError) as exc:
                    raise AgentConflictError(str(exc)) from exc
                except ShareError as exc:
                    raise AgentConflictError(str(exc)) from exc
                except LookupError as exc:
                    raise AgentNotFoundError(str(exc)) from exc
                with self._deps.session_factory() as session:
                    order = session.get(DelegationOrder, order_id)
                    if order is None:
                        raise AgentNotFoundError(f"委托单不存在: #{order_id}")
                    order_snapshot = order_out(order)
                    order_for_push = order
                changes = applied.get("changes") or {}
                if self._ws is not None:
                    try:
                        self._ws.push_order_update(order_for_push)
                    except Exception:  # noqa: BLE001
                        logger.exception("推送智能体共识改单更新失败（忽略）")
                summary = f"已按搭子共识更新委托 #{order_id}（{len(changes)} 项变更）"
                result_payload = {
                    "order": order_snapshot,
                    "changes": changes,
                    "share": applied.get("share"),
                }
            elif action == "add_reminder_item":
                order_id = int(payload.get("order_id") or 0)
                title = str(payload.get("title") or "").strip()
                note = str(payload.get("note") or "").strip()
                with self._deps.session_factory() as session:
                    order = session.get(DelegationOrder, order_id)
                    if order is None or order.user_id != user_id:
                        raise AgentNotFoundError(f"委托单不存在: #{order_id}")
                try:
                    reminder = self._deps.reminder_assistant.add_item(order_id, title, note)
                except ReminderAssistantError as exc:
                    raise AgentConflictError(str(exc)) from exc
                except LookupError as exc:
                    raise AgentNotFoundError(str(exc)) from exc
                summary = f"已把「{title}」加入委托 #{order_id} 的出行清单"
                result_payload = {
                    "order_id": order_id,
                    "reminder": {
                        "total": reminder.get("total"),
                        "done": reminder.get("done"),
                        "remaining": reminder.get("remaining"),
                    },
                }
            else:
                raise AgentConflictError(f"不支持的方案动作: {action}")
        except Exception as exc:
            # 执行失败：标记失败并记录原因，会话仍可继续
            try:
                with self._deps.session_factory.begin() as session:
                    sess = session.scalars(
                        select(AgentSession).where(AgentSession.session_id == session_id)
                    ).first()
                    if sess is not None:
                        ctx = dict(sess.context or {})
                        pending = [dict(item) for item in (ctx.get("pending_proposals") or [])]
                        for item in pending:
                            if item.get("proposal_id") == proposal_id:
                                item["status"] = "failed"
                                item["error"] = str(exc)[:200]
                        ctx["pending_proposals"] = pending
                        recent = list(ctx.get("recent_actions") or [])
                        recent.append(
                            {
                                "proposal_id": proposal_id,
                                "action": action,
                                "status": "failed",
                                "summary": str(proposal.get("summary") or ""),
                                "conditions": _audit_conditions(proposal),
                                "error": str(exc)[:200],
                                "at": now.isoformat(),
                            }
                        )
                        ctx["recent_actions"] = recent[-10:]
                        sess.context = ctx
                        sess.updated_at = now
            except Exception:  # noqa: BLE001
                logger.exception("回写方案失败状态异常（忽略）")
            raise

        # 执行成功：更新会话上下文、标记 AI 采纳
        with self._deps.session_factory.begin() as session:
            sess = session.scalars(
                select(AgentSession).where(AgentSession.session_id == session_id)
            ).first()
            assert sess is not None
            ctx = dict(sess.context or {})
            pending = [
                item
                for item in (ctx.get("pending_proposals") or [])
                if item.get("proposal_id") != proposal_id
            ]
            ctx["pending_proposals"] = pending
            recent = list(ctx.get("recent_actions") or [])
            recent.append(
                {
                    "proposal_id": proposal_id,
                    "action": action,
                    "status": "confirmed",
                    "summary": summary,
                    "conditions": _audit_conditions(proposal),
                    "at": now.isoformat(),
                }
            )
            ctx["recent_actions"] = recent[-10:]
            if result_payload.get("order", {}).get("id") is not None:
                ctx["last_order_id"] = result_payload["order"]["id"]
            elif action == "add_reminder_item":
                ctx["last_order_id"] = int(payload.get("order_id") or 0) or ctx.get("last_order_id")
            sess.context = ctx
            sess.updated_at = now
        if self._deps.audit is not None:
            run_id = proposal.get("run_id")
            invocation_id = None
            if run_id:
                with self._deps.session_factory() as session:
                    run_row = session.scalars(
                        select(AgentRun).where(AgentRun.run_id == run_id)
                    ).first()
                    invocation_id = run_row.invocation_id if run_row else None
            self._deps.audit.mark_adopted(invocation_id)
        confirmed = {
            **proposal,
            "status": "confirmed",
            "confirmed_at": now.isoformat(),
        }
        return {
            "proposal": confirmed,
            "result": result_payload,
            "summary": summary,
            "session_id": session_id,
        }

    def reject_proposal(self, user_id: str, session_id: str, proposal_id: str) -> dict:
        if not self._enabled:
            raise AgentError("AI 智能体未启用")
        now = self._now_fn()
        with self._deps.session_factory.begin() as session:
            sess = self._load_owned_session(session, user_id, session_id)
            ctx = dict(sess.context or {})
            pending = [dict(item) for item in (ctx.get("pending_proposals") or [])]
            found = next(
                (item for item in pending if item.get("proposal_id") == proposal_id), None
            )
            if found is None:
                raise AgentNotFoundError("待确认方案不存在或已处理")
            if found.get("status") != "pending":
                raise AgentConflictError("该方案正在处理或已处理")
            pending = [item for item in pending if item.get("proposal_id") != proposal_id]
            ctx["pending_proposals"] = pending
            recent = list(ctx.get("recent_actions") or [])
            recent.append(
                {
                    "proposal_id": proposal_id,
                    "action": found.get("action"),
                    "status": "rejected",
                    "summary": found.get("summary"),
                    "conditions": _audit_conditions(found),
                    "at": now.isoformat(),
                }
            )
            ctx["recent_actions"] = recent[-10:]
            sess.context = ctx
            sess.updated_at = now
        return {
            "proposal": {**found, "status": "rejected"},
            "summary": "已忽略该方案，不会执行任何修改",
        }

    # ---------- 会话查询（透明可审计） ----------

    @staticmethod
    def _session_out(sess: AgentSession) -> dict:
        ctx = sess.context or {}
        return {
            "session_id": sess.session_id,
            "title": sess.title,
            "workflow": sess.workflow,
            "channel": sess.channel,
            "status": sess.status,
            "turn_count": sess.turn_count,
            "pending_proposals": [
                item for item in (ctx.get("pending_proposals") or []) if item.get("status") == "pending"
            ],
            "recent_actions": list(ctx.get("recent_actions") or [])[-10:],
            "last_order_id": ctx.get("last_order_id"),
            "created_at_local": _iso_local(sess.created_at),
            "updated_at_local": _iso_local(sess.updated_at),
        }

    @staticmethod
    def _run_out(row: AgentRun) -> dict:
        return {
            "run_id": row.run_id,
            "session_id": row.session_id,
            "workflow": row.workflow,
            "channel": row.channel,
            "input_text": row.input_text,
            "reply": row.reply,
            "status": row.status,
            "mode": row.mode,
            "provider": row.provider,
            "model": row.model,
            "plan": row.plan or [],
            "steps": row.steps or [],
            "sources": row.sources or [],
            "proposals": row.proposals or [],
            "guardrails": row.guardrails or {},
            "fallback_reason": row.fallback_reason,
            "latency_ms": row.latency_ms,
            "invocation_id": row.invocation_id,
            "created_at_local": _iso_local(row.created_at),
        }

    def list_sessions(self, user_id: str, limit: int = 20) -> dict:
        bounded = max(1, min(int(limit), 50))
        with self._deps.session_factory() as session:
            rows = list(
                session.scalars(
                    select(AgentSession)
                    .where(AgentSession.user_id == user_id, AgentSession.status == "active")
                    .order_by(AgentSession.updated_at.desc(), AgentSession.id.desc())
                    .limit(bounded)
                ).all()
            )
            sessions = []
            for row in rows:
                item = self._session_out(row)
                item.pop("pending_proposals", None)
                item.pop("recent_actions", None)
                sessions.append(item)
        return {"sessions": sessions}

    def get_session(self, user_id: str, session_id: str, limit: int = 30) -> dict:
        bounded = max(1, min(int(limit), 100))
        with self._deps.session_factory() as session:
            sess = self._load_owned_session(session, user_id, session_id)
            session_out = self._session_out(sess)
            rows = list(
                session.scalars(
                    select(AgentRun)
                    .where(AgentRun.session_id == session_id)
                    .order_by(AgentRun.id.desc())
                    .limit(bounded)
                ).all()
            )
            runs = [self._run_out(row) for row in reversed(rows)]
        return {"session": session_out, "runs": runs, "disclaimer": DISCLAIMER}

    # ---------- AI 运营统计（管理端 AI 运营面板） ----------

    def ops_stats(self) -> dict:
        """智能体运行统计：会话/运行/模式/工作流/工具使用/护栏/待确认方案（只读聚合）。"""
        with self._deps.session_factory() as session:
            sessions = list(session.scalars(select(AgentSession)).all())
            runs = list(session.scalars(select(AgentRun)).all())
        by_mode: dict[str, int] = {}
        by_status: dict[str, int] = {}
        by_workflow: dict[str, int] = {}
        tool_usage: dict[str, int] = {}
        guardrail_blocked = 0
        proposals_total = 0
        runs_with_proposals = 0
        latencies: list[int] = []
        for run in runs:
            by_mode[run.mode] = by_mode.get(run.mode, 0) + 1
            by_status[run.status] = by_status.get(run.status, 0) + 1
            by_workflow[run.workflow] = by_workflow.get(run.workflow, 0) + 1
            latencies.append(max(0, int(run.latency_ms or 0)))
            if isinstance(run.guardrails, dict) and run.guardrails.get("passed") is False:
                guardrail_blocked += 1
            proposals = run.proposals if isinstance(run.proposals, list) else []
            if proposals:
                runs_with_proposals += 1
                proposals_total += len(proposals)
            for step in run.steps if isinstance(run.steps, list) else []:
                if isinstance(step, dict) and step.get("type") == "tool" and step.get("name"):
                    name = str(step["name"])
                    tool_usage[name] = tool_usage.get(name, 0) + 1
        pending_proposals = 0
        active_sessions = 0
        proposal_outcomes: dict[str, int] = {"confirmed": 0, "rejected": 0, "failed": 0}
        for sess in sessions:
            if sess.status == "active":
                active_sessions += 1
            ctx = sess.context if isinstance(sess.context, dict) else {}
            for item in ctx.get("pending_proposals") or []:
                if isinstance(item, dict) and item.get("status") == "pending":
                    pending_proposals += 1
            for action in ctx.get("recent_actions") or []:
                if not isinstance(action, dict):
                    continue
                status = str(action.get("status") or "")
                if status in proposal_outcomes:
                    proposal_outcomes[status] += 1
        outcome_total = sum(proposal_outcomes.values())
        sorted_tools = sorted(tool_usage.items(), key=lambda item: (-item[1], item[0]))
        top_tools = [
            {"name": name, "label": TOOL_LABELS.get(name, name), "count": count}
            for name, count in sorted_tools[:8]
        ]
        sorted_latencies = sorted(latencies)
        total_runs = len(runs)
        return {
            "total_sessions": len(sessions),
            "active_sessions": active_sessions,
            "total_runs": total_runs,
            "by_mode": by_mode,
            "by_status": by_status,
            "by_workflow": by_workflow,
            "guardrail_blocked": guardrail_blocked,
            "guardrail_blocked_rate": round(guardrail_blocked / total_runs, 4) if total_runs else 0.0,
            "proposals_total": proposals_total,
            "runs_with_proposals": runs_with_proposals,
            "pending_proposals": pending_proposals,
            "proposal_feedback": {
                **proposal_outcomes,
                "decided_total": outcome_total,
                "confirmation_rate": round(proposal_outcomes["confirmed"] / outcome_total, 4)
                if outcome_total
                else 0.0,
                "rejection_rate": round(proposal_outcomes["rejected"] / outcome_total, 4)
                if outcome_total
                else 0.0,
                "note": "真实用户对 AI 待确认方案的确认/拒绝/失败统计，用于回流校准评测集",
            },
            "clarification_runs": int(by_status.get("needs_input", 0)),
            "tool_usage": tool_usage,
            "top_tools": top_tools,
            "latency_ms": {
                "avg": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
                "p95": int(sorted_latencies[max(0, int(round(0.95 * len(sorted_latencies))) - 1)])
                if sorted_latencies
                else 0,
                "max": max(latencies) if latencies else 0,
            },
        }

    def delete_session(self, user_id: str, session_id: str) -> dict:
        now = self._now_fn()
        with self._deps.session_factory.begin() as session:
            sess = self._load_owned_session(session, user_id, session_id)
            sess.status = "closed"
            sess.updated_at = now
        return {"session_id": session_id, "status": "closed"}

    def workflow_ids(self) -> tuple[str, ...]:
        return PUBLIC_WORKFLOW_IDS

    def workflow_catalog(self) -> dict:
        return {
            "workflows": [
                {
                    "id": key,
                    "title": spec.title,
                    "description": spec.description,
                    "tools": list(spec.tools),
                }
                for key, spec in WORKFLOWS.items()
                if key in PUBLIC_WORKFLOW_IDS
            ],
            "public_ids": list(PUBLIC_WORKFLOW_IDS),
        }


__all__ = [
    "AgentConflictError",
    "AgentError",
    "AgentNotFoundError",
    "AgentService",
    "DISCLAIMER",
    "TOOL_LABELS",
]
