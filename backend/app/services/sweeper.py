"""清扫器：长事务的时间维度自动管理（设计方案 §4.3"条件变化自动更新或放弃"）。

四项职责：
  1. 决策卡超时未确认 → 自动释放，委托单回蹲守（绝不替用户乱买）；
  2. 委托单有效期到 → 自动放弃，写回执；
  3. 临近截止（默认 24h）→ 温和提醒一次（仅 WS 提示，不写回执）；
  4. 起飞前提醒（机票）：出行日期就在今天/明天还没蹲到 → 提醒“要不要放宽预算/日期”。
另有 after_sweep 钩子：运行时用于补发免打扰时段暂存的候选事件（MonitorEngine.flush_deferred）。

sweep_once 为同步方法（演示规模毫秒级），由 async 外壳周期调度。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date as date_cls
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.engines.state_machine import transition
from app.enums import CardStatus, OrderCategory, OrderStatus, ReceiptAction
from app.models import DecisionCard, DelegationOrder
from app.services.clock import now_utc, utc_to_local
from app.services.receipt_service import record_receipt
from app.services.trip_legs import all_trip_dates, booked_trip_date_passed

logger = logging.getLogger(__name__)


class Sweeper:
    def __init__(
        self,
        session_factory: sessionmaker,
        notifier,
        *,
        now_fn=None,
        warn_window: timedelta = timedelta(hours=24),
        after_sweep: Callable[[], object] | None = None,
        scheduler_lock=None,
        lock_ttl_seconds: float = 120.0,
        lock_name: str = "background:sweeper",
        payment_timeout_minutes: int = 60,
        payment_warn_minutes: int = 15,
    ) -> None:
        self._session_factory = session_factory
        self._notifier = notifier
        self._now_fn = now_fn or now_utc
        self._warn_window = warn_window
        self._payment_timeout = timedelta(minutes=max(5, int(payment_timeout_minutes)))
        self._payment_warn_window = timedelta(minutes=max(1, int(payment_warn_minutes)))
        # 清扫后置钩子（运行时接免打扰暂存事件补发 flush_deferred）
        self._after_sweep = after_sweep
        self._scheduler_lock = scheduler_lock
        self._lock_ttl_seconds = max(10.0, float(lock_ttl_seconds))
        self._lock_name = lock_name
        self._warned: set[int] = set()
        self._departure_warned: set[int] = set()

    def reset_state(self) -> None:
        """清空内存里的提醒去重状态（演示重置/预置时调用，避免 SQLite id 复用后漏提醒）。"""
        self._warned.clear()
        self._departure_warned.clear()

    def sweep_once(self) -> dict[str, int]:
        """执行一轮清扫（跨进程租约锁可选，避免多实例重复清扫），返回统计。"""
        if self._scheduler_lock is not None:
            with self._scheduler_lock.hold(
                self._lock_name, ttl_seconds=self._lock_ttl_seconds
            ) as acquired:
                if not acquired:
                    return {
                        "cards_expired": 0,
                        "orders_expired": 0,
                        "payments_expired": 0,
                        "payment_warnings": 0,
                        "deadline_warnings": 0,
                        "departure_warnings": 0,
                        "skipped_locked": True,
                    }
                return self._sweep_once_unlocked()
        return self._sweep_once_unlocked()

    def _sweep_once_unlocked(self) -> dict[str, int]:
        """实际清扫逻辑；调用方保证互斥（进程内单实例或跨进程锁）。"""
        stats = {
            "cards_expired": 0,
            "orders_expired": 0,
            "payments_expired": 0,
            "payment_warnings": 0,
            "deadline_warnings": 0,
            "departure_warnings": 0,
        }
        now = self._now_fn()
        released: list[tuple[DecisionCard, DelegationOrder]] = []
        payment_released: list[DelegationOrder] = []
        payment_warned: list[tuple[DelegationOrder, float]] = []

        # 0) 待付款超时 → 自动释放回蹲守；临近截止 → 幂等催办一次
        with self._session_factory.begin() as session:
            awaiting = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.status == OrderStatus.AWAITING_PAYMENT
                )
            ).all()
            for order in awaiting:
                deadline = order.payment_deadline_at or (order.updated_at + self._payment_timeout)
                if deadline <= now:
                    order.payment_url = None
                    order.payment_total = None
                    order.payment_quantity = None
                    order.payment_leg = None
                    order.payment_deadline_at = None
                    order.payment_monitor_state = None
                    order.payment_warned_at = None
                    order.last_notified_price = None
                    order.last_notified_leg = None
                    order.last_notified_at = None
                    order.last_notified_date = None
                    order.last_notified_flight = None
                    transition(order, OrderStatus.WATCHING)
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.PAYMENT_ABANDONED,
                        {"reason": "待付款超时，自动释放回蹲守"},
                    )
                    payment_released.append(order)
                    stats["payments_expired"] += 1
                    continue
                left = deadline - now
                if left <= self._payment_warn_window and order.payment_warned_at is None:
                    minutes_left = round(left.total_seconds() / 60, 1)
                    order.payment_warned_at = now
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.PAYMENT_EXPIRING,
                        {
                            "minutes_left": minutes_left,
                            "deadline_at": deadline.isoformat(),
                        },
                    )
                    payment_warned.append((order, minutes_left))
                    stats["payment_warnings"] += 1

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

        # 2) 有效期到 / 出行日期已全部过去 → 自动放弃（草稿与蹲守中）
        today_local_for_expiry = utc_to_local(now).date()
        with self._session_factory.begin() as session:
            stale_orders = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.status.in_([OrderStatus.DRAFT, OrderStatus.WATCHING]),
                    DelegationOrder.valid_until <= now,
                )
            ).all()
            expired_ids = {order.id for order in stale_orders}
            # 出行日期已过但 valid_until 尚未到（默认 +7 天常见）：同样到期，避免继续推已起飞航班
            watching_orders = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.status.in_([OrderStatus.DRAFT, OrderStatus.WATCHING]),
                    DelegationOrder.category == OrderCategory.FLIGHT,
                )
            ).all()
            for order in watching_orders:
                if order.id in expired_ids:
                    continue
                if booked_trip_date_passed(order, today_local_for_expiry):
                    stale_orders.append(order)
                    expired_ids.add(order.id)
            for order in stale_orders:
                transition(order, OrderStatus.EXPIRED)
                reason = (
                    "出行日期已过，自动结束"
                    if order.valid_until > now
                    else "有效期到，自动放弃"
                )
                record_receipt(
                    session,
                    order.id,
                    ReceiptAction.EXPIRED,
                    {"reason": reason},
                )
                stats["orders_expired"] += 1

        # 3) 临近截止 / 4) 起飞前提醒（每个委托单各只提醒一次）
        today_local = utc_to_local(now).date()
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

                dep_days = self._departure_days_left(order, today_local)
                if (
                    dep_days is not None
                    and 0 <= dep_days <= 1
                    and order.id not in self._departure_warned
                ):
                    self._departure_warned.add(order.id)
                    text = "今天" if dep_days == 0 else "明天"
                    pusher = getattr(self._notifier, "push_departure_warning", None)
                    if pusher is not None:
                        pusher(order, text)
                    stats["departure_warnings"] += 1

            # 清理已不在蹲守中的 id（成交/取消/到期），防止去重集合无限增长
            watching_ids = {order.id for order in watching}
            self._warned &= watching_ids
            self._departure_warned &= watching_ids

        for card, order in released:
            self._notifier.push_card_update(card, order)
        pusher = getattr(self._notifier, "push_order_update", None)
        if pusher is not None:
            for order in payment_released:
                try:
                    pusher(order)
                except Exception:  # noqa: BLE001  # 通知失败不影响清扫结果
                    logger.exception("推送待付款超时更新失败（忽略）: order=%s", order.id)
        warning_pusher = getattr(self._notifier, "push_payment_warning", None)
        if warning_pusher is not None:
            for order, minutes_left in payment_warned:
                try:
                    warning_pusher(order, minutes_left)
                except Exception:  # noqa: BLE001
                    logger.exception("推送待付款催办失败（忽略）: order=%s", order.id)

        if self._after_sweep is not None:
            try:
                self._after_sweep()
            except Exception:  # noqa: BLE001  # 后置钩子失败不影响清扫结果
                logger.exception("清扫后置钩子异常（忽略）")
        return stats

    @staticmethod
    def _departure_days_left(order: DelegationOrder, today_local: date_cls) -> int | None:
        """机票委托单的下一出行日期（单日/窗口/多程各程）距今天数；无日期返回 None。"""
        if order.category is not OrderCategory.FLIGHT:
            return None
        parsed: list[date_cls] = []
        for raw in all_trip_dates(order):
            try:
                parsed.append(date_cls.fromisoformat(str(raw)[:10]))
            except ValueError:
                continue
        if not parsed:
            return None
        upcoming = [d for d in parsed if d >= today_local]
        target = min(upcoming) if upcoming else max(parsed)
        return (target - today_local).days

    async def run_forever(self, interval_seconds: float = 30.0) -> None:
        """后台周期任务；异常绝不外泄（长事务容错）。"""
        while True:
            try:
                # 同步 DB/通知放到线程池，避免偶发锁等待阻塞事件循环
                await asyncio.to_thread(self.sweep_once)
            except Exception:  # noqa: BLE001
                logger.exception("清扫任务异常，本轮跳过")
            await asyncio.sleep(interval_seconds)
