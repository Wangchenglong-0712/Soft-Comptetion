"""AI 可逆小代办：在用户授予「助手代办」档位（ai_autonomy=assist）后，AI 可自主完成
可逆、非交易的小事并留回执，用户可一键撤销：

- ``alternatives_digest``：命中时自动整理比价/备选摘要；
- ``share_message_draft``：有搭子共享时自动写好协调消息草稿（只保存草稿，绝不自动发送）；
- ``checklist_add``：付款确认后按目的地天气/行程事实自动补充出行清单条目（可撤销删除）。

边界：只提醒（advise）档位不会触发任何自主动作；任何涉及改单、确认决策卡、付款、发消息
的动作都绝不自动执行；每条动作写 ReceiptAction.AI_ACTION 回执进审计链并可撤销。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.enums import CardStatus, OrderCategory, OrderStatus, ReceiptAction
from app.models import (
    AIAutoAction,
    DecisionCard,
    DelegationOrder,
    FlightReminder,
    OrderMember,
    OrderShare,
)
from app.services.ai_audit import AIAuditService
from app.services.clock import now_utc, utc_to_local
from app.services.receipt_service import record_receipt

logger = logging.getLogger(__name__)

DISCLAIMER = (
    "AI 可逆小代办仅在「助手代办」授权下自动完成可撤销的非交易小事（整理摘要/写草稿/补充清单），"
    "绝不自动改单、确认决策卡、发送消息或付款；每件都留回执并可一键撤销"
)

_ACTION_LABELS = {
    "alternatives_digest": "备选摘要",
    "share_message_draft": "搭子消息草稿",
    "checklist_add": "出行清单补充",
}


class AutoActionError(ValueError):
    """可逆小代办当前无法执行/撤销。"""


def action_out(row: AIAutoAction) -> dict:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "order_id": row.order_id,
        "action_type": row.action_type,
        "action_label": _ACTION_LABELS.get(row.action_type, row.action_type),
        "title": row.title,
        "summary": row.summary,
        "payload": row.payload or {},
        "undo_payload": row.undo_payload or {},
        "status": row.status,
        "invocation_id": row.invocation_id,
        "created_at_local": utc_to_local(row.created_at).strftime("%m-%d %H:%M")
        if row.created_at
        else None,
        "undone_at_local": utc_to_local(row.undone_at).strftime("%m-%d %H:%M")
        if row.undone_at
        else None,
    }


class AIAutoActionService:
    def __init__(
        self,
        session_factory: sessionmaker,
        settings: Settings,
        *,
        reminder_assistant=None,
        alternatives=None,
        ws_notifier=None,
        audit: AIAuditService | None = None,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._reminders = reminder_assistant
        self._alternatives = alternatives
        self._ws = ws_notifier
        self._audit = audit
        self._now_fn = now_fn or now_utc

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._settings, "ai_auto_actions_enabled", True))

    def _record_audit(self, *, user_id: str, order_id: int, action_type: str, summary: str, action_id: int) -> int | None:
        if self._audit is None:
            return None
        return self._audit.record(
            purpose="ai_auto_action",
            provider="local",
            model="local-auto-action-v1",
            mode="local",
            status="ok",
            latency_ms=0,
            user_id=user_id,
            order_id=order_id,
            input_summary=f"{_ACTION_LABELS.get(action_type, action_type)} · order #{order_id}",
            output_summary=summary,
            checks_passed=True,
            detail={"action_type": action_type, "action_id": action_id, "reversible": True},
        )

    def _create_action(
        self,
        *,
        user_id: str,
        order_id: int,
        action_type: str,
        title: str,
        summary: str,
        payload: dict,
        undo_payload: dict | None = None,
    ) -> dict:
        now = self._now_fn()
        with self._session_factory.begin() as session:
            row = AIAutoAction(
                user_id=user_id,
                order_id=order_id,
                action_type=action_type,
                title=title[:200],
                summary=summary[:500],
                payload=payload or {},
                undo_payload=undo_payload or {},
                status="done",
                created_at=now,
            )
            session.add(row)
            session.flush()
            record_receipt(
                session,
                order_id,
                ReceiptAction.AI_ACTION,
                {
                    "action_id": row.id,
                    "action_type": action_type,
                    "title": title[:120],
                    "reversible": True,
                    "ai_autonomy": "assist",
                },
            )
            action_id = row.id
            out = action_out(row)
        invocation_id = self._record_audit(
            user_id=user_id,
            order_id=order_id,
            action_type=action_type,
            summary=title,
            action_id=action_id,
        )
        if invocation_id is not None:
            with self._session_factory.begin() as session:
                row = session.get(AIAutoAction, action_id)
                if row is not None:
                    row.invocation_id = invocation_id
            out["invocation_id"] = invocation_id
        if self._ws is not None:
            try:
                fn = getattr(self._ws, "push_ai_action", None)
                if callable(fn):
                    fn(out)
            except Exception:  # noqa: BLE001
                logger.exception("推送 AI 可逆小代办失败（忽略）")
        return out

    def _exists_recent(self, order_id: int, action_type: str, *, status: str | None = "done") -> bool:
        with self._session_factory() as session:
            stmt = select(AIAutoAction.id).where(
                AIAutoAction.order_id == order_id,
                AIAutoAction.action_type == action_type,
            )
            if status:
                stmt = stmt.where(AIAutoAction.status == status)
            return session.scalars(stmt.limit(1)).first() is not None

    # ---- 钩子：命中决策卡 ----

    def on_card_hit(self, order_id: int, card_id: int | None = None) -> list[dict]:
        if not self.enabled:
            return []
        now = self._now_fn()
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if (
                order is None
                or order.category is not OrderCategory.FLIGHT
                or str(getattr(order, "ai_autonomy", "advise")) != "assist"
            ):
                return []
            user_id = order.user_id
            order_target = order.target
            stmt = select(DecisionCard).where(DecisionCard.order_id == order_id)
            if card_id is not None:
                stmt = stmt.where(DecisionCard.id == card_id)
            card = session.scalars(stmt.order_by(DecisionCard.id.desc()).limit(1)).first()
            if card is None:
                return []
            card_data = {
                "id": card.id,
                "title": card.title,
                "price": card.price,
                "quantity": card.quantity,
                "deadline_local": utc_to_local(card.deadline_at).strftime("%m-%d %H:%M"),
                "weather": card.weather,
                "comparisons": list(card.comparisons or []),
                "alternatives": list(card.alternatives or []),
                "reasons": list(card.reasons or []),
            }
            shared = (
                session.scalars(
                    select(OrderShare.id)
                    .where(OrderShare.order_id == order_id)
                    .limit(1)
                ).first()
                is not None
            )
        results: list[dict] = []
        # 1) 自动整理比价/备选摘要（每个委托一次，避免重复）
        if not self._exists_recent(order_id, "alternatives_digest", status=None):
            comparisons = card_data["comparisons"]
            parts: list[str] = []
            if comparisons:
                parts.append(
                    "同航线比价 "
                    + "、".join(
                        f"{item.get('flight_no') or '其他航班'} ¥{item.get('price')}"
                        for item in comparisons[:2]
                    )
                )
            else:
                parts.append("本轮暂无同航线比价数据")
            if card_data["weather"]:
                parts.append(f"目的地天气：{card_data['weather']}")
            if card_data["alternatives"]:
                parts.append(f"其他选择 {len(card_data['alternatives'])} 项")
            summary = "；".join(parts) + "。已整理为决策摘要，供你确认前快速对照。"
            results.append(
                self._create_action(
                    user_id=user_id,
                    order_id=order_id,
                    action_type="alternatives_digest",
                    title=f"已整理 #{order_id} 决策卡备选摘要",
                    summary=summary[:500],
                    payload={"card": card_data},
                    undo_payload={},
                )
            )
        # 2) 有搭子共享时，自动写好协调消息草稿（只存草稿，绝不自动发送）
        if shared and not self._exists_recent(order_id, "share_message_draft", status=None):
            draft = (
                f"【望航】{order_target} 出现 ¥{card_data['price']} × {card_data['quantity']} 的报价，"
                f"确认倒计时至 {card_data['deadline_local']}；大家看看要不要锁定？"
                "是否购买仍需本人确认并到飞猪官方页面付款。"
            )
            results.append(
                self._create_action(
                    user_id=user_id,
                    order_id=order_id,
                    action_type="share_message_draft",
                    title=f"已为 #{order_id} 写好搭子协调消息草稿",
                    summary="草稿已生成，可复制后发到搭子群；AI 不会自动发送消息。",
                    payload={"card_id": card_data["id"], "text": draft},
                    undo_payload={},
                )
            )
        return results

    # ---- 钩子：付款确认 ----

    def on_payment_confirmed(self, order_id: int) -> list[dict]:
        if not self.enabled or self._reminders is None:
            return []
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if (
                order is None
                or order.category is not OrderCategory.FLIGHT
                or order.status is not OrderStatus.EXECUTED
                or str(getattr(order, "ai_autonomy", "advise")) != "assist"
            ):
                return []
            user_id = order.user_id
            order_target = order.target
            card = session.scalars(
                select(DecisionCard)
                .where(
                    DecisionCard.order_id == order_id,
                    DecisionCard.status == CardStatus.CONFIRMED,
                )
                .order_by(DecisionCard.id.desc())
                .limit(1)
            ).first()
            weather = card.weather if card is not None else None
            cond = dict(order.conditions or {})
            route = str(cond.get("route") or order.target)
        items: list[tuple[str, str]] = []
        weather_text = str(weather or "")
        if any(word in weather_text for word in ("雨", "阵雨", "雷", "雪")):
            items.append(("防雨外套或折叠伞", f"目的地天气提示：{weather_text[:60]}"))
        if any(word in weather_text for word in ("雪", "寒", "低温", "零下")):
            items.append(("保暖衣物", f"目的地天气提示：{weather_text[:60]}"))
        if any(sep in route for sep in ("-", "—")) and any(
            word in route for word in ("香港", "澳门", "台北", "东京", "首尔", "新加坡", "曼谷")
        ):
            items.append(("港澳台通行证/护照及转换插头", "国际/港澳台航线证件与插头提醒"))
        if not items:
            items.append(("证件与电子行程单备份", "出发前核对证件、订单号与航班动态"))
        if self._exists_recent(order_id, "checklist_add", status="done"):
            return []
        added_ids: list[int] = []
        added_titles: list[str] = []
        for title, note in items[:2]:
            try:
                payload = self._reminders.add_item(order_id, title, note)
            except Exception as exc:  # noqa: BLE001  # 已存在/达到上限等静默跳过
                logger.info("AI 自动补充清单项跳过: order=%s %s", order_id, exc)
                continue
            match = next(
                (item for item in (payload.get("items") or []) if item.get("title") == title),
                None,
            )
            if match and match.get("id") is not None:
                added_ids.append(int(match["id"]))
                added_titles.append(title)
        if not added_ids:
            return []
        return [
            self._create_action(
                user_id=user_id,
                order_id=order_id,
                action_type="checklist_add",
                title=f"已为 #{order_id} 自动补充 {len(added_titles)} 条出行清单",
                summary="已加入清单：" + "、".join(added_titles) + "；可一键撤销。",
                payload={"titles": added_titles, "reminder_item_ids": added_ids},
                undo_payload={"reminder_item_ids": added_ids},
            )
        ]

    # ---- 查询 / 撤销 ----

    def list_actions(
        self,
        *,
        user_id: str | None = None,
        order_id: int | None = None,
        status: str | None = None,
        limit: int = 30,
    ) -> dict:
        limit = max(1, min(int(limit), 100))
        with self._session_factory() as session:
            stmt = select(AIAutoAction).order_by(AIAutoAction.id.desc()).limit(limit)
            if user_id:
                stmt = stmt.where(AIAutoAction.user_id == user_id)
            if order_id is not None:
                stmt = stmt.where(AIAutoAction.order_id == order_id)
            if status:
                stmt = stmt.where(AIAutoAction.status == status)
            rows = list(session.scalars(stmt).all())
        return {"actions": [action_out(row) for row in rows]}

    def undo_action(self, action_id: int, *, user_id: str) -> dict:
        now = self._now_fn()
        with self._session_factory() as session:
            row = session.get(AIAutoAction, action_id)
            if row is None:
                raise LookupError("AI 小代办不存在")
            if row.user_id != user_id:
                raise PermissionError("无权撤销该 AI 小代办")
            if row.status != "done":
                raise AutoActionError(f"该小代办已撤销或已处理（当前状态：{row.status}）")
            action_type = row.action_type
            order_id = row.order_id
            undo_payload = dict(row.undo_payload or {})
        removed = 0
        if action_type == "checklist_add":
            ids = [int(x) for x in (undo_payload.get("reminder_item_ids") or []) if str(x).isdigit()]
            if ids:
                with self._session_factory.begin() as session:
                    rows = list(
                        session.scalars(
                            select(FlightReminder).where(
                                FlightReminder.id.in_(ids),
                                FlightReminder.order_id == order_id,
                            )
                        ).all()
                    )
                    for item in rows:
                        session.delete(item)
                        removed += 1
        with self._session_factory.begin() as session:
            row = session.get(AIAutoAction, action_id)
            if row is None or row.status != "done":
                raise AutoActionError("该小代办已撤销或已处理，请刷新")
            row.status = "undone"
            row.undone_at = now
            session.flush()
            if order_id is not None:
                record_receipt(
                    session,
                    order_id,
                    ReceiptAction.AI_ACTION_UNDONE,
                    {
                        "action_id": action_id,
                        "action_type": action_type,
                        "removed_items": removed,
                    },
                )
            out = action_out(row)
        if self._ws is not None and order_id is not None:
            try:
                fn = getattr(self._ws, "push_ai_action", None)
                if callable(fn):
                    fn(out)
            except Exception:  # noqa: BLE001
                logger.exception("推送 AI 小代办撤销结果失败（忽略）")
        return {"action": out, "removed_items": removed}

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "actions": list(_ACTION_LABELS),
            "note": "仅 ai_autonomy=assist 的委托会触发；只做可逆非交易小事，均可在「我的」里撤销",
            "disclaimer": DISCLAIMER,
        }


__all__ = ["AIAutoActionService", "AutoActionError", "action_out", "DISCLAIMER"]
