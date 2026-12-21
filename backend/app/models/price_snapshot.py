"""价格快照：每次真实巡检记录同航线同日期的最低有座价，用于价格趋势与“近 7 天最低”判断。

``price_basis`` 区分价格口径：``final`` = 含税估算价（票面价 + 机场建设费 + 燃油附加费），
``ticket`` = 旧数据或关闭含税开关时仅票面价；趋势/近 7 天最低只比较同一口径的数据。
"""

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
    min_price: Mapped[int] = mapped_column(Integer, comment="当日最低有座价（元；优先直飞，口径见 price_basis）")
    flight_no: Mapped[str] = mapped_column(String(16), default="")
    price_basis: Mapped[str] = mapped_column(
        String(16), default="final", comment="价格口径：final=含税估算价 / ticket=仅票面价（旧数据）"
    )
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<FlightPriceSnapshot {self.route} {self.date} ¥{self.min_price}>"
