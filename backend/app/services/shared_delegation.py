"""家庭/搭子共享委托（P2-3）：邀请码加入、多人偏好协调、共识应用与决策卡投票。

合规与隐私：
- 只有委托发起人可创建/关闭共享、应用共识；成员只能看到自己加入的共享委托；
- 共享委托仍由发起人一人一单、只走官方渠道；成员投票只是参考，不自动改单/下单；
- 共识按「最严格约束」聚合（预算取最低、任一成员要直飞则直飞），冲突显式列出由用户决定；
- 应用共识走既有 OrderService.update_order（写 updated 回执 + 审计链），不绕过状态机。
"""

from __future__ import annotations

import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import (
    DecisionCard,
    DelegationOrder,
    OrderMember,
    OrderMemberVote,
    OrderShare,
)
from app.services.clock import now_utc, utc_to_local
from app.services.local_ai import LocalAIEngine
from app.services.order_service import ACTIVE_STATUSES, OrderEditError, OrderService

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_TIME_LABELS = {"早": "早班", "午": "午间", "晚": "晚班", "红眼": "凌晨/红眼"}
_CABIN_LABELS = {"economy": "经济舱", "business": "商务舱", "first": "头等舱"}


class ShareError(ValueError):
    """共享委托状态或入参不合法。"""


class SharePermissionError(PermissionError):
    """无权访问该共享委托。"""


def _clean_prefs(prefs: dict | None) -> dict:
    prefs = prefs or {}
    cleaned: dict = {
        "budget_max": None,
        "time_pref": None,
        "direct_only": None,
        "cabin": None,
        "airline": None,
    }
    if prefs.get("budget_max") not in (None, ""):
        try:
            budget = int(prefs["budget_max"])
        except (TypeError, ValueError) as exc:
            raise ShareError("budget_max 必须是正整数") from exc
        if budget < 1 or budget > 10_000_000:
            raise ShareError("budget_max 超出范围")
        cleaned["budget_max"] = budget
    if prefs.get("time_pref") not in (None, ""):
        if str(prefs["time_pref"]) not in _TIME_LABELS:
            raise ShareError("time_pref 只能是 早/午/晚/红眼")
        cleaned["time_pref"] = str(prefs["time_pref"])
    if prefs.get("direct_only") is not None:
        if not isinstance(prefs["direct_only"], bool):
            raise ShareError("direct_only 必须是布尔值")
        cleaned["direct_only"] = prefs["direct_only"]
    if prefs.get("cabin") not in (None, ""):
        if str(prefs["cabin"]) not in _CABIN_LABELS:
            raise ShareError("cabin 只能是 economy/business/first")
        cleaned["cabin"] = str(prefs["cabin"])
    if prefs.get("airline") not in (None, ""):
        airline = str(prefs["airline"]).strip()
        if not airline or len(airline) > 32:
            raise ShareError("airline 长度需在 1–32 之间")
        cleaned["airline"] = airline
    return cleaned


def _member_out(member: OrderMember) -> dict:
    return {
        "id": member.id,
        "user_id": member.user_id,
        "display_name": member.display_name,
        "role": member.role,
        "status": member.status,
        "budget_max": member.budget_max,
        "time_pref": member.time_pref,
        "direct_only": member.direct_only,
        "cabin": member.cabin,
        "airline": member.airline,
        "joined_at_local": utc_to_local(member.joined_at).strftime("%m-%d %H:%M"),
    }


