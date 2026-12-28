"""监视引擎：事件流 → 匹配蹲守中的委托单 → 触发决策卡 / 写拦截回执。

链路：订阅事件总线 → 目标匹配（日期窗口/指定航班/往返两程）→ 规则评估 →
  - 通过：WATCHING→TRIGGERED + 决策卡 + MATCHED 回执 + 通知
  - 不通过：BLOCKED 回执（含拦截原因），不打扰用户、不改状态
  - 免打扰时段：不生成卡、不改状态，但把本会触发的候选事件暂存起来；
    免打扰结束后由 Sweeper 每轮调用 flush_deferred() 补发，避免夜间事件被白白丢弃
"""

from __future__ import annotations

import logging
import threading

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.engines.card_generator import CardGenerator
from app.engines.rule_engine import RuleEngine
from app.engines.state_machine import transition
from app.enums import EventSource, OrderCategory, OrderStatus, ReceiptAction
from app.models import DecisionCard, DeferredEvent, DelegationOrder, MonitorEvent
from app.services.clock import shanghai_now
from app.services.event_bus import EventBus
from app.services.live_mode import is_live_only, is_real_flight_event
from app.services.notifier import LoggingNotifier, Notifier
from app.services.receipt_service import record_receipt
from app.services.text import normalized_match
from app.services.trip_legs import leg_definitions

logger = logging.getLogger(__name__)

# 免打扰时段暂存的候选事件上限（防止长时间夜间巡检导致内存无限增长）
_MAX_DEFERRED_EVENTS = 200

# 事件来源与委托单类别的对应；黄牛什么都倒卖，全部类别都评估（然后必然被拦截）
SOURCE_CATEGORIES: dict[EventSource, frozenset[OrderCategory]] = {
    EventSource.TICKET: frozenset({OrderCategory.TICKET}),
    EventSource.RESTAURANT: frozenset({OrderCategory.RESTAURANT}),
    EventSource.FLIGHT: frozenset({OrderCategory.FLIGHT}),
    EventSource.SCALPER: frozenset(
        {OrderCategory.TICKET, OrderCategory.RESTAURANT, OrderCategory.FLIGHT}
    ),
}


def _event_target(event: dict) -> str:
    payload = event.get("payload") or {}
    if event.get("source") == "flight":
        # 航线优先（航线级蹲守），其次航班号
        return str(payload.get("route") or payload.get("flight_no") or "")
    return str(payload.get("target") or payload.get("restaurant") or "")


def _split_flight_nos(raw: str | None) -> set[str]:
    return {x.strip().upper() for x in str(raw or "").split(",") if x.strip()}


