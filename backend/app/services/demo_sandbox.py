"""演示沙箱服务：只操作演示身份（demo_ / u_demo / u_seed）的数据，不触碰真实用户。

- 演示重置只清理演示身份及其委托/回执/审计链/AI/共享/outbox 等关联数据；
- 演示种子写入 u_seed（看板演示）或 demo_*（手机沙箱）的 3 条机票蹲守单；
- 真实用户的 live_only 委托、回执审计链、偏好、偏好与通知 outbox 全部保留。
"""

from __future__ import annotations

import logging
from datetime import date as _date
from datetime import timedelta
from typing import Any

from app.services.backup import auto_backup_before_demo_reset

from sqlalchemy import delete, select

from app.engines.order_parser import ParsedOrderSpec
from app.enums import OrderCategory
from app.models import DelegationOrder, FlightOfferSnapshot, User
from app.services.clock import next_annual_date, next_weekday, now_utc, shanghai_now
from app.services.live_mode import DEMO_OWNER_IDS

ROUTE = "福州-成都"
FLIGHT_DATE = next_annual_date(2, 14).isoformat()
DEFAULT_SEED_USER_ID = "u_seed"
logger = logging.getLogger(__name__)


def demo_owner_ids(rt: Any) -> list[str]:
    """收集所有演示身份 id：历史 u_demo/u_seed + demo_ 前缀用户/委托所有者。"""
    ids: set[str] = set(DEMO_OWNER_IDS)
    with rt.session_factory() as session:
        ids.update(
            str(uid)
            for uid in session.scalars(select(User.id).where(User.id.like("demo_%"))).all()
        )
        ids.update(
            str(uid)
            for uid in session.scalars(
                select(DelegationOrder.user_id)
                .where(DelegationOrder.user_id.like("demo_%"))
                .distinct()
            ).all()
        )
    return sorted(ids)


def reset_demo_data(
    rt: Any, *, owner_ids: list[str] | None = None, delete_users: bool = True
) -> dict:
    """清空演示数据（不影响真实用户）；可指定仅清理某个演示身份（保留其登录凭证）。"""
    backup_path = None
    if getattr(rt.settings, "demo_backup_enabled", True):
        backup_path = auto_backup_before_demo_reset(
            rt.settings.database_url,
            keep=getattr(rt.settings, "demo_backup_keep", 5),
        )
    rt.mock_ticket.reset()
    rt.mock_restaurant.reset()
    rt.mock_flight.reset()
    ids = sorted(set(owner_ids)) if owner_ids is not None else demo_owner_ids(rt)
    counts = rt.audit_chain.purge_demo_users(ids, delete_users=delete_users)
    if backup_path:
        counts["backup"] = backup_path
        logger.info("demo reset auto backup: %s", backup_path)
    with rt.session_factory.begin() as session:
        session.execute(
            delete(FlightOfferSnapshot)
            .where(FlightOfferSnapshot.source == "seed")
            .execution_options(synchronize_session=False)
        )
    # SQLite 清空/复用了演示表 id：同步清掉清扫器内存提醒去重状态；仅清非真实暂存事件
    rt.sweeper.reset_state()
    rt.monitor_engine.reset_deferred(keep_real=True)
    return counts


def seed_specs() -> list[dict]:
    """3 条演示机票蹲守单：指定航班晚班 / 后天出行 / 下周灵活窗口只直飞经济舱。"""
    today = shanghai_now().date()
    flight_date = next_annual_date(2, 14, today).isoformat()
    soon_date_value = today + timedelta(days=2)
    soon_date = soon_date_value.isoformat()
    days_until_monday = (7 - today.weekday()) % 7 or 7
    next_monday = today + timedelta(days=days_until_monday)
    # 周六/周日时「后天」会落在下周窗口内，演示种子会触发一人一单判重：
    # 将灵活窗口顺延到「后天」之后，保持三个演示委托互不冲突。
    if soon_date_value >= next_monday:
        next_monday = soon_date_value + timedelta(days=1)
    next_sunday = next_monday + timedelta(days=6)
    # 灵活窗口最晚可到下下周，有效期需覆盖到窗口结束
    valid_until = now_utc() + timedelta(days=16)
    common = {"valid_until": valid_until, "category": OrderCategory.FLIGHT}
    return [
        {
            **common,
            "target": "MU5108 福州-成都",
            "conditions": {
                "flight_no": "MU5108",
                "route": ROUTE,
                "date": flight_date,
                "time_pref": "晚",
            },
            "quantity": 2,
            "budget_max": 800,
            "raw_text": "帮我蹲2月14日MU5108福州到成都的晚班机票，预算800，两张",
        },
        {
            **common,
            "target": "MU5209 福州-成都",
            "conditions": {"flight_no": "MU5209", "route": ROUTE, "date": soon_date},
            "quantity": 1,
            "budget_max": 800,
            "raw_text": "帮我蹲后天MU5209福州到成都的特价机票，预算800，一张",
        },
        {
            **common,
            "target": "福州-成都",
            "conditions": {
                "route": ROUTE,
                "date_start": next_monday.isoformat(),
                "date_end": next_sunday.isoformat(),
                "direct_only": "true",
                "cabin": "economy",
            },
            "quantity": 1,
            "budget_max": 800,
            "raw_text": "帮我盯下周福州到成都的机票，哪天便宜哪天走，直飞，经济舱，预算800，一张",
        },
    ]


