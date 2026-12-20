"""价格快照：每次真实巡检记录同航线同日期的最低直飞价，用于价格趋势与“近 7 天最低”判断。"""

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class FlightPriceSnapshot(Base):
    __tablename__ = "flight_price_snapshots"
    # 趋势查询：route + date 过滤 + checked_at 近 7 天 → 覆盖索引
    __table_args__ = (Index("ix_snapshots_route_date_checked", "route", "date", "checked_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    route: Mapped[str] = mapped_column(String(64), index=True)
    date: Mapped[str] = mapped_column(String(16), index=True)
    min_price: Mapped[int] = mapped_column(Integer, comment="当日直飞最低价（元）")
    flight_no: Mapped[str] = mapped_column(String(16), default="")
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<FlightPriceSnapshot {self.route} {self.date} ¥{self.min_price}>"