class MonitorEngine:
    def __init__(
        self,
        session_factory: sessionmaker,
        bus: EventBus,
        *,
        rule_engine: RuleEngine | None = None,
        card_generator: CardGenerator | None = None,
        notifier: Notifier | None = None,
        quiet_hours: tuple[int, int] | None = None,
        local_now_fn=None,
        event_revalidator=None,
    ) -> None:
        self._session_factory = session_factory
        self._rule_engine = rule_engine or RuleEngine()
        self._card_generator = card_generator or CardGenerator()
        self._notifier = notifier or LoggingNotifier()
        self._quiet_hours = quiet_hours  # (start_hour, end_hour)，本地时间；支持跨夜
        self._local_now_fn = local_now_fn or shanghai_now
        # 免打扰补发前的行情复核回调：输入事件，返回最新事件或 None（已售罄/已起飞/无法核实则丢弃）
        self._event_revalidator = event_revalidator
        self._deferred: list[dict] = []  # 免打扰时段暂存的候选事件（待时段结束后补发）
        self._deferred_lock = threading.Lock()
        self._card_listeners: list = []
        self._unsubscribe = bus.subscribe(self.handle_event)

    def close(self) -> None:
        """退订事件总线。"""
        self._unsubscribe()

    def set_event_revalidator(self, revalidator) -> None:
        """运行时注入免打扰补发前的行情复核器（真实模式巡检提供实时查价）。"""
        self._event_revalidator = revalidator

    def add_card_listener(self, callback) -> None:
        """注册决策卡生成后的监听回调：callback(order, card)；异常隔离不影响主链路。"""
        if callable(callback) and callback not in self._card_listeners:
            self._card_listeners.append(callback)

    @property
    def deferred_count(self) -> int:
        """当前暂存待补发的事件数。"""
        with self._deferred_lock:
            return len(self._deferred)

    def reset_deferred(self, *, keep_real: bool = False) -> None:
        """清空暂存事件（演示重置时调用，避免旧现场的事件误触发新委托）。

        ``keep_real=True`` 时只清非真实事件（保留真实用户免打扰暂存事件）。
        """
        with self._deferred_lock:
            if keep_real:
                self._deferred = [
                    e
                    for e in self._deferred
                    if str(((e or {}).get("payload") or {}).get("source_type") or "") == "real"
                ]
            else:
                self._deferred.clear()
        try:
            with self._session_factory.begin() as session:
                rows = session.scalars(select(DeferredEvent)).all()
                for row in rows:
                    payload = row.payload or {}
                    source_type = str(((payload.get("payload") or {}).get("source_type")) or "")
                    if keep_real and source_type == "real":
                        continue
                    session.delete(row)
        except Exception:  # noqa: BLE001
            logger.exception("清理持久化暂存事件失败（忽略）")

    def _persist_deferred(self, event: dict) -> None:
        event_id = event.get("event_id")
        if not event_id:
            return
        try:
            with self._session_factory.begin() as session:
                exists = session.scalars(
                    select(DeferredEvent).where(DeferredEvent.event_id == str(event_id))
                ).first()
                if exists is None:
                    session.add(DeferredEvent(event_id=str(event_id), payload=event))
        except Exception:  # noqa: BLE001
            logger.exception("持久化免打扰暂存事件失败（忽略）: %s", event_id)

    def _delete_deferred_row(self, event_id: str | None) -> None:
        if not event_id:
            return
        try:
            with self._session_factory.begin() as session:
                row = session.scalars(
                    select(DeferredEvent).where(DeferredEvent.event_id == str(event_id))
                ).first()
                if row is not None:
                    session.delete(row)
        except Exception:  # noqa: BLE001
            logger.exception("删除持久化暂存事件失败（忽略）: %s", event_id)

    def _load_deferred_rows(self) -> list[dict]:
        try:
            with self._session_factory.begin() as session:
                rows = session.scalars(
                    select(DeferredEvent).order_by(DeferredEvent.id.asc())
                ).all()
                payloads = [dict(row.payload or {}) for row in rows]
                for row in rows:
                    session.delete(row)
                return payloads
        except Exception:  # noqa: BLE001
            logger.exception("读取持久化暂存事件失败（忽略）")
            return []

    def _clear_deferred_rows(self) -> None:
        try:
            with self._session_factory.begin() as session:
                session.query(DeferredEvent).delete()
        except Exception:  # noqa: BLE001
            logger.exception("清理持久化暂存事件失败（忽略）")

    def _defer_event(self, event: dict) -> None:
        event_id = event.get("event_id")
        evicted_id = None
        with self._deferred_lock:
            if event_id and any(e.get("event_id") == event_id for e in self._deferred):
                return
            if len(self._deferred) >= _MAX_DEFERRED_EVENTS:
                evicted = self._deferred.pop(0)
                evicted_id = evicted.get("event_id")
            self._deferred.append(event)
        if evicted_id and evicted_id != event_id:
            self._delete_deferred_row(evicted_id)
        self._persist_deferred(event)

    def flush_deferred(self) -> int:
        """免打扰结束后补发暂存事件；仍在免打扰时段则原样保留。返回本次补处理的事件数。"""
        if self._in_quiet_hours() and not self._any_watching_order_active_now():
            return 0
        with self._deferred_lock:
            pending = list(self._deferred)
            self._deferred.clear()
        if pending:
            self._clear_deferred_rows()
        else:
            # 进程重启后内存队列为空：从 SQLite 恢复未补发的暂存事件
            pending = self._load_deferred_rows()
        processed = 0
        for index, event in enumerate(pending):
            if self._in_quiet_hours():  # 补发途中又进入免打扰：剩余事件放回队列（并重新持久化）
                remaining = pending[index:] + self._deferred
                with self._deferred_lock:
                    self._deferred = remaining
                for item in remaining:
                    self._persist_deferred(item)
                break
            try:
                latest = event
                if self._event_revalidator is not None:
                    # 隔夜事件不直接使用旧价格/旧余票：补发前复核实时行情；查不到就丢弃
                    latest = self._event_revalidator(event)
                    if latest is None:
                        logger.info(
                            "免打扰暂存事件复核失败/已失效，跳过补发: %s",
                            event.get("event_id"),
                        )
                        processed += 1
                        continue
                self._handle_event(latest, from_deferred=True)
            except Exception:  # noqa: BLE001  # 单个暂存事件异常不影响其余
                logger.exception("补发暂存事件失败: %s", event.get("event_id"))
            processed += 1
        return processed

    def _quiet_pair_for_order(self, order) -> tuple[int, int] | None:
        """委托级免打扰时段优先；未配置则回退全局。（起止相等视为不启用免打扰）"""
        cond = getattr(order, "conditions", None) or {}
        raw_start = str(cond.get("quiet_start") or "").strip()
        raw_end = str(cond.get("quiet_end") or "").strip()
        if raw_start and raw_end:
            try:
                start, end = int(raw_start), int(raw_end)
            except (TypeError, ValueError):
                return self._quiet_hours
            if 0 <= start <= 23 and 0 <= end <= 23:
                return (start, end)
        return self._quiet_hours

    def _in_quiet_hours(self, order=None) -> bool:
        pair = self._quiet_pair_for_order(order) if order is not None else self._quiet_hours
        if not pair:
            return False
        start, end = pair
        if start == end:
            return False
        hour = self._local_now_fn().hour
        if start < end:
            return start <= hour < end
        return hour >= start or hour < end  # 跨夜，如 23 → 7

    def _any_watching_order_active_now(self) -> bool:
        """全局免打扰生效时，是否存在配置了自己的免打扰（当前不在静默）的在蹲守委托。"""
        try:
            with self._session_factory() as session:
                orders = session.scalars(
                    select(DelegationOrder).where(
                        DelegationOrder.status.in_([OrderStatus.WATCHING])
                    )
                ).all()
                for order in orders:
                    cond = order.conditions or {}
                    if str(cond.get("quiet_start") or "").strip() and str(
                        cond.get("quiet_end") or ""
                    ).strip():
                        if not self._in_quiet_hours(order):
                            return True
        except Exception:  # noqa: BLE001
            logger.exception("检查委托级免打扰失败（忽略）")
        return False

    def handle_event(self, event: dict) -> list[DecisionCard]:
        """事件入口（由总线调用）。返回本次生成的决策卡。"""
        return self._handle_event(event, from_deferred=False)

    def _handle_event(self, event: dict, *, from_deferred: bool) -> list[DecisionCard]:
        cards: list[DecisionCard] = []
        try:
            categories = SOURCE_CATEGORIES.get(EventSource(event.get("source")), frozenset())
        except ValueError:
            logger.warning("未知事件来源，忽略: %r", event.get("source"))
            return cards
        if not categories:
            return cards

        to_notify: list[tuple[DelegationOrder, DecisionCard]] = []
        should_defer = False
        with self._session_factory.begin() as session:
            # SQL 层直接按「类别」过滤（只查相关类别的活跃单），避免全表捞回再 Python 过滤
            candidates = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.status.in_(
                        [OrderStatus.WATCHING, OrderStatus.TRIGGERED]
                    ),
                    DelegationOrder.category.in_(list(categories)),
                )
            ).all()
            if not candidates:
                return cards
            event_row: MonitorEvent | None = None  # 事件行懒加载：整批最多查一次
            for order in candidates:
                # 真实模式（用户端结构化委托）：只吃真实数据源事件，Mock 注入一律不参与
                if is_live_only(order) and not is_real_flight_event(event):
                    continue
                if not self._matches(order, event):
                    continue

                result = self._rule_engine.evaluate(order, event)
                if result.passed:
                    # 已有待确认卡片时不重复触发（确认窗口结束回蹲后再评估）
                    if order.status is not OrderStatus.WATCHING:
                        continue
                    # 免打扰时段（支持按委托覆盖全局）：继续蹲着，不生成卡；事件暂存，时段结束后由 flush_deferred 补发
                    if self._in_quiet_hours(order):
                        should_defer = True
                        continue
                    if event_row is None:
                        event_row = session.scalars(
                            select(MonitorEvent).where(
                                MonitorEvent.event_id == event.get("event_id")
                            )
                        ).one_or_none()
                        if event_row is None:
                            logger.warning("事件记录不存在，跳过: %s", event.get("event_id"))
                            return cards
                    transition(order, OrderStatus.TRIGGERED)
                    card = self._card_generator.generate(
                        session, order, event_row, event, result
                    )
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.MATCHED,
                        {"event_id": event.get("event_id"), "reasons": result.reasons},
                    )
                    cards.append(card)
                    to_notify.append((order, card))
                else:
                    # 拦截（黄牛/超预算）：蹲守中或等确认中都要留审计回执，但绝不打扰用户
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.BLOCKED,
                        {"event_id": event.get("event_id"), "violations": result.violations},
                    )
                    # 看板红色标记"已拦截"（手机不被打扰）
                    self._notifier.notify_blocked(order, event, result.violations)

        # 提交成功后再通知（W4 时 Notifier 变成 WebSocket 推送）
        for order, card in to_notify:
            self._notifier.notify(order, card)
            for listener in list(self._card_listeners):
                try:
                    listener(order, card)
                except Exception:  # noqa: BLE001  # 监听失败不影响命中通知主链路
                    logger.exception("决策卡生成后监听回调异常（忽略）: order=%s", order.id)
        if should_defer:
            self._defer_event(event)
        return cards

    # ---------- 匹配 ----------

    def _matches(self, order: DelegationOrder, event: dict) -> bool:
        """目标与日期匹配。日期不符视为不相干事件：静默忽略，不写回执。"""
        payload = event.get("payload") or {}
        cond = order.conditions or {}
        if order.category is OrderCategory.FLIGHT and event.get("source") == "flight":
            return self._flight_matches(order, cond, payload)

        # 其它类别（票务/餐厅）与黄牛事件：目标 + 日期
        order_date = cond.get("date")
        event_date = payload.get("date")
        if order_date and event_date and order_date != event_date:
            return False

        target = _event_target(event)
        if normalized_match(order.target, target):
            return True

        if order.category is OrderCategory.FLIGHT:
            route = cond.get("route")
            if route and normalized_match(route, target):
                return True
            wanted = _split_flight_nos(cond.get("flight_no"))
            if wanted and str(payload.get("flight_no") or "").upper() in wanted:
                return True
        return False

    def _flight_matches(
        self, order: DelegationOrder, cond: dict, payload: dict
    ) -> bool:
        """航班事件匹配：日期（单日/窗口/往返/多程各程）+ 航班号限制 + 航线。"""
        wanted = _split_flight_nos(cond.get("flight_no"))
        flight_no = str(payload.get("flight_no") or "")
        if wanted and flight_no.upper() not in wanted:
            return False
        event_date = str(payload.get("date") or "")
        event_route = str(payload.get("route") or "")
        payload_leg = str(payload.get("leg") or "")
        defs = leg_definitions(order)
        if defs:
            matched = None
            if payload_leg:
                matched = next((d for d in defs if d["id"] == payload_leg), None)
            if matched is None:
                for item in defs:
                    date_ok = (
                        not event_date
                        or not item.get("dates")
                        or event_date in item["dates"]
                    )
                    route_ok = (
                        not event_route or normalized_match(item["route"], event_route)
                    )
                    if date_ok and route_ok:
                        matched = item
                        break
            if matched is None:
                return False
            if event_date and matched.get("dates") and event_date not in matched["dates"]:
                return False
            if event_route and not normalized_match(matched["route"], event_route):
                return False
            return True
        if not self._flight_date_ok(cond, event_date):
            return False
        routes = [r for r in (cond.get("route"), cond.get("back_route")) if r]
        if routes and event_route:
            return any(normalized_match(route, event_route) for route in routes)
        # 无航线条件（只按航班号蹲）或事件不带航线：用航班号/目标兜底
        if wanted and flight_no.upper() in wanted:
            return True
        return normalized_match(order.target, event_route or flight_no)

    @staticmethod
    def _flight_date_ok(cond: dict, event_date: str) -> bool:
        if not event_date:
            return True
        date = cond.get("date")
        start = cond.get("date_start")
        end = cond.get("date_end")
        back = cond.get("back_date")
        back_start = cond.get("back_date_start")
        back_end = cond.get("back_date_end")
        has_any = bool(date or (start and end) or back or (back_start and back_end))
        if not has_any:
            return True
        if date and event_date == date:
            return True
        if start and end and start <= event_date <= end:
            return True
        if back and event_date == back:
            return True
        if back_start and back_end and back_start <= event_date <= back_end:
            return True
        return False
