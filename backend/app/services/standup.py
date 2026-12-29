"""每日「AI 值守站会」：把每日守候简报升级为可对话的站会。

- 站会首页聚合：今日简报、AI 值守回合日志、待确认策略建议、待采纳偏好观察、待确认方案；
- 用户可以直接回复站会（如「把预算改成 900」「为什么还没蹲到」），走同一套智能体工具与
  待确认方案（修改类动作必须用户点击确认后生效）；
- 复用稳定会话 ID（standup-<hash(user_id)>），保留上下文与待确认方案；零新增表。
"""

from __future__ import annotations

import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.enums import OrderStatus
from app.models import DelegationOrder
from app.services.clock import now_utc, utc_to_local

logger = logging.getLogger(__name__)

DISCLAIMER = (
    "AI 值守站会只基于你的委托、简报与本地记录给出建议；改单/取消等修改类动作只生成待确认方案，"
    "需你本人点击确认后才生效；AI 不代付、不自动下单"
)

_ACTIVE = (
    OrderStatus.DRAFT,
    OrderStatus.WATCHING,
    OrderStatus.TRIGGERED,
    OrderStatus.EXECUTING,
    OrderStatus.AWAITING_PAYMENT,
)

_BUDGET_LOOSE_RE = re.compile(r"(?:预算|价格)[^0-9]{0,8}(\d{2,7})")


class StandupService:
    def __init__(
        self,
        session_factory: sessionmaker,
        settings: Settings,
        *,
        daily_brief,
        agent,
        watch_strategy=None,
        preferences=None,
        ai_watch=None,
        auto_actions=None,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._daily_brief = daily_brief
        self._agent = agent
        self._watch_strategy = watch_strategy
        self._preferences = preferences
        self._ai_watch = ai_watch
        self._auto_actions = auto_actions
        self._now_fn = now_fn or now_utc

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._settings, "ai_agent_enabled", True))

    def _active_order_ids(self, user_id: str) -> list[int]:
        with self._session_factory() as session:
            return list(
                session.scalars(
                    select(DelegationOrder.id)
                    .where(
                        DelegationOrder.user_id == user_id,
                        DelegationOrder.status.in_(_ACTIVE),
                    )
                    .order_by(DelegationOrder.id.desc())
                    .limit(10)
                ).all()
            )

    def ensure_session(self, user_id: str) -> str:
        active_ids = self._active_order_ids(user_id)
        default_order_id = active_ids[0] if len(active_ids) == 1 else (
            active_ids[0] if active_ids else None
        )
        return self._agent.ensure_session(
            user_id,
            self._agent.standup_session_id(user_id),
            workflow="concierge",
            title="每日值守站会",
            default_order_id=default_order_id,
        )

    def get_today(self, user_id: str, *, generate_if_missing: bool = False) -> dict:
        """站会聚合视图：今日简报 + 值守动态 + 待确认事项 + AI 已代办（只读/按需自动生成今日简报）。"""
        local_today = utc_to_local(self._now_fn()).date().isoformat()
        brief = self._daily_brief.latest_for_user(user_id)
        if generate_if_missing and (brief is None or brief.get("brief_date") != local_today):
            # 每天首次打开站会时由 AI 自动生成/刷新当日简报（仅当云端可用时走 LLM，其余本地模板）
            try:
                brief = self._daily_brief.generate_for_user(
                    user_id, force=True, persist=True, push=False
                )
            except Exception:  # noqa: BLE001
                logger.exception("站会生成简报失败（忽略）: user=%s", user_id)
        session_id = self.ensure_session(user_id)
        session_payload = self._agent.get_session(user_id, session_id, limit=12)
        session = session_payload.get("session") or {}
        pending_agent_proposals = list(session.get("pending_proposals") or [])
        strategy_proposals = []
        if self._watch_strategy is not None:
            strategy_proposals = self._watch_strategy.list_proposals(
                user_id=user_id, status="pending", limit=5
            )["proposals"]
        observations = []
        if self._preferences is not None:
            try:
                observations = [
                    item
                    for item in self._preferences.list_observations(user_id)
                    if isinstance(item, dict) and item.get("status") == "pending"
                ][:3]
            except Exception:  # noqa: BLE001
                observations = []
        watch_logs = []
        if self._ai_watch is not None:
            watch_logs = self._ai_watch.list_logs(user_id=user_id, limit=6)["logs"]
        auto_actions = []
        if self._auto_actions is not None:
            try:
                auto_actions = self._auto_actions.list_actions(
                    user_id=user_id, status="done", limit=4
                )["actions"]
            except Exception:  # noqa: BLE001
                auto_actions = []
        clarifications = [
            log
            for log in watch_logs
            if log.get("action") == "clarify" and log.get("summary")
        ][:2]
        quick_prompts = [
            "为什么还没蹲到",
            "帮我看看备选",
        ]
        if self._active_order_ids(user_id):
            quick_prompts.insert(0, "把预算改成 900")
        return {
            "date_local": local_today,
            "brief_is_today": bool(brief and brief.get("brief_date") == local_today),
            "brief": brief,
            "session_id": session_id,
            "runs": session_payload.get("runs") or [],
            "pending_proposals": pending_agent_proposals,
            "strategy_proposals": strategy_proposals,
            "preference_observations": observations,
            "watch_logs": watch_logs,
            "auto_actions": auto_actions,
            "clarifications": clarifications,
            "quick_prompts": quick_prompts,
            "disclaimer": DISCLAIMER,
        }

    def reply(self, user_id: str, text: str) -> dict:
        """用户在站会里说话：走同一套智能体（工具+护栏+待确认方案），不直接改单。"""
        clean = " ".join(str(text or "").split())
        if not clean:
            raise ValueError("站会回复不能为空")
        active_ids = self._active_order_ids(user_id)
        # 口语归一：「预算提到 900 / 预算 900」→ 明确的改单说法，便于本地解析器稳定生成待确认方案
        if len(active_ids) == 1 and "预算" in clean and not any(
            word in clean for word in ("改成", "改为", "调到", "调整到", "修改")
        ):
            match = _BUDGET_LOOSE_RE.search(clean)
            if match:
                clean = f"把预算改成 {match.group(1)}"
        session_id = self.ensure_session(user_id)
        result = self._agent.run(
            user_id=user_id,
            text=clean,
            session_id=session_id,
            workflow="concierge",
        )
        return {
            "session_id": session_id,
            "normalized_text": clean,
            "result": result,
        }

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "note": "每日值守站会：AI 自动生成/刷新当日简报并聚合值守动态、待确认方案、AI 已代办与澄清问题，支持自然语言对话（修改类动作只出待确认方案）",
            "disclaimer": DISCLAIMER,
        }


__all__ = ["StandupService", "DISCLAIMER"]
