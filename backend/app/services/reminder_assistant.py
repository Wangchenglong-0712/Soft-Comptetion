"""出行提醒助手：为已成交的机票委托单生成「乘机必备物品 / 乘机提醒」清单并定时推送。

能力：
- 规则化清单（证件票务 / 电子设备 / 行李安检 / 健康药品 / 天气衣物 / 其他随身）；
- 目的地天气增强（高德预报，可缺失）：下雨带伞、降温带外套、高温防晒；
- 清单持久化：幂等同步、保留用户勾选状态、支持自定义物品（上限 20 项）；
- 定时提醒：订票成功 / 出发前一天 / 出发当天（当天 06:00 后），
  (order_id, stage, trip_date) 唯一去重，重启与演示重置后不重复打扰；
- 免打扰时段不推送，顺延到时段结束后的下一轮清扫；
- 每次推送写 TRIP_REMINDER 回执，保持全链路可审计。
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import date as date_cls
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.enums import CardStatus, OrderCategory, OrderStatus, ReceiptAction
from app.models import (
    DecisionCard,
    DelegationOrder,
    FlightReminder,
    MonitorEvent,
    TripReminderDispatch,
)
from app.services.city_adcode import route_destination_adcode
from app.services.clock import now_utc, shanghai_now, utc_to_local
from app.services.flight_fees import city_info, route_region, travel_advice
from app.services.itinerary import (
    collect_bookings,
    fallback_trip_dates,
    order_has_booked_trip,
)
from app.services.receipt_service import record_receipt
from app.services.trip_legs import is_round_trip

logger = logging.getLogger(__name__)

CATEGORY_LABELS = {
    "document": "证件票务",
    "electronics": "电子设备",
    "luggage": "行李与安检",
    "health": "健康药品",
    "weather": "天气衣物",
    "other": "其他随身",
}
CATEGORY_ORDER = {
    "document": 10,
    "electronics": 20,
    "luggage": 30,
    "health": 40,
    "weather": 50,
    "other": 60,
}
MAX_USER_ITEMS = 20
STAGE_LABELS = {"booked": "订票成功", "eve": "出发前一天", "day": "出发当天"}

_WEATHER_TEMP_RE = re.compile(r"(-?\d+)\s*~\s*(-?\d+)\s*°C")
_PRECIP_WORDS = ("雨", "雪", "雷", "冰雹", "霰")


class ReminderAssistantError(ValueError):
    """提醒助手业务错误（非机票 / 未成交 / 自定义项超限或重复等）。"""


def _md(date_str: str | None) -> str:
    """"2027-02-14" → "2月14日"。"""
    parts = str(date_str or "").split("-")
    if len(parts) != 3:
        return str(date_str or "")
    try:
        return f"{int(parts[1])}月{int(parts[2])}日"
    except ValueError:
        return str(date_str or "")


def _iso_date(value) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date_cls.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _norm_title(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).casefold()


def _short_title(title: str) -> str:
    """提醒正文里用的短名称：取「/」「（」前的核心词。"""
    text = str(title or "").strip()
    return text.split(" / ")[0].split("（")[0].strip() or text


def _spec(item_key: str, title: str, note: str, category: str, source: str = "rule") -> dict:
    return {
        "item_key": item_key,
        "title": title,
        "note": note,
        "category": category,
        "source": source,
        "sort_order": CATEGORY_ORDER.get(category, 90),
    }


def parse_weather_brief(brief: str | None) -> dict:
    """解析天气摘要，如 "小雨转多云 8~15°C" → {rain, low, high, text}。"""
    text = str(brief or "").strip()
    low: int | None = None
    high: int | None = None
    match = _WEATHER_TEMP_RE.search(text)
    if match:
        low, high = int(match.group(1)), int(match.group(2))
    return {
        "rain": any(word in text for word in _PRECIP_WORDS),
        "low": low,
        "high": high,
        "text": text or None,
    }


def build_reminder_specs(
    order: DelegationOrder,
    weather_brief: str | None = None,
    fare_policy: dict | None = None,
) -> list[dict]:
    """生成规则 + 天气 + 退改签提示驱动的清单规格（纯函数，不访问数据库/网络）。"""
    cond = order.conditions or {}
    specs = [
        _spec(
            "id_card",
            "身份证 / 护照等有效证件",
            "国内航班带身份证；港澳台/国际航班带护照或通行证，检查是否在有效期内",
            "document",
        ),
        _spec(
            "ticket_info",
            "订单信息 / 电子客票",
            "截图保存航班号与订单号，值机、安检或报销时备用",
            "document",
        ),
        _spec("phone_charger", "手机充电器 / 数据线", "机场和酒店充电用", "electronics"),
        _spec(
            "power_bank",
            "充电宝（随身携带）",
            "必须随身带上飞机、不能托运；额定能量 ≤100Wh 免批准，100–160Wh 需航司批准，>160Wh 禁带；飞行中勿使用",
            "electronics",
        ),
        _spec("headphones", "耳机", "候机或飞行途中听歌、看剧", "electronics"),
        _spec(
            "liquid_rule",
            "液体 / 化妆品随身 ≤100ml",
            "单瓶容器 ≤100ml、总量 ≤1L；超量请提前放进托运行李",
            "luggage",
        ),
        _spec(
            "prohibited_items",
            "打火机 / 火柴不要带",
            "禁止随身携带和托运；刀具、锐器请放托运行李",
            "luggage",
        ),
        _spec(
            "medication",
            "常用药品",
            "晕机药、感冒药、创可贴等；处方药带好处方或说明",
            "health",
        ),
        _spec("cash_card", "少量现金 / 银行卡", "机场交通、应急备用", "other"),
        _spec("keys", "家门钥匙", "出门前摸口袋确认", "other"),
        _spec("water_bottle", "空水杯", "过安检后可以接水，机上更舒服", "other"),
    ]
    route_text = str(cond.get("route") or order.target or "")
    region = route_region(route_text)
    if region != "domestic":
        specs.append(
            _spec(
                "cross_border_docs",
                "护照/通行证、签证与转机要求",
                "；".join(travel_advice(route_text)),
                "document",
            )
        )
    if region == "international":
        dest_info = city_info(route_text.split("-", 1)[1] if "-" in route_text else "")
        currency = (dest_info or {}).get("currency") or "当地货币"
        specs.append(
            _spec(
                "travel_adapter_currency",
                "转换插头 / 境外支付",
                f"确认目的地插座标准，准备少量{currency}现金或国际支付方式",
                "other",
            )
        )
    if cond.get("round_trip") == "1" and cond.get("back_date"):
        specs.append(
            _spec(
                "return_trip_info",
                "回程行程信息",
                f"回程日期 {_md(cond.get('back_date'))}，记得回程票和退房时间",
                "document",
            )
        )
    if cond.get("time_pref") == "晚":
        specs.append(_spec("neck_pillow", "颈枕 / 眼罩", "晚间航班，路上补觉更舒服", "other"))

    info = parse_weather_brief(weather_brief)
    if info["rain"]:
        specs.append(
            _spec(
                "weather_umbrella",
                "折叠伞 / 雨衣",
                "目的地有雨雪，随身带伞",
                "weather",
                "weather",
            )
        )
    if info["low"] is not None:
        if info["low"] <= 12:
            specs.append(
                _spec(
                    "weather_warm_coat",
                    "保暖外套",
                    f"目的地最低约 {info['low']}°C，早晚偏凉",
                    "weather",
                    "weather",
                )
            )
        elif info["low"] <= 18:
            specs.append(
                _spec(
                    "weather_light_jacket",
                    "薄外套 / 长袖",
                    f"目的地最低约 {info['low']}°C，注意早晚温差",
                    "weather",
                    "weather",
                )
            )
    if info["high"] is not None and info["high"] >= 27:
        specs.append(
            _spec(
                "weather_sun_protection",
                "防晒霜 / 墨镜",
                f"目的地最高约 {info['high']}°C，注意防晒补水",
                "weather",
                "weather",
            )
        )
    if isinstance(fare_policy, dict) and fare_policy.get("summary"):
        specs.append(
            _spec(
                "fare_policy",
                "退改签规则提醒",
                f"{fare_policy['summary']}（改签/退票前请以航司或飞猪官方页面为准）",
                "document",
            )
        )
    specs.sort(key=lambda s: (s["sort_order"], s["item_key"]))
    return specs


def resolve_trip_dates(session: Session, order: DelegationOrder) -> list[dict]:
    """委托单的出行日期列表：[{date, label}]；优先取已确认决策卡的真实日期。

    - 灵活日期单以已确认决策卡对应事件日期为准；
    - 往返单只返回已付款的程（去程已付、回程未付时不生成回程行程）；
    - 旧数据无已确认卡片时回退委托条件（往返未记录进度则两程都返回）。
    """
    bookings = collect_bookings(session, order)
    trips: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for booking in bookings:
        key = (booking["date"], booking.get("label") or "")
        if key in seen:
            continue
        seen.add(key)
        trips.append({"date": booking["date"], "label": booking.get("label") or ""})
    if trips:
        return trips
    return fallback_trip_dates(order)


def _trip_depart_time(session: Session, order: DelegationOrder, trip_date: str) -> str | None:
    for booking in collect_bookings(session, order):
        if booking.get("date") == trip_date and booking.get("depart_time"):
            return str(booking["depart_time"])
    return None


def _trip_departure_dt(trip_date: str, depart_time: str | None) -> datetime | None:
    """本地出发时刻；无实际起飞时间时按 09:00 默认（与日历默认一致，保持兼容）。"""
    try:
        day = date_cls.fromisoformat(str(trip_date)[:10])
    except ValueError:
        return None
    hour, minute = 9, 0
    if depart_time:
        try:
            hour, minute = (int(x) for x in str(depart_time)[:5].split(":"))
        except (ValueError, TypeError):
            hour, minute = 9, 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        hour, minute = 9, 0
    return datetime(day.year, day.month, day.day, hour, minute)


def reminder_item_out(row: FlightReminder) -> dict:
    return {
        "id": row.id,
        "item_key": row.item_key,
        "title": row.title,
        "note": row.note or "",
        "category": row.category,
        "category_label": CATEGORY_LABELS.get(row.category, "其他"),
        "source": row.source,
        "done": bool(row.done),
    }


def _build_reminder_message(
    order: DelegationOrder,
    stage: str,
    trip_date: str,
    leg_label: str,
    rows: list[FlightReminder],
    weather_brief: str | None,
    total: int,
    done_count: int,
    *,
    same_day: bool = True,
) -> dict:
    top = [_short_title(r.title) for r in rows if not r.done][:4]
    top_text = "、".join(top)
    fare_row = next((r for r in rows if r.item_key == "fare_policy"), None)
    fare_note = f" 退改签提示：{fare_row.note}" if fare_row is not None and fare_row.note else ""
    route = (order.conditions or {}).get("route") or order.target
    md = _md(trip_date)
    prefix = f"{leg_label} " if leg_label else ""

    if stage == "booked":
        title = f"出行清单已准备好（{total} 项）"
        body = (
            f"「{order.target}」订好了！提醒助手整理了 {total} 项乘机必备与注意事项，"
            "打开「提醒助手」出发前逐项核对～"
        )
        if top_text:
            body += f" 先记几个关键的：{top_text}。"
        body += fare_note
    elif stage == "eve":
        title = f"明天出发 · {prefix}{md}"
        body = (
            f"明天 {md} {prefix}{route} 出发，出发前检查：{top_text or '清单都准备好啦'}。"
        )
        if weather_brief:
            body += f" 目的地天气：{weather_brief}。"
        body += " 建议提前在线值机选座；充电宝记得随身、别托运。"
        body += fare_note
    else:
        day_word = "今天" if same_day else "即将"
        title = f"{day_word}出发 · {prefix}{md}"
        body = (
            f"{day_word} {md} {prefix}{route} 出发！出门前再确认：{top_text or '清单都已勾选'}。"
        )
        if weather_brief:
            body += f" 目的地天气：{weather_brief}。"
        body += " 建议提前 2 小时到机场，带好身份证，充电宝随身不托运。"
        body += fare_note

    return {
        "stage": stage,
        "trip_date": trip_date,
        "leg_label": leg_label,
        "order_id": order.id,
        "order_target": order.target,
        "title": title,
        "body": body,
        "weather": weather_brief,
        "items": top,
        "total": total,
        "done": done_count,
    }


class ReminderAssistant:
    def __init__(
        self,
        session_factory: sessionmaker,
        notifier,
        weather_client=None,
        intel=None,
        *,
        now_fn=None,
        local_now_fn=None,
        quiet_hours: tuple[int, int] | None = None,
        day_reminder_lead_hours: int = 3,
    ) -> None:
        self._session_factory = session_factory
        self._notifier = notifier
        self._weather_client = weather_client
        self._intel = intel
        self._now_fn = now_fn or now_utc
        self._local_now_fn = local_now_fn or shanghai_now
        self._quiet_hours = quiet_hours
        self._day_lead_hours = max(1, int(day_reminder_lead_hours))

    # ---------- 免打扰 ----------

    def _local_now(self) -> datetime:
        return self._local_now_fn()

    def _in_quiet_hours(
        self, local_now: datetime | None = None, order=None
    ) -> bool:
        pair = self._quiet_hours
        cond = getattr(order, "conditions", None) or {}
        raw_start = str(cond.get("quiet_start") or "").strip()
        raw_end = str(cond.get("quiet_end") or "").strip()
        if raw_start and raw_end:
            try:
                start_int, end_int = int(raw_start), int(raw_end)
                if 0 <= start_int <= 23 and 0 <= end_int <= 23:
                    pair = (start_int, end_int)
            except (TypeError, ValueError):
                pass
        if not pair:
            return False
        start, end = pair
        if start == end:
            return False
        hour = (local_now or self._local_now()).hour
        if start < end:
            return start <= hour < end
        return hour >= start or hour < end

    # ---------- 天气 ----------

    def _weather_brief(
        self, order: DelegationOrder, trip_date: str | None, leg_label: str = ""
    ) -> str | None:
        """目的地天气摘要：优先高德（±4 天内），缺失/超范围时回退 Open-Meteo。"""
        if not trip_date:
            return None
        cond = order.conditions or {}
        route = cond.get("back_route") if leg_label == "回程" else cond.get("route")
        route_text = str(route or order.target or "")
        dest = route_text.split("-", 1)[1].strip() if "-" in route_text else ""
        client = self._weather_client
        if client is not None:
            adcode = route_destination_adcode(route)
            if adcode:
                try:
                    delta = (date_cls.fromisoformat(trip_date) - self._local_now().date()).days
                except ValueError:
                    delta = -1
                if 0 <= delta <= 4:
                    try:
                        brief = client.forecast_brief(adcode, trip_date)
                        if brief:
                            return str(brief)
                    except Exception:  # noqa: BLE001  # 天气是点缀，失败不影响清单
                        logger.warning("提醒助手天气查询失败（忽略）", exc_info=True)
        if self._intel is not None and dest:
            try:
                brief = self._intel.weather_brief(dest, trip_date)
                if brief:
                    return str(brief)
            except Exception:  # noqa: BLE001
                logger.warning("提醒助手备用天气查询失败（忽略）", exc_info=True)
        return None

    # ---------- 清单 ----------

    @staticmethod
    def _require_eligible(order: DelegationOrder | None) -> DelegationOrder:
        if order is None:
            raise LookupError("委托单不存在")
        if order.category is not OrderCategory.FLIGHT or not order_has_booked_trip(order):
            raise ReminderAssistantError("仅已成交（或往返已付款程）的机票委托单提供出行提醒清单")
        return order

    def ensure_checklist(
        self, session: Session, order: DelegationOrder
    ) -> tuple[list[FlightReminder], str | None, list[dict]]:
        """在给定事务内幂等同步清单：新增缺失项、刷新文案/排序、保留已勾选状态。"""
        trips = resolve_trip_dates(session, order)
        primary_date = trips[0]["date"] if trips else None
        primary_label = trips[0].get("label", "") if trips else ""
        weather_brief = self._weather_brief(order, primary_date, primary_label)
        fare_policy = None
        try:
            latest_card = session.scalars(
                select(DecisionCard)
                .where(
                    DecisionCard.order_id == order.id,
                    DecisionCard.status == CardStatus.CONFIRMED,
                    DecisionCard.fare_policy.isnot(None),
                )
                .order_by(DecisionCard.id.desc())
                .limit(1)
            ).first()
            if latest_card is not None:
                fare_policy = latest_card.fare_policy
        except Exception:  # noqa: BLE001
            fare_policy = None
        specs = build_reminder_specs(order, weather_brief, fare_policy=fare_policy)
        generated_keys = {s["item_key"] for s in specs}

        existing = session.scalars(
            select(FlightReminder).where(FlightReminder.order_id == order.id)
        ).all()
        by_key = {row.item_key: row for row in existing}

        # 天气项随预报变化：未勾选的旧天气项若不再需要则移除；已勾选的保留（尊重用户操作）
        for row in existing:
            if row.source == "weather" and row.item_key not in generated_keys and not row.done:
                session.delete(row)

        now = self._now_fn()
        for spec in specs:
            row = by_key.get(spec["item_key"])
            if row is None:
                row = FlightReminder(
                    order_id=order.id,
                    item_key=spec["item_key"],
                    done=False,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            row.title = spec["title"]
            row.note = spec["note"]
            row.category = spec["category"]
            row.source = spec["source"]
            row.sort_order = spec["sort_order"]
        session.flush()
        rows = self._list_rows(session, order.id)
        return rows, weather_brief, trips

    @staticmethod
    def _list_rows(session: Session, order_id: int) -> list[FlightReminder]:
        return list(
            session.scalars(
                select(FlightReminder)
                .where(FlightReminder.order_id == order_id)
                .order_by(FlightReminder.sort_order.asc(), FlightReminder.id.asc())
            ).all()
        )

    def build_payload(
        self,
        session: Session,
        order: DelegationOrder,
        rows: list[FlightReminder],
        weather_brief: str | None,
        trips: list[dict],
    ) -> dict:
        dispatches = session.scalars(
            select(TripReminderDispatch).where(TripReminderDispatch.order_id == order.id)
        ).all()
        sent = {(d.stage, d.trip_date): d for d in dispatches}

        def sent_local(stage: str, trip_date: str) -> str | None:
            record = sent.get((stage, trip_date))
            if record is None:
                return None
            return utc_to_local(record.sent_at).strftime("%m-%d %H:%M")

        schedule: list[dict] = [
            {
                "stage": "booked",
                "label": "订票成功提醒",
                "trip_date": "",
                "status": "sent" if ("booked", "") in sent else "pending",
                "sent_at_local": sent_local("booked", ""),
            }
        ]
        for trip in trips:
            label_prefix = f"{trip['label']} · " if trip.get("label") else ""
            for stage, stage_label in (("eve", "出发前一天"), ("day", "出发当天")):
                schedule.append(
                    {
                        "stage": stage,
                        "label": f"{label_prefix}{stage_label}（{_md(trip['date'])}）",
                        "trip_date": trip["date"],
                        "status": "sent" if (stage, trip["date"]) in sent else "pending",
                        "sent_at_local": sent_local(stage, trip["date"]),
                    }
                )

        today_s = self._local_now().date().isoformat()
        upcoming = next((t for t in trips if t["date"] >= today_s), None)
        days_left = None
        if upcoming is not None:
            days_left = (date_cls.fromisoformat(upcoming["date"]) - date_cls.fromisoformat(today_s)).days

        done_count = sum(1 for r in rows if r.done)
        return {
            "order_id": order.id,
            "order_target": order.target,
            "category": order.category.value,
            "trip_dates": trips,
            "next_trip_date": upcoming["date"] if upcoming else None,
            "next_trip_label": (upcoming.get("label") or "") if upcoming else "",
            "days_left": days_left,
            "weather": weather_brief,
            "total": len(rows),
            "done": done_count,
            "remaining": len(rows) - done_count,
            "items": [reminder_item_out(r) for r in rows],
            "schedule": schedule,
        }

    # ---------- 用户操作（API） ----------

    def get_reminder_payload(self, order_id: int) -> dict:
        with self._session_factory.begin() as session:
            order = self._require_eligible(session.get(DelegationOrder, order_id))
            rows, weather_brief, trips = self.ensure_checklist(session, order)
            return self.build_payload(session, order, rows, weather_brief, trips)

    def add_item(self, order_id: int, title: str, note: str = "") -> dict:
        clean_title = " ".join(str(title or "").split())
        clean_note = " ".join(str(note or "").split())
        if not clean_title:
            raise ReminderAssistantError("物品名称不能为空")
        with self._session_factory.begin() as session:
            order = self._require_eligible(session.get(DelegationOrder, order_id))
            rows, weather_brief, trips = self.ensure_checklist(session, order)
            if any(_norm_title(r.title) == _norm_title(clean_title) for r in rows):
                raise ReminderAssistantError(f"清单里已有「{clean_title}」")
            if sum(1 for r in rows if r.source == "user") >= MAX_USER_ITEMS:
                raise ReminderAssistantError(f"自定义物品最多添加 {MAX_USER_ITEMS} 项")
            session.add(
                FlightReminder(
                    order_id=order.id,
                    item_key=f"user-{uuid.uuid4().hex[:10]}",
                    title=clean_title,
                    note=clean_note,
                    category="other",
                    source="user",
                    sort_order=75,
                    done=False,
                )
            )
            session.flush()
            rows = self._list_rows(session, order.id)
            return self.build_payload(session, order, rows, weather_brief, trips)

    def set_item_done(self, order_id: int, item_id: int, done: bool) -> dict:
        with self._session_factory.begin() as session:
            order = self._require_eligible(session.get(DelegationOrder, order_id))
            rows, weather_brief, trips = self.ensure_checklist(session, order)
            item = session.get(FlightReminder, item_id)
            if item is None or item.order_id != order.id:
                raise LookupError(f"清单项不存在: #{item_id}")
            item.done = bool(done)
            session.flush()
            rows = self._list_rows(session, order.id)
            return self.build_payload(session, order, rows, weather_brief, trips)

    def delete_item(self, order_id: int, item_id: int) -> dict:
        with self._session_factory.begin() as session:
            order = self._require_eligible(session.get(DelegationOrder, order_id))
            rows, weather_brief, trips = self.ensure_checklist(session, order)
            item = session.get(FlightReminder, item_id)
            if item is None or item.order_id != order.id:
                raise LookupError(f"清单项不存在: #{item_id}")
            if item.source != "user":
                raise ReminderAssistantError("系统生成的提醒项无需删除，勾选「已准备」即可")
            session.delete(item)
            session.flush()
            rows = self._list_rows(session, order.id)
            return self.build_payload(session, order, rows, weather_brief, trips)

    # ---------- 定时提醒推送 ----------

    def _push_reminder(self, order: DelegationOrder, reminder: dict) -> None:
        fn = getattr(self._notifier, "notify_reminder", None)
        if fn is None:
            return
        try:
            fn(order, reminder)
        except Exception:  # noqa: BLE001  # 推送失败不影响已落库的提醒与回执
            logger.exception(
                "推送出行提醒失败（忽略）: order=%s stage=%s", order.id, reminder.get("stage")
            )

    def _dispatch(self, order_id: int, stage: str, trip_date: str, leg_label: str = "") -> bool:
        """幂等发送一条出行提醒：先落库发送记录 + 回执，提交后再推送。"""
        local_now = self._local_now()
        today_s = local_now.date().isoformat()
        reminder: dict | None = None
        order_obj: DelegationOrder | None = None
        try:
            with self._session_factory.begin() as session:
                order = session.get(DelegationOrder, order_id)
                if order is None or not order_has_booked_trip(order):
                    return False
                if self._in_quiet_hours(local_now, order):
                    return False
                exists = session.scalars(
                    select(TripReminderDispatch).where(
                        TripReminderDispatch.order_id == order_id,
                        TripReminderDispatch.stage == stage,
                        TripReminderDispatch.trip_date == trip_date,
                    )
                ).first()
                if exists is not None:
                    return False
                trips_preview = resolve_trip_dates(session, order)
                if not any(t["date"] >= today_s for t in trips_preview):
                    return False  # 行程已结束或没有日期：不补发过期提醒
                if stage in ("eve", "day") and not any(
                    t["date"] == trip_date for t in trips_preview
                ):
                    return False
                depart_time = _trip_depart_time(session, order, trip_date)
                if stage == "day" and depart_time:
                    depart_dt = _trip_departure_dt(trip_date, depart_time)
                    if depart_dt is not None and local_now >= depart_dt:
                        return False  # 已起飞不再补发“出发当天”提醒

                rows, weather_brief, _trips = self.ensure_checklist(session, order)
                if stage in ("eve", "day"):
                    weather_brief = self._weather_brief(order, trip_date, leg_label)
                total = len(rows)
                done_count = sum(1 for r in rows if r.done)
                reminder = _build_reminder_message(
                    order,
                    stage,
                    trip_date,
                    leg_label,
                    rows,
                    weather_brief,
                    total,
                    done_count,
                    same_day=trip_date == local_now.date().isoformat(),
                )
                session.add(
                    TripReminderDispatch(
                        order_id=order.id,
                        stage=stage,
                        trip_date=trip_date,
                        sent_at=self._now_fn(),
                    )
                )
                record_receipt(
                    session,
                    order.id,
                    ReceiptAction.TRIP_REMINDER,
                    {
                        "stage": stage,
                        "trip_date": trip_date,
                        "title": reminder["title"],
                        "summary": reminder["body"][:240],
                        "items": reminder["items"],
                        "checklist_done": done_count,
                        "checklist_total": total,
                    },
                )
                session.flush()
                order_obj = order
                session.expunge(order_obj)
        except IntegrityError:
            return False  # 并发下已被另一路发送
        except Exception:  # noqa: BLE001  # 提醒失败不拖垮清扫/确认主链路
            logger.exception("生成出行提醒失败（忽略）: order=%s stage=%s", order_id, stage)
            return False

        if reminder is not None and order_obj is not None:
            self._push_reminder(order_obj, reminder)
            return True
        return False

    def on_trip_booked(self, order_id: int) -> bool:
        """订票成功：生成清单并立即推送「出行清单已准备好」（免打扰时段顺延到 tick）。"""
        return self._dispatch(order_id, "booked", "", "")

    def tick(self) -> dict[str, int]:
        """扫描已成交机票单：补发订票成功提醒 + 出发前一天 / 出发当天提醒（幂等）。"""
        stats = {"booked": 0, "eve": 0, "day": 0}
        local_now = self._local_now()
        today_s = local_now.date().isoformat()
        tomorrow_s = (local_now.date() + timedelta(days=1)).isoformat()
        plan: list[tuple[int, str, str, str]] = []
        with self._session_factory() as session:
            orders = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.category == OrderCategory.FLIGHT,
                    DelegationOrder.status.in_(
                        [
                            OrderStatus.EXECUTED,
                            OrderStatus.WATCHING,
                            OrderStatus.AWAITING_PAYMENT,
                            OrderStatus.TRIGGERED,
                        ]
                    ),
                )
            ).all()
            for order in orders:
                if not order_has_booked_trip(order):
                    continue
                if self._in_quiet_hours(local_now, order):
                    continue
                trips = resolve_trip_dates(session, order)
                upcoming = [t for t in trips if t["date"] >= today_s]
                if not upcoming:
                    continue
                sent = {
                    (d.stage, d.trip_date)
                    for d in session.scalars(
                        select(TripReminderDispatch).where(
                            TripReminderDispatch.order_id == order.id
                        )
                    ).all()
                }
                if ("booked", "") not in sent:
                    plan.append((order.id, "booked", "", ""))
                for trip in upcoming:
                    trip_date = trip["date"]
                    label = trip.get("label") or ""
                    if trip_date == tomorrow_s and ("eve", trip_date) not in sent:
                        plan.append((order.id, "eve", trip_date, label))
                    if ("day", trip_date) in sent:
                        continue
                    depart_time = _trip_depart_time(session, order, trip_date)
                    if depart_time:
                        # 有实际起飞时刻：按提前量触发，红眼/早班机不会在起飞后才提醒
                        depart_dt = _trip_departure_dt(trip_date, depart_time)
                        if depart_dt is None:
                            continue
                        window_start = depart_dt - timedelta(hours=self._day_lead_hours)
                        if window_start <= local_now < depart_dt:
                            plan.append((order.id, "day", trip_date, label))
                    elif trip_date == today_s and local_now.hour >= 6:
                        # 无实际起飞时刻的旧数据保持原 06:00 规则
                        plan.append((order.id, "day", trip_date, label))
        for order_id, stage, trip_date, label in plan:
            if self._dispatch(order_id, stage, trip_date, label):
                stats[stage] += 1
        return stats
