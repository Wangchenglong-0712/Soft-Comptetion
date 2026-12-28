"""全局枚举：委托单/事件/决策卡/回执的状态与类别。

存储与 API JSON 统一使用枚举的 value（小写蛇形），与《docs/设计方案.md》§5 对齐。
"""

from enum import Enum


class OrderCategory(str, Enum):
    """委托单类别。"""

    TICKET = "ticket"          # 票务（展览/演出等）
    RESTAURANT = "restaurant"  # 餐厅等位
    FLIGHT = "flight"          # 机票降价
    OTHER = "other"


class OrderStatus(str, Enum):
    """委托单状态机（迁移规则见 app/engines/state_machine.py）。

    DRAFT      草稿：解析完成，待用户确认生效
    WATCHING   蹲守中：监视引擎持续匹配事件
    TRIGGERED  已触发：决策卡已推送，等待用户确认
    EXECUTING  执行中：用户已确认，正在官方渠道下单
    AWAITING_PAYMENT 待付款：真实链接已锁定意向价，等用户到官方页面付款（不代付）
    EXECUTED   已成交（终态）
    EXPIRED    有效期到，自动放弃（终态）
    CANCELLED  用户主动终止（终态）
    """

    DRAFT = "draft"
    WATCHING = "watching"
    TRIGGERED = "triggered"
    EXECUTING = "executing"
    AWAITING_PAYMENT = "awaiting_payment"
    EXECUTED = "executed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class NotifyPolicy(str, Enum):
    """通知策略。合规要求默认 ASK_FIRST：先问用户，绝不静默下单。"""

    ASK_FIRST = "ask_first"


class EventSource(str, Enum):
    """事件来源服务。"""

    TICKET = "ticket"
    RESTAURANT = "restaurant"
    FLIGHT = "flight"
    SCALPER = "scalper"  # 黄牛/骗子来源（演示拦截用）


class EventChannel(str, Enum):
    """事件渠道：只允许官方渠道成交，非官方一律拦截。"""

    OFFICIAL = "official"
    UNOFFICIAL = "unofficial"


class EventType(str, Enum):
    """事件类型。"""

    REFUND = "refund"            # 退票出现
    VACANCY = "vacancy"          # 空位出现
    PRICE_DROP = "price_drop"    # 降价出现


class SourceCircuitState(str, Enum):
    """数据源熔断状态机：closed 正常 → open 暂停 → half_open 单次试探。"""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CardStatus(str, Enum):
    """决策卡状态。"""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ReceiptAction(str, Enum):
    """回执动作：全链路留痕，审计的粒度。"""

    CREATED = "created"      # 委托单创建（草稿）
    ACTIVATED = "activated"  # 用户确认，委托单生效进入蹲守
    MATCHED = "matched"     # 监视引擎命中事件
    NOTIFIED = "notified"   # 决策卡推送成功
    CONFIRMED = "confirmed"  # 用户一键确认
    PRICE_LOCKED = "price_locked"  # 真实链接单：已锁定意向价，等用户去官方页面付款
    PAYMENT_CONFIRMED = "payment_confirmed"  # 用户标记已付款
    PAYMENT_ABANDONED = "payment_abandoned"  # 用户没付款，回蹲守继续盯
    EXECUTED = "executed"   # 官方渠道执行完成（含订单号）
    UPDATED = "updated"     # 委托单被更新（条件变化自动改量 / 用户一句话改单）
    REJECTED = "rejected"    # 用户拒绝决策卡
    EXPIRED = "expired"     # 有效期到，自动放弃
    BLOCKED = "blocked"     # 规则引擎拦截（黄牛/超预算等），不打扰用户
    CANCELLED = "cancelled"  # 用户终止委托
    EXECUTION_FAILED = "execution_failed"  # 官方渠道执行失败，回蹲守
    CARD_EXPIRED = "card_expired"  # 决策卡确认窗口超时，自动释放回蹲
    PAYMENT_CHANGE_NOTICE = "payment_change_notice"  # 待付款期间报价/余票/官方链接变化提醒
    PAYMENT_EXPIRING = "payment_expiring"  # 待付款到期前催办提醒
    TRIP_REMINDER = "trip_reminder"  # 出行提醒助手：清单生成 / 订票成功 / 出发前提醒已推送
    AI_ACTION = "ai_action"  # AI 在「助手代办」授权下自主完成的可逆小事（可撤销）
    AI_ACTION_UNDONE = "ai_action_undone"  # 用户撤销了 AI 可逆小代办
    DATA_DELETED = "data_deleted"  # 用户行使数据主权：删除本人全部业务数据（仅保留匿名清理审计）