class SharedDelegationService:
    def __init__(
        self,
        session_factory: sessionmaker,
        *,
        order_service: OrderService | None = None,
        local_engine: LocalAIEngine | None = None,
        enabled: bool = True,
        code_ttl_hours: int = 72,
    ) -> None:
        self._session_factory = session_factory
        self._order_service = order_service or OrderService(session_factory)
        self._local = local_engine or LocalAIEngine()
        self._enabled = enabled
        self._ttl_hours = max(1, int(code_ttl_hours))

    @property
    def enabled(self) -> bool:
        return self._enabled

    @staticmethod
    def _new_code(session: Session) -> str:
        for _ in range(20):
            code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
            exists = session.scalars(select(OrderShare).where(OrderShare.code == code)).first()
            if exists is None:
                return code
        raise ShareError("生成邀请码失败，请重试")

    @staticmethod
    def _owner_prefs_from_order(order: DelegationOrder) -> dict:
        cond = order.conditions or {}
        direct_raw = cond.get("direct_only")
        return {
            "budget_max": order.budget_max,
            "time_pref": cond.get("time_pref"),
            "direct_only": True if str(direct_raw) == "true" else None,
            "cabin": cond.get("cabin"),
            "airline": cond.get("airline"),
        }

    def _ensure_owner_member(self, session: Session, share: OrderShare, order: DelegationOrder) -> OrderMember:
        member = session.scalars(
            select(OrderMember).where(
                OrderMember.order_id == order.id,
                OrderMember.user_id == order.user_id,
                OrderMember.role == "owner",
            )
        ).first()
        prefs = self._owner_prefs_from_order(order)
        if member is None:
            member = OrderMember(
                order_id=order.id,
                user_id=order.user_id,
                display_name="我（发起人）",
                role="owner",
                status="joined",
                **prefs,
            )
            session.add(member)
            session.flush()
        else:
            member.status = "joined"
            member.role = "owner"
            for key, value in prefs.items():
                setattr(member, key, value)
        return member

    def create_share(self, order_id: int, owner_user_id: str) -> dict:
        if not self._enabled:
            raise ShareError("共享委托功能未启用")
        with self._session_factory.begin() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            if order.user_id != owner_user_id:
                raise SharePermissionError("只有委托发起人可以创建共享")
            if order.status not in ACTIVE_STATUSES:
                raise ShareError("仅进行中的委托支持共享")
            share = session.scalars(
                select(OrderShare).where(OrderShare.order_id == order_id)
            ).first()
            if share is None:
                share = OrderShare(
                    order_id=order_id,
                    code=self._new_code(session),
                    created_by=owner_user_id,
                    active=True,
                    expires_at=now_utc() + timedelta(hours=self._ttl_hours),
                )
                session.add(share)
                session.flush()
            else:
                share.active = True
                share.expires_at = now_utc() + timedelta(hours=self._ttl_hours)
            self._ensure_owner_member(session, share, order)
            session.flush()
            payload = self._serialize(session, share, order, viewer_user_id=owner_user_id)
        return payload

    def get_share_for_order(
        self, order_id: int, viewer_user_id: str, *, is_admin: bool = False
    ) -> dict:
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            share = session.scalars(
                select(OrderShare).where(OrderShare.order_id == order_id, OrderShare.active.is_(True))
            ).first()
            if share is None:
                raise LookupError("该委托尚未开启共享")
            if not is_admin and order.user_id != viewer_user_id:
                member = self._find_member(session, order_id, viewer_user_id)
                if member is None:
                    raise SharePermissionError("无权查看该共享委托")
            payload = self._serialize(session, share, order, viewer_user_id=viewer_user_id, is_admin=is_admin)
        return payload

    def _find_member(self, session: Session, order_id: int, user_id: str) -> OrderMember | None:
        return session.scalars(
            select(OrderMember).where(
                OrderMember.order_id == order_id,
                OrderMember.user_id == user_id,
                OrderMember.status == "joined",
            )
        ).first()

    def _require_share(self, session: Session, code: str) -> tuple[OrderShare, DelegationOrder]:
        share = session.scalars(
            select(OrderShare).where(OrderShare.code == str(code or "").strip().upper())
        ).first()
        if share is None or not share.active:
            raise LookupError("邀请码不存在或已关闭")
        if share.expires_at is not None and share.expires_at <= now_utc():
            raise ShareError("邀请码已过期，请让发起人重新生成")
        order = session.get(DelegationOrder, share.order_id)
        if order is None:
            raise LookupError("委托单不存在")
        if order.status not in ACTIVE_STATUSES:
            raise ShareError("该委托已结束，共享自动失效")
        return share, order

    def join(self, code: str, user_id: str, display_name: str, prefs: dict | None = None) -> dict:
        name = str(display_name or "").strip()
        if not name or len(name) > 20:
            raise ShareError("昵称长度需在 1–20 之间")
        cleaned = _clean_prefs(prefs)
        with self._session_factory.begin() as session:
            share, order = self._require_share(session, code)
            if order.user_id == user_id:
                raise ShareError("你是该委托的发起人，无需重复加入")
            member = session.scalars(
                select(OrderMember).where(
                    OrderMember.order_id == order.id,
                    OrderMember.user_id == user_id,
                )
            ).first()
            if member is None:
                member = OrderMember(
                    order_id=order.id,
                    user_id=user_id,
                    display_name=name,
                    role="member",
                    status="joined",
                    **cleaned,
                )
                session.add(member)
            else:
                member.display_name = name
                member.status = "joined"
                for key, value in cleaned.items():
                    setattr(member, key, value)
            session.flush()
            self._ensure_owner_member(session, share, order)
            payload = self._serialize(session, share, order, viewer_user_id=user_id)
        return payload

    def update_member(
        self,
        code: str,
        user_id: str,
        *,
        prefs: dict | None = None,
        display_name: str | None = None,
    ) -> dict:
        with self._session_factory.begin() as session:
            share, order = self._require_share(session, code)
            member = self._find_member(session, order.id, user_id)
            if member is None:
                raise SharePermissionError("你不在该共享委托中")
            if display_name is not None:
                name = str(display_name).strip()
                if not name or len(name) > 20:
                    raise ShareError("昵称长度需在 1–20 之间")
                member.display_name = name
            if prefs is not None:
                cleaned = _clean_prefs(prefs)
                for key, value in cleaned.items():
                    setattr(member, key, value)
            member.updated_at = now_utc()
            session.flush()
            payload = self._serialize(session, share, order, viewer_user_id=user_id)
        return payload

    def leave(self, code: str, user_id: str) -> dict:
        with self._session_factory.begin() as session:
            share, order = self._require_share(session, code)
            member = self._find_member(session, order.id, user_id)
            if member is None:
                raise SharePermissionError("你不在该共享委托中")
            if member.role == "owner":
                raise ShareError("发起人不能退出共享；如需结束请关闭共享")
            member.status = "left"
            member.updated_at = now_utc()
            session.flush()
            payload = self._serialize(session, share, order, viewer_user_id=order.user_id)
        return payload

    def close_share(self, order_id: int, owner_user_id: str) -> dict:
        with self._session_factory.begin() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            if order.user_id != owner_user_id:
                raise SharePermissionError("只有委托发起人可以关闭共享")
            share = session.scalars(
                select(OrderShare).where(OrderShare.order_id == order_id, OrderShare.active.is_(True))
            ).first()
            if share is None:
                raise LookupError("该委托尚未开启共享")
            share.active = False
            session.flush()
        return {"status": "closed", "order_id": order_id}

    def list_for_user(self, user_id: str) -> dict:
        with self._session_factory() as session:
            shares = list(
                session.scalars(
                    select(OrderShare).where(OrderShare.active.is_(True)).order_by(OrderShare.id.desc())
                ).all()
            )
            result = []
            for share in shares:
                order = session.get(DelegationOrder, share.order_id)
                if order is None or order.status not in ACTIVE_STATUSES:
                    continue
                member = self._find_member(session, order.id, user_id)
                if order.user_id != user_id and member is None:
                    continue
                result.append(
                    {
                        "code": share.code,
                        "order_id": order.id,
                        "order_target": order.target,
                        "role": "owner" if order.user_id == user_id else "member",
                        "expires_at_local": (
                            utc_to_local(share.expires_at).strftime("%m-%d %H:%M")
                            if share.expires_at
                            else None
                        ),
                    }
                )
        return {"shares": result}

    def _consensus(self, session: Session, order: DelegationOrder, members: list[OrderMember]) -> dict:
        conflicts: list[str] = []
        budgets = [m.budget_max for m in members if m.budget_max is not None]
        budget = min(budgets) if budgets else None
        if len(set(budgets)) > 1:
            conflicts.append("预算不同，已按最严格成员取最低值")
        times = sorted({m.time_pref for m in members if m.time_pref})
        if len(times) == 1:
            time_pref = times[0]
        else:
            time_pref = None
            if len(times) > 1:
                conflicts.append(
                    "时段偏好不一致（" + " / ".join(_TIME_LABELS.get(t, t) for t in times) + "）"
                )
        direct = True if any(m.direct_only is True for m in members) else None
        cabins = sorted({m.cabin for m in members if m.cabin})
        if len(cabins) == 1:
            cabin = cabins[0]
        else:
            cabin = None
            if len(cabins) > 1:
                conflicts.append(
                    "舱等偏好不一致（" + " / ".join(_CABIN_LABELS.get(c, c) for c in cabins) + "）"
                )
        airlines = sorted({m.airline for m in members if m.airline})
        if len(airlines) == 1:
            airline = airlines[0]
        else:
            airline = None
            if len(airlines) > 1:
                conflicts.append("航司偏好不一致（" + " / ".join(airlines) + "）")

        cond = order.conditions or {}
        patch: dict = {}
        if budget is not None and budget != order.budget_max:
            patch["budget_max"] = budget
        cond_updates: dict[str, str | None] = {}
        if time_pref and cond.get("time_pref") != time_pref:
            cond_updates["time_pref"] = time_pref
        if direct is True and str(cond.get("direct_only")) != "true":
            cond_updates["direct_only"] = "true"
        if cabin and cond.get("cabin") != cabin:
            cond_updates["cabin"] = cabin
        if airline and cond.get("airline") != airline:
            cond_updates["airline"] = airline
        patch.update(cond_updates)
        consensus = {
            "member_count": len(members),
            "budget_max": budget,
            "time_pref": time_pref,
            "direct_only": direct,
            "cabin": cabin,
            "airline": airline,
            "conflicts": conflicts,
            "patch": patch,
            "needs_update": bool(patch),
        }
        consensus["advice"] = self._local.share_advice([_member_out(m) for m in members], consensus)
        return consensus

    def _votes_summary(
        self, session: Session, card_id: int, viewer_user_id: str | None
    ) -> dict:
        votes = list(
            session.scalars(
                select(OrderMemberVote).where(OrderMemberVote.card_id == card_id)
            ).all()
        )
        member_ids = {v.member_id for v in votes}
        members = (
            list(session.scalars(select(OrderMember).where(OrderMember.id.in_(member_ids))).all())
            if member_ids
            else []
        )
        by_id = {m.id: m for m in members}
        rows = [
            {
                "member_id": v.member_id,
                "display_name": by_id.get(v.member_id).display_name if by_id.get(v.member_id) else "",
                "vote": v.vote,
            }
            for v in votes
        ]
        viewer_vote = None
        if viewer_user_id:
            for v in votes:
                member = by_id.get(v.member_id)
                if member is not None and member.user_id == viewer_user_id:
                    viewer_vote = v.vote
                    break
        return {
            "agree": sum(1 for v in votes if v.vote == "agree"),
            "wait": sum(1 for v in votes if v.vote == "wait"),
            "votes": rows,
            "viewer_vote": viewer_vote,
        }

    def _serialize(
        self,
        session: Session,
        share: OrderShare,
        order: DelegationOrder,
        *,
        viewer_user_id: str | None = None,
        is_admin: bool = False,
    ) -> dict:
        # 发起人约束始终以委托单当前条件为准，避免改单后共识使用旧值
        self._ensure_owner_member(session, share, order)
        members = list(
            session.scalars(
                select(OrderMember)
                .where(OrderMember.order_id == order.id, OrderMember.status == "joined")
                .order_by(OrderMember.id.asc())
            ).all()
        )
        consensus = self._consensus(session, order, members)
        cards = list(
            session.scalars(
                select(DecisionCard)
                .where(DecisionCard.order_id == order.id)
                .order_by(DecisionCard.id.desc())
                .limit(5)
            ).all()
        )
        card_rows = [
            {
                "id": card.id,
                "title": card.title,
                "price": card.price,
                "quantity": card.quantity,
                "status": card.status.value,
                "deadline_local": utc_to_local(card.deadline_at).strftime("%m-%d %H:%M"),
                "votes": self._votes_summary(session, card.id, viewer_user_id),
            }
            for card in cards
        ]
        viewer_role = "admin"
        if viewer_user_id:
            if order.user_id == viewer_user_id:
                viewer_role = "owner"
            else:
                viewer_role = "member"
        return {
            "enabled": self._enabled,
            "code": share.code,
            "order_id": order.id,
            "order_target": order.target,
            "order_status": order.status.value,
            "order_conditions": order.conditions or {},
            "order_budget_max": order.budget_max,
            "order_quantity": order.quantity,
            "active": share.active,
            "expires_at_local": (
                utc_to_local(share.expires_at).strftime("%m-%d %H:%M") if share.expires_at else None
            ),
            "viewer_role": viewer_role,
            "members": [_member_out(m) for m in members],
            "consensus": consensus,
            "cards": card_rows,
            "can_apply": viewer_role in ("owner", "admin") and consensus["needs_update"],
            "disclaimer": "多人共识仅作为改单建议，由发起人确认后应用；不会自动改单或下单。",
        }

    def get_share_by_code(
        self, code: str, viewer_user_id: str, *, is_admin: bool = False
    ) -> dict:
        with self._session_factory() as session:
            share, order = self._require_share(session, code)
            if not is_admin and order.user_id != viewer_user_id:
                if self._find_member(session, order.id, viewer_user_id) is None:
                    raise SharePermissionError("你不在该共享委托中")
            payload = self._serialize(session, share, order, viewer_user_id=viewer_user_id, is_admin=is_admin)
        return payload

    def apply_consensus(self, order_id: int, owner_user_id: str) -> dict:
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            if order.user_id != owner_user_id:
                raise SharePermissionError("只有委托发起人可以应用共识")
            share = session.scalars(
                select(OrderShare).where(OrderShare.order_id == order_id, OrderShare.active.is_(True))
            ).first()
            if share is None:
                raise LookupError("该委托尚未开启共享")
            members = list(
                session.scalars(
                    select(OrderMember).where(
                        OrderMember.order_id == order_id, OrderMember.status == "joined"
                    )
                ).all()
            )
            consensus = self._consensus(session, order, members)
            patch = consensus["patch"]
        if not patch:
            raise ShareError("当前共识与委托条件一致，无需更新")
        try:
            order, changes = self._order_service.update_order(
                order_id,
                patch,
                text="共享委托成员偏好共识",
                parse_mode="shared_consensus",
            )
        except OrderEditError as exc:
            raise ShareError(str(exc)) from exc
        with self._session_factory() as session:
            share = session.scalars(
                select(OrderShare).where(OrderShare.order_id == order_id, OrderShare.active.is_(True))
            ).first()
            payload = self._serialize(session, share, order, viewer_user_id=owner_user_id)
        return {"order_id": order_id, "changes": changes, "share": payload}

    def vote(self, code: str, user_id: str, card_id: int, vote: str) -> dict:
        if vote not in ("agree", "wait"):
            raise ShareError("vote 只能是 agree 或 wait")
        with self._session_factory.begin() as session:
            share, order = self._require_share(session, code)
            member = self._find_member(session, order.id, user_id)
            if member is None:
                raise SharePermissionError("只有共享成员可以投票")
            card = session.get(DecisionCard, card_id)
            if card is None or card.order_id != order.id:
                raise LookupError("决策卡不存在或不属于该共享委托")
            row = session.scalars(
                select(OrderMemberVote).where(
                    OrderMemberVote.member_id == member.id,
                    OrderMemberVote.card_id == card_id,
                )
            ).first()
            if row is None:
                row = OrderMemberVote(member_id=member.id, card_id=card_id, vote=vote)
                session.add(row)
            else:
                row.vote = vote
                row.updated_at = now_utc()
            session.flush()
            summary = self._votes_summary(session, card_id, user_id)
            total_members = len(
                list(
                    session.scalars(
                        select(OrderMember).where(
                            OrderMember.order_id == order.id,
                            OrderMember.status == "joined",
                        )
                    ).all()
                )
            )
            summary["member_count"] = total_members
            summary["all_agreed"] = summary["agree"] == total_members and total_members > 0
        return {"card_id": card_id, "code": share.code, "votes": summary}


__all__ = ["SharedDelegationService", "ShareError", "SharePermissionError"]
