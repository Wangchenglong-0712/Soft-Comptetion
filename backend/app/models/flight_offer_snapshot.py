"""航班报价历史快照（等待洞察 / What-if 的本地历史候选集来源）。

区别于 flight_price_snapshots（仅“同航线同日最低有座价”，供走势/近 7 天最低用）：
本表保留每次真实巡检返回的全部航班（含中转/超预算/非直飞等），用于未命中归因与
条件松弛模拟；不改变旧表结构，旧库可平滑新增。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class FlightOfferSnapshot(Base):
    __tablename__ = "flight_offer_snapshots"
    __table_args__ = (
        Index("ix_offer_snapshots_route_date_observed", "route", "date", "observed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    route: Mapped[str] = mapped_column(String(64), index=True)
    date: Mapped[str] = mapped_column(String(16), index=True)
    flight_no: Mapped[str] = mapped_column(String(16), default="")
    airline: Mapped[str] = mapped_column(String(64), default="")
    journey_type: Mapped[str] = mapped_column(String(16), default="")
    depart_time: Mapped[str] = mapped_column(String(8), default="")
    arr_time: Mapped[str] = mapped_column(String(8), default="")
    duration_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cabin_class: Mapped[str] = mapped_column(String(32), default="")
    seats: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price: Mapped[int] = mapped_column(Integer, comment="报价（元；口径见 price_basis）")
    price_basis: Mapped[str] = mapped_column(
        String(16), default="final", comment="价格口径：final=含税估算价 / ticket=仅票面价（旧数据）"
    )
    baggage_kg: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="免费托运行李额（kg）；未知为空"
    )
    refundable: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, comment="是否可退票；未知为空"
    )
    changeable: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, comment="是否可改签；未知为空"
    )
    source: Mapped[str] = mapped_column(String(16), default="real")
    observed_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<FlightOfferSnapshot {self.route} {self.date} {self.flight_no} ¥{self.price}>"
