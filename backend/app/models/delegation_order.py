"""候补委托单：用户一句话委托经 AI 解析后的结构化产物（设计方案 §2.2）。

金额字段单位为「元（人民币整数）」；库内时间为 naive UTC。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.enums import NotifyPolicy, OrderCategory, OrderStatus

from .base import Base, now_utc, str_enum

if TYPE_CHECKING:
    from .decision_card import DecisionCard
    from .receipt import Receipt


class DelegationOrder(Base):
    """候补委托单。"""

    __tablename__ = "delegation_orders"
    # 监视引擎每来一个事件要按「状态 + 类别」取候选单：联合索引避免扫全表
    __table_args__ = (Index("ix_orders_status_category", "status", "category"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), default="u_demo", index=True)
    target: Mapped[str] = mapped_column(String(256), comment="蹲守目标，如 周六·梵高光影艺术展")
    category: Mapped[OrderCategory] = mapped_column(str_enum(OrderCategory))
    conditions: Mapped[dict] = mapped_column(JSON, default=dict, comment="日期/时段等附加条件")
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    budget_max: Mapped[int | None] = mapped_column(Integer, comment="单件预算上限（元）；为空表示不限预算")
    alternatives: Mapped[list] = mapped_column(JSON, default=list, comment="替代选项")
    valid_until: Mapped[datetime] = mapped_column(DateTime, comment="有效期（UTC naive）")
    notify_policy: Mapped[NotifyPolicy] = mapped_column(
        str_enum(NotifyPolicy), default=NotifyPolicy.ASK_FIRST
    )
    # AI 分级授权：assist=允许 AI 自主完成可逆小事（默认，AI 主导）；advise=只提醒/建议
    # 改单/确认决策卡/付款/发消息始终需本人确认，不随授权档位放开
    ai_autonomy: Mapped[str] = mapped_column(
        String(16), default="assist", server_default="assist"
    )
    # 合规红线：默认只允许官方渠道（黄牛事件会被规则引擎拦截）
    allowed_channels: Mapped[list] = mapped_column(
        JSON, default=lambda: ["official"], comment="允许渠道"
    )
    status: Mapped[OrderStatus] = mapped_column(
        str_enum(OrderStatus), default=OrderStatus.DRAFT, index=True
    )
    # 真实巡检防重（持久化，重启不丢）：上次已通知价 + 哪一程（往返单 out/back）
    last_notified_price: Mapped[int | None] = mapped_column(
        Integer, comment="真实巡检上次已通知价；只有更低价才再提醒"
    )
    last_notified_leg: Mapped[str | None] = mapped_column(
        String(8), comment="上次通知的是哪一程（往返单 out/back，单程为空）"
    )
    # 防重价上下文：用于「同价新航班/新日期可再提醒」「错过的卡冷却后再提醒」
    last_notified_at: Mapped[datetime | None] = mapped_column(
        DateTime, comment="上次真实巡检通知时间（UTC naive）"
    )
    last_notified_date: Mapped[str | None] = mapped_column(
        String(16), comment="上次通知对应的出发日期"
    )
    last_notified_flight: Mapped[str | None] = mapped_column(
        String(16), comment="上次通知对应的航班号"
    )
    # 往返分程进度：{leg: 已付款张数}；单程为空（沿用 quantity 递减的旧语义）
    leg_progress: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="往返各程已付款张数 {out: n, back: n}"
    )
    # 付款闭环：真实链接单确认后进入「待付款」，暂存支付链接、金额、程与付款截止时间
    payment_url: Mapped[str | None] = mapped_column(String(512), comment="官方支付链接（待付款时）")
    payment_total: Mapped[int | None] = mapped_column(Integer, comment="待付款总金额（元）")
    payment_quantity: Mapped[int | None] = mapped_column(Integer, comment="本次锁定的数量")
    payment_leg: Mapped[str | None] = mapped_column(
        String(8), comment="本次待付款对应的程（往返单 out/back，单程为空）"
    )
    payment_deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime, comment="待付款截止时间（UTC naive）；超时自动释放回蹲守"
    )
    # 待付款期间行情监测状态（{price,url,available,flight_no,date,kind,notice}）
    payment_monitor_state: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="待付款期间最近一次观测到的报价/余票/链接状态"
    )
    payment_warned_at: Mapped[datetime | None] = mapped_column(
        DateTime, comment="待付款到期前催办已发送时间（幂等）"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    cards: Mapped[list["DecisionCard"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    receipts: Mapped[list["Receipt"]] = relationship(back_populates="order")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<DelegationOrder #{self.id} {self.status.value} {self.target}>"
