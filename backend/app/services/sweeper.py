"""清扫器：长事务的时间维度自动管理（设计方案 §4.3"条件变化自动更新或放弃"）。

三项职责：
  1. 决策卡超时未确认 → 自动释放，委托单回蹲守（绝不替用户乱买）；
  2. 委托单有效期到 → 自动放弃，写回执；
  3. 临近截止（默认 24h）→ 温和提醒一次（仅 WS 提示，不写回执）。

sweep_once 为同步方法（演示规模毫秒级），由 async 外壳周期调度。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.engines.state_machine import transition
from app.enums import CardStatus, OrderStatus, ReceiptAction
from app.models import DecisionCard, DelegationOrder
from app.services.clock import now_utc
from app.services.receipt_service import record_receipt

logger = logging.getLogger(__name__)


class Sweeper:
    def __init__(
        self,
        session_factory: sessionmaker,
        notifier,
        *,
        now_fn=None,
        warn_window: timedelta = timedelta(hours=24),
    ) -> None:
        self._session_factory = session_factory
        self._notifier = notifier  # 需实现 push_card_update / push_deadline_warning
        self._now_fn = now_fn or now_utc
        self._warn_window = warn_window
        self._warned: set[int] = set()

    def sweep_once(self) -> dict[str, int]:
        """执行一轮清扫，返回统计。"""
        stats = {"cards_expired": 0, "orders_expired": 0, "deadline_warnings": 0}
        now = self._now_fn()
        released: list[tuple[DecisionCard, DelegationOrder]] = []

        # 1) 决策卡超时 → 自动释放回蹲
        with self._session_factory.begin() as session:
            expired_cards = session.scalars(
                select(DecisionCard).where(
                    DecisionCard.status == CardStatus.PENDING,
                    DecisionCard.deadline_at <= now,
                )
            ).all()
            for card in expired_cards:
                order = session.get(DelegationOrder, card.order_id)
                card.status = CardStatus.EXPIRED
                if order is not None and order.status is OrderStatus.TRIGGERED:
                    transition(order, OrderStatus.WATCHING)
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.CARD_EXPIRED,
                        {"card_id": card.id, "reason": "确认窗口超时，自动释放回蹲守"},
                    )
                    released.append((card, order))
                stats["cards_expired"] += 1

        # 2) 有效期到 → 自动放弃（草稿与蹲守中）
        with self._session_factory.begin() as session:
            stale_orders = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.status.in_([OrderStatus.DRAFT, OrderStatus.WATCHING]),
                    DelegationOrder.valid_until <= now,
                )
            ).all()
            for order in stale_orders:
                transition(order, OrderStatus.EXPIRED)
                record_receipt(
                    session,
                    order.id,
                    ReceiptAction.EXPIRED,
                    {"reason": "有效期到，自动放弃"},
                )
                stats["orders_expired"] += 1

        # 3) 临近截止 → 温和提醒（每个委托单只提醒一次）
        with self._session_factory() as session:
            watching = session.scalars(
                select(DelegationOrder).where(DelegationOrder.status == OrderStatus.WATCHING)
            ).all()
            for order in watching:
                left = order.valid_until - now
                if (
                    timedelta(0) < left <= self._warn_window
                    and order.id not in self._warned
                ):
                    self._warned.add(order.id)
                    hours_left = round(left.total_seconds() / 3600, 1)
                    self._notifier.push_deadline_warning(order, hours_left=hours_left)
                    stats["deadline_warnings"] += 1

        for card, order in released:
            self._notifier.push_card_update(card, order)
        return stats

    async def run_forever(self, interval_seconds: float = 30.0) -> None:
        """后台周期任务；异常绝不外泄（长事务容错）。"""
        while True:
            try:
                self.sweep_once()
            except Exception:  # noqa: BLE001
                logger.exception("清扫任务异常，本轮跳过")
            await asyncio.sleep(interval_seconds)
