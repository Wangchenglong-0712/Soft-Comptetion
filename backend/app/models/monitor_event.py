"""监视事件：外部服务事件流的持久化记录（含黄牛来源，用于拦截演示与审计）。"""

from datetime import datetime

from sqlalchemy import JSON, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.enums import EventChannel, EventSource, EventType

from .base import Base, now_utc, str_enum


class MonitorEvent(Base):
    __tablename__ = "monitor_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    source: Mapped[EventSource] = mapped_column(str_enum(EventSource))
    channel: Mapped[EventChannel] = mapped_column(str_enum(EventChannel))
    type: Mapped[EventType] = mapped_column(str_enum(EventType))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<MonitorEvent {self.event_id} {self.source.value}/{self.type.value}>"
