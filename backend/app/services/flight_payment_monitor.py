"""待付款期间行情监测：价格/余票/官方链接变化检测与提醒。

从 real_flight.py 拆出，保持巡检主流程与支付监测独立可测。
"""

from __future__ import annotations

import logging

from app.enums import OrderStatus, ReceiptAction
from app.models import DelegationOrder
from app.services.clock import now_utc, shanghai_now
from app.services.receipt_service import record_receipt

logger = logging.getLogger(__name__)


def notify_payment_change(notifier, order, info: dict) -> None:
    if notifier is None:
        return
    fn = getattr(notifier, "notify_payment_change", None)
    if fn is None:
        return
    try:
        fn(order, info)
    except Exception:  # noqa: BLE001  # 提醒失败不影响巡检主链路
        logger.exception("推送待付款状态变化失败（忽略）: order=%s", getattr(order, "id", None))

def check_payment_offer(
    leg: dict,
    results: dict,
    *,
    session_factory,
    is_departed,
    notifier,
) -> bool:
    """检查待付款订单锁定的航班现价/余票/官方链接是否变化；变化时写回执并提醒。"""
    offer = leg.get("payment_offer") or {}
    route = str(leg.get("route") or "")
    date_str = str(offer.get("date") or (leg.get("dates") or [""])[0])
    key = (route, date_str)
    if key not in results:
        return False
    flights = results.get(key)
    if flights is None:
        return False  # 来源失败：无法核实，不误报
    flight_no = str(offer.get("flight_no") or "").upper()
    now_local = shanghai_now()
    found = None
    for flight in flights:
        if flight_no and str(flight.get("flight_no") or "").upper() != flight_no:
            continue
        if int(flight.get("seats") or 0) <= 0:
            continue
        if is_departed(flight, now_local):
            continue
        found = flight
        break

    info: dict | None = None
    order = None
    with session_factory.begin() as session:
        order = session.get(DelegationOrder, leg["order_id"])
        if order is None or order.status is not OrderStatus.AWAITING_PAYMENT:
            return False
        prev = (
            order.payment_monitor_state
            if isinstance(order.payment_monitor_state, dict)
            else None
        )
        locked_price = int(
            offer.get("price") or order.last_notified_price or order.payment_total or 0
        )
        locked_url = str(offer.get("url") or order.payment_url or "")
        changes: list[tuple[str, str]] = []
        if found is None:
            state = {
                "available": False,
                "flight_no": flight_no,
                "date": date_str,
                "price": None,
                "url": "",
            }
            was_available = prev is None or bool(prev.get("available", True))
            if was_available:
                message = (
                    f"你正在付款的 {flight_no or '航班'}（{date_str}）已售罄/暂时查不到，"
                    "请先不要付款；可点「没付，继续盯」回蹲守，有票会再提醒。"
                )
                state.update(
                    {
                        "kind": "unavailable",
                        "notice": message,
                        "notified_at": now_utc().isoformat(),
                    }
                )
                info = {
                    "kind": "unavailable",
                    "message": message,
                    "flight_no": flight_no or None,
                    "date": date_str,
                    "old_price": locked_price or None,
                    "new_price": None,
                    "locked_price": locked_price or None,
                }
            order.payment_monitor_state = state
        else:
            new_price = int(found.get("price") or 0)
            new_url = str(found.get("booking_url") or "")
            prev_available = bool(prev.get("available", True)) if prev is not None else True
            baseline_price = (
                int(prev.get("price") or 0) if (prev and prev_available) else locked_price
            )
            baseline_url = (
                str(prev.get("url") or "") if (prev and prev_available) else locked_url
            )
            if prev is not None and not prev_available:
                changes.append(
                    (
                        "available_again",
                        f"之前售罄的 {flight_no or '航班'} 重新有票 ¥{new_price}，请尽快到官方页面确认下单。",
                    )
                )
            if baseline_price and new_price < baseline_price:
                changes.append(
                    (
                        "price_down",
                        f"你正在付款的 {flight_no or '航班'} 降价了："
                        f"¥{baseline_price} → ¥{new_price}，请到官方页面确认最新价格。",
                    )
                )
            elif baseline_price and new_price > baseline_price:
                changes.append(
                    (
                        "price_up",
                        f"你正在付款的 {flight_no or '航班'} 涨价了："
                        f"¥{baseline_price} → ¥{new_price}，请以官方页面为准；"
                        "不划算可点「没付，继续盯」。",
                    )
                )
            if baseline_url and new_url and new_url != baseline_url:
                changes.append(
                    (
                        "link_changed",
                        "官方购买链接已更新，请重新点击「去飞猪官方付款」使用最新链接。",
                    )
                )
            state = {
                "available": True,
                "flight_no": flight_no,
                "date": date_str,
                "price": new_price,
                "url": new_url,
            }
            if changes:
                kind = "+".join(k for k, _ in changes)
                message = "；".join(m for _, m in changes)
                state.update(
                    {
                        "kind": kind,
                        "notice": message,
                        "notified_at": now_utc().isoformat(),
                    }
                )
                info = {
                    "kind": kind,
                    "message": message,
                    "flight_no": flight_no or None,
                    "date": date_str,
                    "old_price": baseline_price or None,
                    "new_price": new_price,
                    "locked_price": locked_price or None,
                    "link_changed": any(k == "link_changed" for k, _ in changes),
                }
                if new_url:
                    order.payment_url = new_url
                record_receipt(
                    session,
                    order.id,
                    ReceiptAction.PAYMENT_CHANGE_NOTICE,
                    {
                        "kind": kind,
                        "flight_no": flight_no or None,
                        "date": date_str,
                        "old_price": baseline_price or None,
                        "new_price": new_price,
                        "locked_price": locked_price or None,
                        "link_changed": info["link_changed"],
                        "message": message,
                    },
                )
            elif prev is not None and prev.get("notice"):
                state.update(
                    {
                        "kind": prev.get("kind"),
                        "notice": prev.get("notice"),
                        "notified_at": prev.get("notified_at"),
                    }
                )
            if new_url and order.payment_url != new_url:
                order.payment_url = new_url
            order.payment_monitor_state = state
    if info is not None and order is not None:
        notify_payment_change(notifier, order, info)
        return True
    return False