def seed_insight_history(rt: Any, specs: list[dict]) -> int:
    """为演示种子写入近 14 天本地历史报价（等待洞察 / What-if 可现场演示）；幂等重建 seed 行。"""
    now = now_utc()
    route = ROUTE
    flight_date = next_annual_date(2, 14).isoformat()
    rows: list[FlightOfferSnapshot] = []
    price_basis = "final" if rt.settings.flight_fare_include_fees else "ticket"

    def add(
        date_str: str,
        flight_no: str,
        price: int,
        days_ago: int,
        *,
        hour: str = "19:00",
        airway: str = "深航",
        journey: str = "直达",
        cabin: str = "经济舱",
        seats: int = 9,
    ) -> None:
        rows.append(
            FlightOfferSnapshot(
                route=route,
                date=date_str,
                flight_no=flight_no,
                airline=airway,
                journey_type=journey,
                depart_time=hour,
                cabin_class=cabin,
                seats=seats,
                price=price,
                price_basis=price_basis,
                source="seed",
                observed_at=now - timedelta(days=days_ago, hours=1),
            )
        )

    add(flight_date, "MU5108", 860, 1, hour="20:10", airway="东航")
    add(flight_date, "MU5108", 900, 4, hour="20:10", airway="东航")
    add(flight_date, "CA1801", 760, 2, hour="21:00", airway="国航")
    add(flight_date, "3U7001", 790, 3, hour="18:30", airway="川航", journey="中转")
    soon_date = (shanghai_now().date() + timedelta(days=2)).isoformat()
    add(soon_date, "MU5209", 830, 1, hour="19:40", airway="东航")
    add(soon_date, "ZH9001", 850, 2, hour="20:20", airway="深航")
    add(soon_date, "3U7001", 860, 3, hour="18:10", airway="川航", journey="中转")
    window = next(
        (s["conditions"] for s in specs if "date_start" in (s.get("conditions") or {})),
        None,
    )
    if window:
        start = window["date_start"]
        end = window["date_end"]
        add(start, "MU5301", 850, 1, hour="20:00", airway="东航")
        add(end, "CA1902", 870, 2, hour="19:30", airway="国航")
        add(start, "3U7100", 620, 1, hour="18:00", airway="川航", journey="中转")
        add(end, "ZH9100", 900, 2, hour="09:00", airway="深航", cabin="商务舱")
        add(start, "MF8800", 760, 3, hour="21:30", airway="厦航", seats=0)
        before = (_date.fromisoformat(start) - timedelta(days=1)).isoformat()
        after = (_date.fromisoformat(end) + timedelta(days=1)).isoformat()
        add(before, "MU5299", 720, 1, hour="20:30", airway="东航")
        add(after, "CA1999", 730, 2, hour="20:00", airway="国航")

    with rt.session_factory.begin() as session:
        session.execute(
            delete(FlightOfferSnapshot)
            .where(FlightOfferSnapshot.source == "seed")
            .execution_options(synchronize_session=False)
        )
        session.add_all(rows)
    return len(rows)


def mock_category_specs() -> list[dict]:
    """跨品类 Mock 演示委托（展览退票 + 餐厅空位）：复用同一委托/规则/执行引擎。"""
    valid_until = now_utc() + timedelta(days=7)
    saturday = next_weekday(5).isoformat()
    return [
        {
            "target": "周六·梵高光影艺术展",
            "conditions": {"date": saturday},
            "quantity": 2,
            "budget_max": 200,
            "valid_until": valid_until,
            "category": OrderCategory.TICKET,
            "raw_text": "帮我蹲周六的梵高光影艺术展退票，预算200，两张",
        },
        {
            "target": "海底捞·软件园店",
            "conditions": {"date": saturday, "time_slot": "19:00-20:30"},
            "quantity": 4,
            "budget_max": None,
            "valid_until": valid_until,
            "category": OrderCategory.RESTAURANT,
            "raw_text": "帮我蹲海底捞软件园店周六晚上 19:00-20:30 的四人桌",
        },
    ]


def seed_orders_for_user(
    rt: Any, user_id: str, *, include_mock_categories: bool = False
) -> tuple[list[int], int]:
    """为指定演示身份创建并激活示例委托 + 历史报价，返回 (order_ids, history_count)。"""
    specs = seed_specs()
    if include_mock_categories:
        specs = specs + mock_category_specs()
    created: list[int] = []
    for fields in specs:
        spec = ParsedOrderSpec(**fields, parse_mode="rules")
        order = rt.order_service.create_from_spec(spec, user_id=user_id)
        rt.order_service.activate(order.id)
        created.append(order.id)
    history_count = seed_insight_history(rt, specs)
    return created, history_count


def session_payload(user_id: str, secret: str, order_ids: list[int]) -> dict:
    return {
        "user_id": user_id,
        "user_secret": secret,
        "demo": True,
        "orders": order_ids,
    }
