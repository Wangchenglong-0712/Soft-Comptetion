"""巡检日志：每次真实巡检对每条航线的查询留痕（查了什么、几班直达、最低价、命中几单）。"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class FlightPollLog(Base):
    __tablename__ = "flight_poll_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    route: Mapped[str] = mapped_column(String(64), default="")
    query_date: Mapped[str] = mapped_column(String(16), default="", comment="查询的出发日期")
    directs: Mapped[int] = mapped_column(Integer, default=0, comment="返回的直达航班数")
    min_price: Mapped[int | None] = mapped_column(Integer, comment="当日直飞最低价")
    hits: Mapped[int] = mapped_column(Integer, default=0, comment="本次触发提醒的委托数")
    failed: Mapped[bool] = mapped_column(Boolean, default=False, comment="数据源是否失败")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<FlightPollLog {self.route} {self.query_date} directs={self.directs}>"
