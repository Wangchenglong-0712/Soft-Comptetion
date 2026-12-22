"""可执行决策卡：条件满足时推送到手机的一锤定音卡片（设计方案 §4.5）"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.enums import CardStatus

from .base import Base, now_utc, str_enum

if TYPE_CHECKING:
    from .delegation_order import DelegationOrder


class DecisionCard(Base):
    __tablename__ = "decision_cards"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("delegation_orders.id"), index=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("monitor_events.id"))
    title: Mapped[str] = mapped_column(String(256))
    price: Mapped[int] = mapped_column(Integer, comment="单件价格（元）；真实航班为含税估算价（票面价+机场建设费+燃油附加费）")
    # 真实航班含税明细（可空：Mock/演示卡与旧数据没有）；price = ticket_price + airport_fee + fuel_surcharge
    ticket_price: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="票面价（元/人），真实航班含税明细用"
    )
    airport_fee: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="机场建设费/民航发展基金（元/人，按航段累计）"
    )
    fuel_surcharge: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="燃油附加费（元/人，按航段距离累计）"
    )
    tax: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="国际/港澳台航线境外税费估算（元/人，可空）"
    )
    fare_source: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        comment="费用核价来源：official_page/provider_final/ai_estimate/local_rule（可空）",
    )
    fare_policy: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="退改签估算（票价档位/退票阶梯手续费/改签成本，可空）"
    )
    passenger_breakdown: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="含儿童/婴儿的乘客构成与整单估算总价明细（可空）"
    )
    quantity: Mapped[int] = mapped_column(Integer, comment="本次可成交数量")
    deadline_at: Mapped[datetime] = mapped_column(DateTime, comment="确认截止（UTC naive）")
    alternatives: Mapped[list] = mapped_column(JSON, default=list, comment="替代方案对比")
    comparisons: Mapped[list] = mapped_column(
        JSON, default=list, comment="结构化竞品对比：[{flight_no,depart_time,price,seats,diff,...}]"
    )
    reasons: Mapped[list] = mapped_column(JSON, default=list, comment="为什么推送给你：命中条件明细")
    source_note: Mapped[str | None] = mapped_column(
        String(128), comment="数据来源说明，如『飞猪实时价 · 21:10 查询』"
    )
    weather: Mapped[str | None] = mapped_column(
        String(128), comment="目的地天气预报摘要（高德真实 API，可缺失）"
    )
    status: Mapped[CardStatus] = mapped_column(
        str_enum(CardStatus), default=CardStatus.PENDING, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    order: Mapped["DelegationOrder"] = relationship(back_populates="cards")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<DecisionCard #{self.id} {self.status.value} {self.title}>"
