"""可验证回执审计链 + 用户数据主权（W3 创新点 11）。

设计要点：
- 链按委托单维护（系统级清理审计归入 global 链），首条 prev_hash = "GENESIS"；
- 公式：hash = sha256(prev_hash + "|" + canonical_json({order_id, action, detail, created_at}))；
- 新增独立表 receipt_audit_chain / receipt_audit_state，不改旧 receipts 表结构；
- 回执写入与链锚点、链头状态同事务提交；校验按回执 id 顺序重算，定位 broken_at；
- 旧库兼容：仅当某条链完全没有任何链记录与链头状态时，才把既有回执视为旧数据一次性补链；
- 用户数据主权：导出 JSON 审计包（附规范化 JSON 的 sha256 摘要）与删除（清理业务数据，
  另写一条不含原始用户标识的匿名清理审计回执）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.enums import ReceiptAction
from app.models import (
    AgentRun,
    AgentSession,
    AIAutoAction,
    AIInvocation,
    AIStrategyProposal,
    AIWatchLog,
    CalendarSubscription,
    ChannelBindCode,
    ChannelBinding,
    DailyBrief,
    DecisionCard,
    DeferredEvent,
    DelegationOrder,
    FlightReminder,
    InsightReport,
    NotificationChannelEvent,
    NotificationDelivery,
    OrderMember,
    OrderMemberVote,
    OrderPollDiagnostic,
    OrderShare,
    Receipt,
    ReceiptAuditChain,
    ReceiptAuditState,
    TripPlan,
    TripReminderDispatch,
    User,
    UserAISetting,
    UserDeviceToken,
    UserPreference,
    UserTransferCode,
    WebPushSubscription,
)
from app.services.clock import now_utc

from app.services.audit_chain_core import (  # noqa: F401  # ??????
    GENESIS,
    _chain_key,
    _chain_rows,
    _dt,
    _fail,
    _iso,
    _order_filter,
    _receipt_rows,
    _verify_in_session,
    append_chain_for_receipt,
    audit_hmac_key_id,
    backfill_legacy_chain,
    canonical_json,
    compute_receipt_hash,
    compute_receipt_signature,
    configure_audit_hmac_key,
    get_audit_hmac_key,
)

class AuditChainService:
    """审计链校验与用户数据主权（导出/删除）。"""

    def __init__(
        self,
        session_factory: sessionmaker,
        *,
        now_fn: Callable[[], datetime] | None = None,
        hmac_key: str | None = None,
        hmac_key_previous: str | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._now_fn = now_fn or now_utc
        self._hmac_key = hmac_key
        self._hmac_key_previous = hmac_key_previous

    # ---- 校验 ----

    def verify_order(self, order_id: int) -> dict:
        """校验单个委托单的回执链；订单不存在抛 LookupError。"""
        with self._session_factory.begin() as session:
            if session.get(DelegationOrder, order_id) is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            return _verify_in_session(
                session,
                order_id,
                backfill=True,
                hmac_key=self._hmac_key,
                hmac_key_previous=self._hmac_key_previous,
            )

    def verify_all(self) -> dict:
        """管理员一键核验全部回执链（含系统级匿名清理审计链）。"""
        with self._session_factory.begin() as session:
            raw_ids = session.execute(select(Receipt.order_id).distinct()).all()
            order_ids = sorted(
                (row[0] for row in raw_ids), key=lambda value: (value is None, value or 0)
            )
            groups = [
                _verify_in_session(
                    session,
                    order_id,
                    backfill=True,
                    hmac_key=self._hmac_key,
                    hmac_key_previous=self._hmac_key_previous,
                )
                for order_id in order_ids
            ]
        broken = next((group for group in groups if not group["valid"]), None)
        return {
            "valid": broken is None,
            "broken_at": broken["broken_at"] if broken else None,
            "broken_order_id": broken["order_id"] if broken else None,
            "checked_count": sum(group["checked_count"] for group in groups),
            "signatures_backfilled": sum(
                int(group.get("signatures_backfilled", 0) or 0) for group in groups
            ),
            "signatures_rotated": sum(
                int(group.get("signatures_rotated", 0) or 0) for group in groups
            ),
            "groups": groups,
        }

    # ---- 外部锚点：链头离线归档与比对 ----

    def export_anchor(self) -> dict:
        """导出当前全部审计链的链头快照（含整体 sha256 与可选 HMAC 签名），供离线保存。"""
        verification = self.verify_all()
        if not verification["valid"]:
            raise ValueError(
                f"审计链校验未通过（broken_order_id={verification.get('broken_order_id')}），"
                "拒绝导出锚点"
            )
        with self._session_factory() as session:
            states = list(
                session.scalars(
                    select(ReceiptAuditState).order_by(ReceiptAuditState.chain_key.asc())
                ).all()
            )
            entries = [
                {
                    "chain_key": str(state.chain_key),
                    "head_hash": str(state.head_hash),
                    "receipt_count": int(state.receipt_count or 0),
                }
                for state in states
            ]
        body = {
            "format": "wingwatch-audit-anchor-v1",
            "generated_at": _iso(self._now_fn()),
            "entries": entries,
            "verification": {
                "valid": True,
                "checked_count": verification["checked_count"],
                "signature_scheme": "hmac-sha256" if self._hmac_key else "sha256",
            },
        }
        digest = hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()
        signature = compute_receipt_signature(digest, self._hmac_key) if self._hmac_key else None
        return {
            **body,
            "digest_algorithm": "sha256",
            "sha256": digest,
            "signature_algorithm": "hmac-sha256" if signature else None,
            "signature_key_id": audit_hmac_key_id(self._hmac_key),
            "signature": signature,
        }

    def verify_anchor(self, anchor: dict) -> dict:
        """把离线锚点与当前数据库比对：可发现整库回滚到旧备份、链头改写或锚点被篡改。"""
        result: dict = {
            "valid": False,
            "digest_valid": False,
            "signature_valid": None,
            "head_matches": False,
            "mismatches": [],
            "checked_chains": 0,
            "checked_count": 0,
            "appended_chains": 0,
            "appended_receipts": 0,
            "reason": None,
        }
        if not isinstance(anchor, dict) or anchor.get("format") != "wingwatch-audit-anchor-v1":
            result["reason"] = "invalid_anchor_format"
            return result
        digest_expected = anchor.get("sha256")
        body = {
            key: value
            for key, value in anchor.items()
            if key
            not in {
                "digest_algorithm",
                "sha256",
                "signature_algorithm",
                "signature_key_id",
                "signature",
            }
        }
        digest_actual = hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()
        result["digest_valid"] = bool(digest_expected) and hmac.compare_digest(
            str(digest_expected), digest_actual
        )
        signature = anchor.get("signature")
        if signature:
            if not self._hmac_key and not self._hmac_key_previous:
                result["signature_valid"] = False
                result["reason"] = "missing_hmac_key"
            else:
                candidates = [key for key in (self._hmac_key, self._hmac_key_previous) if key]
                result["signature_valid"] = any(
                    hmac.compare_digest(
                        str(signature),
                        str(compute_receipt_signature(digest_actual, key) or ""),
                    )
                    for key in candidates
                )
        elif anchor.get("signature_algorithm"):
            result["signature_valid"] = False
            result["reason"] = "missing_signature"

        current_verification = self.verify_all()
        if not current_verification["valid"]:
            result["reason"] = "current_chain_invalid"
            return result
        with self._session_factory() as session:
            states = {
                str(state.chain_key): {
                    "head_hash": str(state.head_hash),
                    "receipt_count": int(state.receipt_count or 0),
                }
                for state in session.scalars(select(ReceiptAuditState)).all()
            }
        expected_entries = {
            str(item.get("chain_key")): {
                "head_hash": str(item.get("head_hash")),
                "receipt_count": int(item.get("receipt_count") or 0),
            }
            for item in (anchor.get("entries") or [])
            if isinstance(item, dict)
        }
        mismatches: list[dict] = []
        appended_chains = 0
        appended_receipts = 0

        def _prefix_head(session, chain_key: str, count: int) -> str | None:
            """返回锚点记录长度的链前缀头哈希（用于区分合法追加与回滚/篡改）。"""
            if count == 0:
                return GENESIS
            if chain_key == "global":
                order_id = None
            elif chain_key.startswith("order:"):
                try:
                    order_id = int(chain_key.split(":", 1)[1])
                except ValueError:
                    return None
            else:
                return None
            chains = _chain_rows(session, order_id)
            if len(chains) < count:
                return None
            return str(chains[count - 1].hash)

        with self._session_factory() as session:
            for key in sorted(expected_entries):
                expected = expected_entries[key]
                actual = states.get(key)
                if actual is None:
                    mismatches.append(
                        {"chain_key": key, "expected": expected, "actual": actual, "reason": "missing_chain"}
                    )
                    continue
                expected_count = int(expected.get("receipt_count") or 0)
                actual_count = int(actual.get("receipt_count") or 0)
                if actual_count < expected_count:
                    mismatches.append(
                        {
                            "chain_key": key,
                            "expected": expected,
                            "actual": actual,
                            "reason": "rollback_or_deleted",
                        }
                    )
                    continue
                prefix = _prefix_head(session, key, expected_count)
                if prefix is None or prefix != expected.get("head_hash"):
                    mismatches.append(
                        {
                            "chain_key": key,
                            "expected": expected,
                            "actual": actual,
                            "reason": "prefix_mismatch",
                        }
                    )
                    continue
                if actual_count > expected_count:
                    appended_chains += 1
                    appended_receipts += actual_count - expected_count
            # 锚点之后新增的链（如新委托）属于合法追加，不计为篡改
            for key in sorted(set(states) - set(expected_entries)):
                appended_chains += 1
                appended_receipts += int(states[key].get("receipt_count") or 0)

        result["mismatches"] = mismatches
        result["head_matches"] = not mismatches
        result["checked_chains"] = len(expected_entries)
        result["checked_count"] = int((anchor.get("verification") or {}).get("checked_count") or 0)
        result["appended_chains"] = appended_chains
        result["appended_receipts"] = appended_receipts
        if not result["digest_valid"]:
            result["reason"] = result["reason"] or "anchor_digest_mismatch"
        elif result["signature_valid"] is False:
            result["reason"] = result["reason"] or "anchor_signature_mismatch"
        elif mismatches:
            result["reason"] = "head_mismatch"
        else:
            result["reason"] = None
            result["valid"] = True
        return result

    # ---- 用户数据主权：导出 ----

    def export_user(self, user_id: str) -> dict:
        """导出用户 JSON 审计包（只含本人数据，附规范化 JSON 的 sha256 摘要）。"""
        exported_at = self._now_fn()
        with self._session_factory.begin() as session:
            user = session.get(User, user_id)
            if user is None:
                raise LookupError(f"用户不存在: {user_id}")
            orders = list(
                session.scalars(
                    select(DelegationOrder)
                    .where(DelegationOrder.user_id == user_id)
                    .order_by(DelegationOrder.id.asc())
                ).all()
            )
            order_ids = [order.id for order in orders]
            if order_ids:
                receipts = list(
                    session.scalars(
                        select(Receipt)
                        .where(Receipt.order_id.in_(order_ids))
                        .order_by(Receipt.id.asc())
                    ).all()
                )
                chains = list(
                    session.scalars(
                        select(ReceiptAuditChain)
                        .where(ReceiptAuditChain.order_id.in_(order_ids))
                        .order_by(ReceiptAuditChain.id.asc())
                    ).all()
                )
                cards = list(
                    session.scalars(
                        select(DecisionCard)
                        .where(DecisionCard.order_id.in_(order_ids))
                        .order_by(DecisionCard.id.asc())
                    ).all()
                )
                reminders = list(
                    session.scalars(
                        select(FlightReminder)
                        .where(FlightReminder.order_id.in_(order_ids))
                        .order_by(FlightReminder.id.asc())
                    ).all()
                )
                dispatches = list(
                    session.scalars(
                        select(TripReminderDispatch)
                        .where(TripReminderDispatch.order_id.in_(order_ids))
                        .order_by(TripReminderDispatch.id.asc())
                    ).all()
                )
                insight_reports = list(
                    session.scalars(
                        select(InsightReport)
                        .where(InsightReport.order_id.in_(order_ids))
                        .order_by(InsightReport.id.asc())
                    ).all()
                )
            else:
                receipts, chains, cards, reminders, dispatches, insight_reports = (
                    [], [], [], [], [], []
                )

            verifications = []
            for order_id in order_ids:
                # 导出前同样兼容旧库补链，保证包内链锚点完整
                backfill_legacy_chain(session, order_id, hmac_key=self._hmac_key)
            if order_ids:
                receipts = list(
                    session.scalars(
                        select(Receipt)
                        .where(Receipt.order_id.in_(order_ids))
                        .order_by(Receipt.id.asc())
                    ).all()
                )
                chains = list(
                    session.scalars(
                        select(ReceiptAuditChain)
                        .where(ReceiptAuditChain.order_id.in_(order_ids))
                        .order_by(ReceiptAuditChain.id.asc())
                    ).all()
                )
            preference_row = session.get(UserPreference, user_id)
            preferences = dict(preference_row.profile or {}) if preference_row else {}
            ai_setting_row = session.get(UserAISetting, user_id)
            ai_policy = {
                "cloud_ai_enabled": True
                if ai_setting_row is None
                else bool(ai_setting_row.cloud_ai_enabled)
            }
            trip_plans = list(
                session.scalars(
                    select(TripPlan)
                    .where(or_(TripPlan.user_id == user_id, TripPlan.order_id.in_(order_ids)))
                    .order_by(TripPlan.id.asc())
                ).all()
            ) if order_ids else list(
                session.scalars(
                    select(TripPlan).where(TripPlan.user_id == user_id).order_by(TripPlan.id.asc())
                ).all()
            )
            bindings = list(
                session.scalars(
                    select(ChannelBinding).where(ChannelBinding.user_id == user_id)
                ).all()
            )
            push_subscriptions = list(
                session.scalars(
                    select(WebPushSubscription)
                    .where(WebPushSubscription.user_id == user_id)
                    .order_by(WebPushSubscription.id.asc())
                ).all()
            )
            ai_invocations = list(
                session.scalars(
                    select(AIInvocation)
                    .where(
                        or_(
                            AIInvocation.user_id == user_id,
                            AIInvocation.order_id.in_(order_ids) if order_ids else False,
                        )
                    )
                    .order_by(AIInvocation.id.asc())
                ).all()
            )
            shared_memberships = list(
                session.scalars(
                    select(OrderMember).where(
                        OrderMember.user_id == user_id, OrderMember.role == "member"
                    )
                ).all()
            )
            agent_sessions = list(
                session.scalars(
                    select(AgentSession)
                    .where(AgentSession.user_id == user_id)
                    .order_by(AgentSession.id.asc())
                ).all()
            )
            agent_runs = list(
                session.scalars(
                    select(AgentRun)
                    .where(AgentRun.user_id == user_id)
                    .order_by(AgentRun.id.asc())
                ).all()
            )
            daily_briefs = list(
                session.scalars(
                    select(DailyBrief)
                    .where(DailyBrief.user_id == user_id)
                    .order_by(DailyBrief.id.asc())
                ).all()
            )
            watch_logs = list(
                session.scalars(
                    select(AIWatchLog)
                    .where(AIWatchLog.user_id == user_id)
                    .order_by(AIWatchLog.id.asc())
                ).all()
            )
            strategy_proposals = list(
                session.scalars(
                    select(AIStrategyProposal)
                    .where(AIStrategyProposal.user_id == user_id)
                    .order_by(AIStrategyProposal.id.asc())
                ).all()
            )
            auto_actions = list(
                session.scalars(
                    select(AIAutoAction)
                    .where(AIAutoAction.user_id == user_id)
                    .order_by(AIAutoAction.id.asc())
                ).all()
            )
            order_diagnostics = (
                list(
                    session.scalars(
                        select(OrderPollDiagnostic)
                        .where(OrderPollDiagnostic.order_id.in_(order_ids))
                        .order_by(OrderPollDiagnostic.id.asc())
                    ).all()
                )
                if order_ids
                else []
            )
            calendar_subscription = session.scalars(
                select(CalendarSubscription).where(CalendarSubscription.user_id == user_id)
            ).first()
            channel_events = list(
                session.scalars(
                    select(NotificationChannelEvent)
                    .where(NotificationChannelEvent.user_id == user_id)
                    .order_by(NotificationChannelEvent.id.asc())
                ).all()
            )
            for order_id in order_ids:
                verifications.append(
                    _verify_in_session(
                        session,
                        order_id,
                        backfill=False,
                        hmac_key=self._hmac_key,
                        hmac_key_previous=self._hmac_key_previous,
                    )
                )

            data = {
                "user": {"id": user.id, "created_at": _dt(user.created_at)},
                "orders": [
                    {
                        "id": order.id,
                        "target": order.target,
                        "category": order.category.value,
                        "conditions": order.conditions or {},
                        "quantity": order.quantity,
                        "budget_max": order.budget_max,
                        "alternatives": order.alternatives or [],
                        "allowed_channels": order.allowed_channels or [],
                        "notify_policy": order.notify_policy.value,
                        "status": order.status.value,
                        "valid_until": _dt(order.valid_until),
                        "payment_url": order.payment_url,
                        "payment_total": order.payment_total,
                        "payment_quantity": order.payment_quantity,
                        "created_at": _dt(order.created_at),
                        "updated_at": _dt(order.updated_at),
                    }
                    for order in orders
                ],
                "receipts": [
                    {
                        "id": receipt.id,
                        "order_id": receipt.order_id,
                        "action": receipt.action.value,
                        "detail": receipt.detail or {},
                        "created_at": _dt(receipt.created_at),
                    }
                    for receipt in receipts
                ],
                "receipt_audit_chain": [
                    {
                        "receipt_id": chain.receipt_id,
                        "order_id": chain.order_id,
                        "prev_hash": chain.prev_hash,
                        "hash": chain.hash,
                        "signature": chain.signature,
                        "created_at": _dt(chain.created_at),
                    }
                    for chain in chains
                ],
                "cards": [
                    {
                        "id": card.id,
                        "order_id": card.order_id,
                        "event_id": card.event_id,
                        "title": card.title,
                        "price": card.price,
                        "quantity": card.quantity,
                        "status": card.status.value,
                        "deadline_at": _dt(card.deadline_at),
                        "alternatives": card.alternatives or [],
                        "comparisons": card.comparisons or [],
                        "reasons": card.reasons or [],
                        "source_note": card.source_note,
                        "weather": card.weather,
                        "created_at": _dt(card.created_at),
                    }
                    for card in cards
                ],
                "reminders": [
                    {
                        "id": item.id,
                        "order_id": item.order_id,
                        "item_key": item.item_key,
                        "title": item.title,
                        "note": item.note,
                        "category": item.category,
                        "source": item.source,
                        "done": item.done,
                        "created_at": _dt(item.created_at),
                        "updated_at": _dt(item.updated_at),
                    }
                    for item in reminders
                ],
                "trip_reminder_dispatches": [
                    {
                        "order_id": dispatch.order_id,
                        "stage": dispatch.stage,
                        "trip_date": dispatch.trip_date,
                        "sent_at": _dt(dispatch.sent_at),
                    }
                    for dispatch in dispatches
                ],
                "insight_reports": [
                    {
                        "id": report.id,
                        "order_id": report.order_id,
                        "trigger": report.trigger,
                        "payload": report.payload or {},
                        "created_at": _dt(report.created_at),
                    }
                    for report in insight_reports
                ],
                "preferences": preferences,
                "ai_policy": ai_policy,
                "ai_watch_logs": [
                    {
                        "id": row.id,
                        "order_id": row.order_id,
                        "trigger": row.trigger,
                        "action": row.action,
                        "summary": row.summary,
                        "reason": row.reason,
                        "detail": row.detail or {},
                        "invocation_id": row.invocation_id,
                        "created_at": _dt(row.created_at),
                    }
                    for row in watch_logs
                ],
                "ai_strategy_proposals": [
                    {
                        "id": row.id,
                        "order_id": row.order_id,
                        "kind": row.kind,
                        "status": row.status,
                        "title": row.title,
                        "summary": row.summary,
                        "patch": row.patch or {},
                        "evidence": row.evidence or {},
                        "source": row.source,
                        "mode": row.mode,
                        "invocation_id": row.invocation_id,
                        "created_at": _dt(row.created_at),
                        "resolved_at": _dt(row.resolved_at),
                    }
                    for row in strategy_proposals
                ],
                "ai_auto_actions": [
                    {
                        "id": row.id,
                        "order_id": row.order_id,
                        "action_type": row.action_type,
                        "title": row.title,
                        "summary": row.summary,
                        "payload": row.payload or {},
                        "undo_payload": row.undo_payload or {},
                        "status": row.status,
                        "created_at": _dt(row.created_at),
                        "undone_at": _dt(row.undone_at),
                    }
                    for row in auto_actions
                ],
                "trip_plans": [
                    {
                        "id": plan.id,
                        "order_id": plan.order_id,
                        "source": plan.source,
                        "payload": plan.payload or {},
                        "created_at": _dt(plan.created_at),
                    }
                    for plan in trip_plans
                ],
                "channel_bindings": [
                    {
                        "id": binding.id,
                        "channel": binding.channel,
                        "external_id": binding.external_id,
                        "created_at": _dt(binding.created_at),
                    }
                    for binding in bindings
                ],
                "push_subscriptions": [
                    {
                        "id": sub.id,
                        "endpoint": sub.endpoint,
                        "user_agent": sub.user_agent,
                        "created_at": _dt(sub.created_at),
                        "last_success_at": _dt(sub.last_success_at),
                        "failure_count": sub.failure_count,
                    }
                    for sub in push_subscriptions
                ],
                "shared_memberships": [
                    {
                        "id": member.id,
                        "order_id": member.order_id,
                        "role": member.role,
                        "display_name": member.display_name,
                        "status": member.status,
                        "budget_max": member.budget_max,
                        "time_pref": member.time_pref,
                        "direct_only": member.direct_only,
                        "joined_at": _dt(member.joined_at),
                    }
                    for member in shared_memberships
                ],
                "ai_invocations": [
                    {
                        "id": inv.id,
                        "order_id": inv.order_id,
                        "purpose": inv.purpose,
                        "provider": inv.provider,
                        "model": inv.model,
                        "mode": inv.mode,
                        "status": inv.status,
                        "checks_passed": inv.checks_passed,
                        "adopted": inv.adopted,
                        "created_at": _dt(inv.created_at),
                    }
                    for inv in ai_invocations
                ],
                "agent_sessions": [
                    {
                        "session_id": item.session_id,
                        "title": item.title,
                        "workflow": item.workflow,
                        "channel": item.channel,
                        "status": item.status,
                        "context": item.context or {},
                        "turn_count": item.turn_count,
                        "created_at": _dt(item.created_at),
                        "updated_at": _dt(item.updated_at),
                    }
                    for item in agent_sessions
                ],
                "agent_runs": [
                    {
                        "run_id": item.run_id,
                        "session_id": item.session_id,
                        "channel": item.channel,
                        "workflow": item.workflow,
                        "input_text": item.input_text,
                        "reply": item.reply,
                        "status": item.status,
                        "mode": item.mode,
                        "provider": item.provider,
                        "model": item.model,
                        "plan": item.plan or [],
                        "steps": item.steps or [],
                        "sources": item.sources or [],
                        "proposals": item.proposals or [],
                        "guardrails": item.guardrails or {},
                        "fallback_reason": item.fallback_reason,
                        "latency_ms": item.latency_ms,
                        "created_at": _dt(item.created_at),
                    }
                    for item in agent_runs
                ],
                "daily_briefs": [
                    {
                        "id": item.id,
                        "brief_date": item.brief_date,
                        "source": item.source,
                        "payload": item.payload or {},
                        "created_at": _dt(item.created_at),
                    }
                    for item in daily_briefs
                ],
                "poll_diagnostics": [
                    {
                        "id": item.id,
                        "order_id": item.order_id,
                        "route": item.route,
                        "query_dates": item.query_dates,
                        "total_quotes": item.total_quotes,
                        "eligible": item.eligible,
                        "in_budget": item.in_budget,
                        "outcome": item.outcome,
                        "rejected": item.rejected or {},
                        "created_at": _dt(item.created_at),
                    }
                    for item in order_diagnostics
                ],
                "calendar_subscription": (
                    {
                        "label": calendar_subscription.label,
                        "created_at": _dt(calendar_subscription.created_at),
                        "last_used_at": _dt(calendar_subscription.last_used_at),
                    }
                    if calendar_subscription is not None
                    else None
                ),
                "notification_channel_events": [
                    {
                        "id": item.id,
                        "channel": item.channel,
                        "kind": item.kind,
                        "ok": bool(item.ok),
                        "error": item.error,
                        "created_at": _dt(item.created_at),
                    }
                    for item in channel_events
                ],
            }
            verification = {
                "valid": all(item["valid"] for item in verifications),
                "checked_count": sum(item["checked_count"] for item in verifications),
                "orders": verifications,
            }
            body = {
                "format": "wingwatch-audit-export-v1",
                "exported_at": _iso(exported_at),
                "user_id": user_id,
                "data": data,
                "verification": verification,
            }
            digest = hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()
            return {
                **body,
                "digest_algorithm": "sha256",
                "sha256": digest,
            }

    # ---- 用户数据主权：删除 ----

    def purge_demo_users(self, user_ids: list[str], *, delete_users: bool = True) -> dict:
        """清理演示身份/历史演示身份（u_demo/u_seed/demo_*）的全部关联数据，不影响真实用户。"""
        ids = sorted({str(uid) for uid in user_ids if str(uid).strip()})
        counts: dict[str, int] = {"users": 0, "orders": 0, "receipts": 0}
        if not ids:
            return counts
        with self._session_factory.begin() as session:
            order_ids = list(
                session.scalars(
                    select(DelegationOrder.id).where(DelegationOrder.user_id.in_(ids))
                ).all()
            )
            receipt_ids = (
                list(
                    session.scalars(
                        select(Receipt.id).where(Receipt.order_id.in_(order_ids))
                    ).all()
                )
                if order_ids
                else []
            )
            card_ids = (
                list(
                    session.scalars(
                        select(DecisionCard.id).where(DecisionCard.order_id.in_(order_ids))
                    ).all()
                )
                if order_ids
                else []
            )
            member_ids = list(
                session.scalars(
                    select(OrderMember.id).where(
                        or_(
                            OrderMember.user_id.in_(ids),
                            OrderMember.order_id.in_(order_ids) if order_ids else False,
                        )
                    )
                ).all()
            )
            counts.update(
                {
                    "users": len(ids) if delete_users else 0,
                    "orders": len(order_ids),
                    "receipts": len(receipt_ids),
                    "cards": len(card_ids),
                    "members": len(member_ids),
                }
            )
            if member_ids:
                session.execute(
                    delete(OrderMemberVote)
                    .where(OrderMemberVote.member_id.in_(member_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(OrderMember)
                    .where(OrderMember.id.in_(member_ids))
                    .execution_options(synchronize_session=False)
                )
            if card_ids:
                session.execute(
                    delete(OrderMemberVote)
                    .where(OrderMemberVote.card_id.in_(card_ids))
                    .execution_options(synchronize_session=False)
                )
            if order_ids:
                session.execute(
                    delete(OrderShare)
                    .where(OrderShare.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(TripPlan)
                    .where(or_(TripPlan.order_id.in_(order_ids), TripPlan.user_id.in_(ids)))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(InsightReport)
                    .where(InsightReport.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(FlightReminder)
                    .where(FlightReminder.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(TripReminderDispatch)
                    .where(TripReminderDispatch.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(OrderPollDiagnostic)
                    .where(OrderPollDiagnostic.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(DecisionCard)
                    .where(DecisionCard.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                chain_conditions = [ReceiptAuditChain.order_id.in_(order_ids)]
                if receipt_ids:
                    chain_conditions.append(ReceiptAuditChain.receipt_id.in_(receipt_ids))
                session.execute(
                    delete(ReceiptAuditChain)
                    .where(or_(*chain_conditions))
                    .execution_options(synchronize_session=False)
                )
                for order_id in order_ids:
                    state = session.get(ReceiptAuditState, _chain_key(order_id))
                    if state is not None:
                        session.delete(state)
                session.execute(
                    delete(Receipt)
                    .where(Receipt.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(DelegationOrder)
                    .where(DelegationOrder.id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
            session.execute(
                delete(TripPlan)
                .where(TripPlan.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(UserPreference)
                .where(UserPreference.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(UserAISetting)
                .where(UserAISetting.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(ChannelBinding)
                .where(ChannelBinding.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(ChannelBindCode)
                .where(ChannelBindCode.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            ai_conditions = [AIInvocation.user_id.in_(ids)]
            if order_ids:
                ai_conditions.append(AIInvocation.order_id.in_(order_ids))
            session.execute(
                delete(AIInvocation)
                .where(or_(*ai_conditions))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(AgentSession)
                .where(AgentSession.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(AgentRun)
                .where(AgentRun.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(DailyBrief)
                .where(DailyBrief.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(AIWatchLog)
                .where(AIWatchLog.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(AIStrategyProposal)
                .where(AIStrategyProposal.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(AIAutoAction)
                .where(AIAutoAction.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(NotificationDelivery)
                .where(NotificationDelivery.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(UserDeviceToken)
                .where(UserDeviceToken.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(UserTransferCode)
                .where(UserTransferCode.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(WebPushSubscription)
                .where(WebPushSubscription.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(CalendarSubscription)
                .where(CalendarSubscription.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(NotificationChannelEvent)
                .where(NotificationChannelEvent.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            if delete_users:
                session.execute(
                    delete(User)
                    .where(User.id.in_(ids))
                    .execution_options(synchronize_session=False)
                )
        return counts

    def delete_user_data(self, user_id: str) -> dict:
        """清理用户全部业务数据并写一条匿名清理审计回执；用户身份随之注销。"""
        with self._session_factory.begin() as session:
            from app.services.receipt_service import record_receipt

            user = session.get(User, user_id)
            if user is None:
                raise LookupError(f"用户不存在: {user_id}")
            order_ids = list(
                session.scalars(
                    select(DelegationOrder.id).where(DelegationOrder.user_id == user_id)
                ).all()
            )
            receipt_ids = (
                list(
                    session.scalars(
                        select(Receipt.id).where(Receipt.order_id.in_(order_ids))
                    ).all()
                )
                if order_ids
                else []
            )
            counts = {
                "orders": len(order_ids),
                "receipts": len(receipt_ids),
                "cards": 0,
                "reminders": 0,
                "trip_reminder_dispatches": 0,
                "insight_reports": 0,
                "daily_briefs": 0,
                "preferences": 0,
                "trip_plans": 0,
                "channel_bindings": 0,
                "shared_memberships": 0,
                "ai_invocations": 0,
                "agent_sessions": 0,
                "agent_runs": 0,
                "device_tokens": 0,
                "transfer_codes": 0,
                "outbox_deliveries": 0,
                "ai_policy": 0,
                "push_subscriptions": 0,
                "calendar_subscription": 0,
                "notification_channel_events": 0,
                "deferred_events": 0,
                "poll_diagnostics": 0,
                "ai_watch_logs": 0,
                "ai_strategy_proposals": 0,
                "ai_auto_actions": 0,
            }
            member_ids = list(
                session.scalars(
                    select(OrderMember.id).where(
                        or_(
                            OrderMember.user_id == user_id,
                            OrderMember.order_id.in_(order_ids) if order_ids else False,
                        )
                    )
                ).all()
            )
            if member_ids:
                counts["shared_memberships"] = int(
                    session.scalar(
                        select(func.count())
                        .select_from(OrderMember)
                        .where(OrderMember.id.in_(member_ids))
                    )
                    or 0
                )
                session.execute(
                    delete(OrderMemberVote)
                    .where(OrderMemberVote.member_id.in_(member_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(OrderMember)
                    .where(OrderMember.id.in_(member_ids))
                    .execution_options(synchronize_session=False)
                )
            if order_ids:
                card_ids = list(
                    session.scalars(
                        select(DecisionCard.id).where(DecisionCard.order_id.in_(order_ids))
                    ).all()
                )
                if card_ids:
                    session.execute(
                        delete(OrderMemberVote)
                        .where(OrderMemberVote.card_id.in_(card_ids))
                        .execution_options(synchronize_session=False)
                    )
                session.execute(
                    delete(OrderShare)
                    .where(OrderShare.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                counts["trip_plans"] = int(
                    session.scalar(
                        select(func.count())
                        .select_from(TripPlan)
                        .where(or_(TripPlan.order_id.in_(order_ids), TripPlan.user_id == user_id))
                    )
                    or 0
                )
                session.execute(
                    delete(TripPlan)
                    .where(or_(TripPlan.order_id.in_(order_ids), TripPlan.user_id == user_id))
                    .execution_options(synchronize_session=False)
                )
            else:
                counts["trip_plans"] = int(
                    session.scalar(
                        select(func.count())
                        .select_from(TripPlan)
                        .where(TripPlan.user_id == user_id)
                    )
                    or 0
                )
                session.execute(
                    delete(TripPlan)
                    .where(TripPlan.user_id == user_id)
                    .execution_options(synchronize_session=False)
                )
            preference_row = session.get(UserPreference, user_id)
            if preference_row is not None:
                counts["preferences"] = 1
                session.delete(preference_row)
            ai_setting_row = session.get(UserAISetting, user_id)
            if ai_setting_row is not None:
                counts["ai_policy"] = 1
                session.delete(ai_setting_row)
            counts["channel_bindings"] = int(
                session.scalar(
                    select(func.count())
                    .select_from(ChannelBinding)
                    .where(ChannelBinding.user_id == user_id)
                )
                or 0
            )
            session.execute(
                delete(ChannelBinding)
                .where(ChannelBinding.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(ChannelBindCode)
                .where(ChannelBindCode.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            ai_conditions = [AIInvocation.user_id == user_id]
            if order_ids:
                ai_conditions.append(AIInvocation.order_id.in_(order_ids))
            counts["ai_invocations"] = int(
                session.scalar(
                    select(func.count()).select_from(AIInvocation).where(or_(*ai_conditions))
                )
                or 0
            )
            session.execute(
                delete(AIInvocation)
                .where(or_(*ai_conditions))
                .execution_options(synchronize_session=False)
            )
            counts["agent_sessions"] = int(
                session.scalar(
                    select(func.count())
                    .select_from(AgentSession)
                    .where(AgentSession.user_id == user_id)
                )
                or 0
            )
            session.execute(
                delete(AgentSession)
                .where(AgentSession.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            counts["agent_runs"] = int(
                session.scalar(
                    select(func.count())
                    .select_from(AgentRun)
                    .where(AgentRun.user_id == user_id)
                )
                or 0
            )
            session.execute(
                delete(AgentRun)
                .where(AgentRun.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            if order_ids:
                counts["cards"] = int(
                    session.scalar(
                        select(func.count())
                        .select_from(DecisionCard)
                        .where(DecisionCard.order_id.in_(order_ids))
                    )
                    or 0
                )
                counts["reminders"] = int(
                    session.scalar(
                        select(func.count())
                        .select_from(FlightReminder)
                        .where(FlightReminder.order_id.in_(order_ids))
                    )
                    or 0
                )
                counts["trip_reminder_dispatches"] = int(
                    session.scalar(
                        select(func.count())
                        .select_from(TripReminderDispatch)
                        .where(TripReminderDispatch.order_id.in_(order_ids))
                    )
                    or 0
                )
                counts["insight_reports"] = int(
                    session.scalar(
                        select(func.count())
                        .select_from(InsightReport)
                        .where(InsightReport.order_id.in_(order_ids))
                    )
                    or 0
                )
                counts["poll_diagnostics"] = int(
                    session.scalar(
                        select(func.count())
                        .select_from(OrderPollDiagnostic)
                        .where(OrderPollDiagnostic.order_id.in_(order_ids))
                    )
                    or 0
                )
                session.execute(
                    delete(InsightReport)
                    .where(InsightReport.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(FlightReminder)
                    .where(FlightReminder.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(TripReminderDispatch)
                    .where(TripReminderDispatch.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(OrderPollDiagnostic)
                    .where(OrderPollDiagnostic.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(DecisionCard)
                    .where(DecisionCard.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                chain_conditions = [ReceiptAuditChain.order_id.in_(order_ids)]
                if receipt_ids:
                    chain_conditions.append(ReceiptAuditChain.receipt_id.in_(receipt_ids))
                session.execute(
                    delete(ReceiptAuditChain)
                    .where(or_(*chain_conditions))
                    .execution_options(synchronize_session=False)
                )
                for order_id in order_ids:
                    state = session.get(ReceiptAuditState, _chain_key(order_id))
                    if state is not None:
                        session.delete(state)
                session.execute(
                    delete(Receipt)
                    .where(Receipt.order_id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
                session.execute(
                    delete(DelegationOrder)
                    .where(DelegationOrder.id.in_(order_ids))
                    .execution_options(synchronize_session=False)
                )
            counts["device_tokens"] = int(
                session.scalar(
                    select(func.count())
                    .select_from(UserDeviceToken)
                    .where(UserDeviceToken.user_id == user_id)
                )
                or 0
            )
            session.execute(
                delete(UserDeviceToken)
                .where(UserDeviceToken.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            counts["transfer_codes"] = int(
                session.scalar(
                    select(func.count())
                    .select_from(UserTransferCode)
                    .where(UserTransferCode.user_id == user_id)
                )
                or 0
            )
            session.execute(
                delete(UserTransferCode)
                .where(UserTransferCode.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            counts["outbox_deliveries"] = int(
                session.scalar(
                    select(func.count())
                    .select_from(NotificationDelivery)
                    .where(NotificationDelivery.user_id == user_id)
                )
                or 0
            )
            session.execute(
                delete(NotificationDelivery)
                .where(NotificationDelivery.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            counts["push_subscriptions"] = int(
                session.scalar(
                    select(func.count())
                    .select_from(WebPushSubscription)
                    .where(WebPushSubscription.user_id == user_id)
                )
                or 0
            )
            session.execute(
                delete(WebPushSubscription)
                .where(WebPushSubscription.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            counts["calendar_subscription"] = int(
                session.scalar(
                    select(func.count())
                    .select_from(CalendarSubscription)
                    .where(CalendarSubscription.user_id == user_id)
                )
                or 0
            )
            session.execute(
                delete(CalendarSubscription)
                .where(CalendarSubscription.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            counts["notification_channel_events"] = int(
                session.scalar(
                    select(func.count())
                    .select_from(NotificationChannelEvent)
                    .where(NotificationChannelEvent.user_id == user_id)
                )
                or 0
            )
            session.execute(
                delete(NotificationChannelEvent)
                .where(NotificationChannelEvent.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            # 延迟事件按事件 payload 中可能关联的 order_id 清理（避免残留个人委托信息）
            order_id_set = {int(item) for item in order_ids}
            deferred_removed = 0
            if order_id_set:
                for deferred in session.scalars(select(DeferredEvent)).all():
                    payload = deferred.payload or {}
                    event_order_id = payload.get("order_id") if isinstance(payload, dict) else None
                    if event_order_id in order_id_set:
                        session.delete(deferred)
                        deferred_removed += 1
            counts["deferred_events"] = deferred_removed
            counts["daily_briefs"] = int(
                session.scalar(
                    select(func.count())
                    .select_from(DailyBrief)
                    .where(DailyBrief.user_id == user_id)
                )
                or 0
            )
            session.execute(
                delete(DailyBrief)
                .where(DailyBrief.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            for label, model in (
                ("ai_watch_logs", AIWatchLog),
                ("ai_strategy_proposals", AIStrategyProposal),
                ("ai_auto_actions", AIAutoAction),
            ):
                counts[label] = int(
                    session.scalar(
                        select(func.count()).select_from(model).where(model.user_id == user_id)
                    )
                    or 0
                )
                session.execute(
                    delete(model)
                    .where(model.user_id == user_id)
                    .execution_options(synchronize_session=False)
                )
            session.delete(user)
            session.flush()

            user_ref = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:16]
            receipt = record_receipt(
                session,
                None,
                ReceiptAction.DATA_DELETED,
                {
                    "reason": "user_requested_data_deletion",
                    "user_ref": user_ref,
                    "deleted": counts,
                    # 明确记录用户已注销：原始 user_id 不落盘
                },
            )
            return {
                "status": "deleted",
                "deleted": counts,
                "audit_receipt_id": receipt.id,
                "user_ref": user_ref,
            }
