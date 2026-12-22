"""共享委托通知收件人：订单发起人 + 已加入且共享仍开启的成员。"""

from __future__ import annotations

from sqlalchemy import select

from app.models import OrderMember, OrderShare


def order_recipient_ids(session_factory, order) -> list[str]:
    ids: list[str] = [order.user_id]
    if session_factory is None:
        return ids
    try:
        with session_factory() as session:
            share = session.scalars(
                select(OrderShare).where(
                    OrderShare.order_id == order.id, OrderShare.active.is_(True)
                )
            ).first()
            if share is None:
                return ids
            members = session.scalars(
                select(OrderMember).where(
                    OrderMember.order_id == order.id, OrderMember.status == "joined"
                )
            ).all()
            for member in members:
                if member.user_id and member.user_id not in ids:
                    ids.append(member.user_id)
    except Exception:  # noqa: BLE001  # 通知收件人查询失败不影响主链路
        return ids
    return ids
