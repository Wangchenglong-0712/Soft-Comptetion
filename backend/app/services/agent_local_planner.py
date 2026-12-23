"""本地端侧智能体规划器：无云端模型/云端失败时的降级路径（零网络）。

不是把流程写死成模板，而是按「理解意图 → 选择工具 → 观察结果 → 组织回答」的
最小规划循环运行在同一套工具注册表上；与云端路径共享权限、护栏、轨迹与待确认方案。
"""

from __future__ import annotations

import re
from typing import Any

from app.services.agent_runtime import AgentEngine, AgentRunState, AgentTool
from app.services.local_ai import LocalAIEngine

VERSION = "ww-local-agent-planner-v1"

_UPDATE_KEYWORDS = (
    "改成",
    "改到",
    "改为",
    "修改",
    "预算改",
    "换到",
    "换成",
    "调到",
    "调成",
    "不要直飞",
    "只要直飞",
    "不限时段",
    "不限舱等",
    "不限航司",
    "不限航班",
    "回程改",
    "删除条件",
    "去掉条件",
)
_CREATE_VERBS = (
    "帮我蹲",
    "帮我盯",
    "帮我蹲守",
    "我想蹲",
    "想蹲",
    "新建委托",
    "创建委托",
    "蹲个",
    "蹲一张",
    "帮我找个",
)
_FORECAST_KEYWORDS = ("预测", "时机", "什么时候买", "还会降", "买点", "forecast", "值不值得等")
_FARE_PROBE_KEYWORDS = (
    "模拟下单",
    "核价",
    "真实费用",
    "实际费用",
    "真实总价",
    "到手价",
    "实付",
    "税费",
    "基建",
    "机建",
    "燃油附加费",
    "燃油费",
    "下单看",
    "总共多少钱",
)
_INSIGHT_KEYWORDS = ("体检", "为什么没蹲到", "蹲不到", "放宽", "what-if", "whatif", "洞察", "等待体检")
_TREND_KEYWORDS = ("走势", "趋势", "历史价", "价格曲线", "价格趋势")
_TRIP_KEYWORDS = ("行程", "规划", "攻略", "怎么去", "玩什么", "值机")
_REMINDER_KEYWORDS = ("清单", "带什么", "出行提醒", "要准备", "收拾", "提醒")
_SHARE_KEYWORDS = ("搭子", "共享", "共识", "投票", "成员", "协调", "让步", "协商")
_SHARE_MEDIATE_KEYWORDS = (
    "协调",
    "让步",
    "怎么协调",
    "冲突",
    "不一致",
    "协商",
    "撮合",
    "有人不同意",
)
_SHARE_APPLY_KEYWORDS = ("应用共识", "按共识", "按大家", "采纳共识", "按搭子", "按成员", "应用一下")
_HISTORY_KEYWORDS = (
    "上次",
    "上一次",
    "历史记录",
    "历史行程",
    "历史委托",
    "以前的",
    "之前",
    "过去",
    "还记得",
    "买过",
    "去过",
    "花了多少",
    "哪次",
    "最便宜的一次",
    "之前的对话",
    "之前说过",
)
_CARD_KEYWORDS = ("决策卡", "待确认", "要不要买", "值得买", "能买吗", "该确认", "值得确认", "要确认吗")
_CANCEL_KEYWORDS = ("取消委托", "取消蹲守", "取消掉", "帮我取消", "不要蹲了", "停止盯", "停止蹲", "删掉委托", "结束委托")
_ACTIVATE_KEYWORDS = ("开始盯", "启动委托", "激活委托", "确认委托")
_LIST_KEYWORDS = ("我的委托", "我的订单", "查看委托", "查委托", "委托列表", "订单列表", "我的蹲守")
_HELP_KEYWORDS = ("帮助", "help", "你能做什么", "怎么用", "有什么功能", "使用说明", "?", "？")
_GREETING_KEYWORDS = ("你好", "您好", "hi", "hello", "在吗", "嗨")

_STATUS_LABELS = {
    "draft": "草稿",
    "watching": "蹲守中",
    "triggered": "待确认",
    "executing": "执行中",
    "awaiting_payment": "待付款",
    "executed": "已成交",
    "cancelled": "已取消",
    "expired": "已过期",
    "failed": "失败",
}
_ACTIVE_STATUSES = {"draft", "watching", "triggered", "executing", "awaiting_payment"}

_ORDER_ID_RE = re.compile(r"(?:#|订单\s*#?|委托\s*#?|单号\s*#?|第\s*)(\d{1,6})")


def _status_label(value: str | None) -> str:
    return _STATUS_LABELS.get(str(value or ""), str(value or ""))


def _format_orders_reply(orders: list[dict]) -> str:
    if not orders:
        return "你还没有委托。可以发送「帮我蹲 明天福州飞成都 预算800 两张」试试。"
    lines = []
    for item in orders[:6]:
        budget = f"预算¥{item.get('budget_max')}" if item.get("budget_max") is not None else "不限预算"
        date = item.get("date") or "日期待定"
        lines.append(
            f"#{item.get('id')} [{_status_label(item.get('status'))}] {item.get('target')} · "
            f"{date} · {item.get('quantity')}张 · {budget}"
        )
    if len(orders) > 6:
        lines.append(f"……共 {len(orders)} 个，仅显示最近 6 个")
    return "你当前的委托：\n" + "\n".join(lines)


def _forecast_reply(order_id: int, forecast: dict) -> str:
    disclaimer = forecast.get("disclaimer") or "基于历史报价统计估算，不构成价格保证"
    if not forecast.get("sufficient_data"):
        return (
            f"委托 #{order_id} 时机预测：历史样本不足（已采集 {forecast.get('sample_count') or 0} 条），"
            f"暂时不给出买/等判断，建议继续盯守积累样本。\n提示：{disclaimer}"
        )
    parts = [
        f"委托 #{order_id} 时机预测：{forecast.get('recommendation_label')}"
        f"（时机评分 {forecast.get('buy_score')}/100）。"
    ]
    price = forecast.get("current_price")
    if price is not None:
        line = f"当前估算价 ¥{price}"
        if forecast.get("history_low") is not None:
            line += f"，历史低位 ¥{forecast.get('history_low')}"
        if forecast.get("history_median") is not None:
            line += f"，历史中位 ¥{forecast.get('history_median')}"
        parts.append(line + "。")
    trend = forecast.get("trend") or {}
    if trend.get("change_pct") is not None:
        parts.append(f"趋势约 {trend.get('change_pct')}%/天（{trend.get('direction')}）。")
    if forecast.get("narrative"):
        parts.append(str(forecast["narrative"]))
    parts.append(f"提示：{disclaimer}。")
    return "\n".join(parts)


def _fare_probe_reply(order_id: int, probe: dict) -> str:
    source_label = probe.get("fare_source_label") or "费用估算"
    lines = [
        f"委托 #{order_id} AI 模拟下单核价：{source_label}。",
        f"票面价 ¥{probe.get('ticket_price')} + 机场建设费 ¥{probe.get('airport_fee')} + 燃油附加费 ¥{probe.get('fuel_surcharge')}"
        + (f" + 境外/其他税费 ¥{probe.get('tax')}" if probe.get("tax") else "")
        + f" = ¥{probe.get('price_per_person')}/人。",
        f"共 {probe.get('quantity')} 张/人份，合计约 ¥{probe.get('total_price')}"
        + (f"（{probe.get('flight_no')}）" if probe.get("flight_no") else "")
        + "。",
    ]
    if probe.get("needs_login"):
        lines.append("官方下单页要求登录后才能看到精准结算价，智能体没有绕过登录；本次为可解释估算。")
    if probe.get("fallback_reason"):
        lines.append(f"AI 估算降级原因：{str(probe.get('fallback_reason'))[:80]}。")
    steps = probe.get("steps") or []
    if steps:
        names = " → ".join(str(step.get("name") or "plan") for step in steps[:5])
        lines.append(f"核价轨迹：{names}。")
    lines.append(f"提示：{probe.get('disclaimer') or '最终以飞猪官方结算页为准'}。")
    return "\n".join(lines)


def _insight_reply(order_id: int, insight: dict) -> str:
    disclaimer = insight.get("disclaimer") or "基于本地历史报价估算，不构成未来命中保证"
    lines = [f"委托 #{order_id} 等待体检：{insight.get('summary') or '暂无可分析历史'}"]
    recommendations = insight.get("recommendations") or []
    if recommendations:
        top = recommendations[0]
        if isinstance(top, dict) and top.get("title"):
            line = f"最值得考虑的放宽：{top.get('title')}"
            if top.get("hits") is not None:
                line += f"（历史预计可命中 {top.get('hits')} 次）"
            lines.append(line + "。")
    lines.append(f"提示：{disclaimer}。")
    return "\n".join(lines)


def _trend_reply(order_id: int, trend: dict) -> str:
    points = trend.get("points") or []
    if not points:
        return f"委托 #{order_id} 近 {trend.get('days')} 天暂无历史巡检价格，继续蹲守积累样本后再看。"
    return (
        f"委托 #{order_id} 近 {trend.get('days')} 天价格走势：最低 ¥{trend.get('low')}，"
        f"最新 ¥{trend.get('latest')}，共 {len(points)} 个采样点。"
    )


def _trip_reply(order_id: int, payload: dict) -> str:
    plan = payload.get("plan") or {}
    lines = [f"委托 #{order_id} 行程规划：{plan.get('summary') or ''}".strip()]
    timeline = plan.get("timeline") or []
    for item in timeline[:4]:
        if isinstance(item, dict):
            lines.append(f"· {item.get('time') or ''} {item.get('title') or ''}".strip())
    tips = [str(t) for t in (plan.get("tips") or []) if str(t).strip()]
    if tips:
        lines.append("建议：" + "；".join(tips[:2]))
    lines.append(f"提示：{payload.get('disclaimer') or '以官方最新信息为准'}。")
    return "\n".join(lines)


def _reminder_reply(order_id: int, reminder: dict) -> str:
    total = reminder.get("total") or 0
    done = reminder.get("done") or 0
    items = reminder.get("items") or []
    pending = [str(item.get("title")) for item in items if not item.get("done")]
    lines = [f"委托 #{order_id} 出行清单：已准备 {done}/{total} 项。"]
    if reminder.get("weather"):
        lines.append(f"目的地天气：{reminder.get('weather')}。")
    if pending:
        lines.append("还没准备：" + "、".join(pending[:5]) + ("……" if len(pending) > 5 else "") + "。")
    elif total:
        lines.append("清单项已全部准备完成。")
    return "\n".join(lines)


def _cards_reply(cards: list[dict]) -> str:
    if not cards:
        return "当前没有待你确认的决策卡。蹲到符合条件时我会第一时间提醒你。"
    lines = ["你目前有待确认的决策卡（必须由你本人在倒计时内确认，AI 不会替你确认或购买）："]
    for card in cards[:3]:
        minutes = max(0, round(int(card.get("remaining_seconds") or 0) / 60))
        lines.append(
            f"· 决策卡 #{card.get('id')} {card.get('title')} ¥{card.get('price')} × {card.get('quantity')}，"
            f"约剩 {minutes} 分钟，{card.get('order_target') or ''}".rstrip("，")
        )
    lines.append("想分析某张卡，可以说「分析决策卡 #id」或让我结合时机预测看看。")
    return "\n".join(lines)


def _mediate_reply(order_id: int, mediation: dict) -> str:
    lines = [f"委托 #{order_id} 搭子协调：{mediation.get('headline') or mediation.get('stance_label') or ''}".strip()]
    if mediation.get("summary"):
        lines.append(str(mediation["summary"]))
    impacts = mediation.get("member_impacts") or []
    for item in impacts[:4]:
        if isinstance(item, dict):
            lines.append(f"· {item.get('display_name')}：{item.get('impact')}")
    suggestions = mediation.get("suggestions") or []
    for item in suggestions[:3]:
        lines.append(f"建议：{item}")
    lines.append(f"提示：{mediation.get('disclaimer') or 'AI 只给建议，改单需发起人本人确认；不代付、不自动下单'}。")
    return "\n".join(lines)


def _history_reply(payload: dict) -> str:
    results = payload.get("results") or []
    if not results:
        return (
            "你的本地历史记录里暂时没有找到相关内容。\n"
            "（只检索你自己的委托/回执/决策卡/行程/会话，不调用云端、不查看他人数据）"
        )
    labels = {
        "order": "委托",
        "receipt": "回执",
        "card": "决策卡",
        "trip_plan": "行程",
        "agent_session": "会话",
    }
    lines = [f"在本地历史中找到 {len(results)} 条相关记录（只读、不调用云端）："]
    for item in results[:5]:
        label = labels.get(str(item.get("type")), str(item.get("type") or "记录"))
        lines.append(
            f"· [{label}] {item.get('title') or ''}"
            + (f"：{item.get('snippet')}" if item.get("snippet") else "")
        )
    lines.append("提示：仅检索你自己的本地历史数据；如需处理请在对应委托上操作，我不会自动改单或下单。")
    return "\n".join(lines)


def _share_reply(order_id: int, share: dict) -> str:
    members = share.get("members") or []
    consensus = share.get("consensus") or {}
    lines = [
        f"委托 #{order_id} 共享码 {share.get('code')}：当前 {len(members)} 位成员，"
        f"你的角色是 {share.get('viewer_role')}。"
    ]
    if consensus.get("budget_max") is not None:
        lines.append(f"共识预算上限 ¥{consensus.get('budget_max')}。")
    conflicts = consensus.get("conflicts") or []
    if conflicts:
        lines.append("需要协调：" + "；".join(str(c) for c in conflicts[:3]) + "。")
    elif consensus.get("needs_update"):
        lines.append("成员偏好已有一致结论，可由发起人确认后应用。")
    else:
        lines.append("当前共识与委托条件一致，无需改单。")
    lines.append("提示：多人共识仅作为建议，由发起人在用户端确认后才会应用。")
    return "\n".join(lines)


def _order_detail_reply(order: dict) -> str:
    parts = [
        f"委托 #{order.get('id')}「{order.get('target')}」：{_status_label(order.get('status'))}。",
        f"日期：{order.get('date') or '日期待定'}；数量：{order.get('quantity')} 张；",
        (
            f"预算：¥{order.get('budget_max')}；"
            if order.get("budget_max") is not None
            else "预算：不限；"
        ),
    ]
    extra = []
    for label, key in (("时段", "time_pref"), ("舱等", "cabin"), ("航司", "airline"), ("航班号", "flight_no")):
        if order.get(key):
            extra.append(f"{label} {order.get(key)}")
    if str(order.get("direct_only") or "") == "true":
        extra.append("只要直飞")
    if extra:
        parts.append("、".join(extra) + "。")
    if order.get("valid_until_local"):
        parts.append(f"有效期至 {order.get('valid_until_local')}。")
    card = order.get("latest_card")
    if isinstance(card, dict):
        parts.append(f"最近决策卡：{card.get('title')} ¥{card.get('price')}（{_status_label(card.get('status'))}）。")
    return "\n".join(parts)


_HELP_TEXT = (
    "我是望航智能体，可以帮你：查委托、生成新委托/改单/取消/开始盯守方案（需你确认）、"
    "看待确认决策卡、预测最佳蹲守时机、做等待体检（为什么没蹲到/放宽什么条件更划算）、看价格走势、"
    "AI 模拟下单核价（只读打开官方下单页核对真实费用/税费，需登录时回退可解释估算）、"
    "规划行程、看出行清单、协调搭子共识（AI 搭子协调员解释冲突与让步建议）、"
    "翻本地历史记忆（上次/历史委托/付款/行程/对话，只查你自己的数据）。\n"
    "试试：「我的委托」「模拟下单看下 #1 的真实费用」「预测一下 #1 的时机」「我上次福州飞成都的委托是什么」「帮我蹲 明天福州飞成都 预算800 两张」。\n"
    "我只给建议与待确认方案，不会代付、自动下单或替你确认决策卡。"
)


class LocalAgentPlanner:
    """面向同一工具注册表的本地最小规划器（无网络，稳定可测）。"""

    def __init__(
        self,
        engine: AgentEngine,
        *,
        local_engine: LocalAIEngine | None = None,
    ) -> None:
        self._engine = engine
        self._local = local_engine or LocalAIEngine()

    def run(
        self,
        *,
        text: str,
        tools: dict[str, AgentTool],
        state: AgentRunState,
        channel: str = "api",
        workflow: str = "concierge",
        last_order_id: int | None = None,
    ) -> dict:
        text = (text or "").strip()
        lowered = text.lower()
        intent: dict[str, Any] = {}
        try:
            intent = self._local.predict_intent(text)
        except Exception:  # noqa: BLE001
            intent = {}
        intent_label = str(intent.get("intent") or "other")
        context_updates: dict[str, Any] = {}

        def call(name: str, args: dict) -> tuple[bool, Any]:
            tool = tools.get(name)
            if tool is None:
                return False, f"工具不可用或不在当前工作流权限内: {name}"
            if state.tool_calls >= self._engine.max_tool_calls:
                return False, "本轮工具调用次数已达上限"
            return self._engine.invoke_tool(tool, args, state)

        def finish(
            reply: str,
            *,
            status: str = "completed",
            needs_input: bool = False,
            questions: list[str] | None = None,
        ) -> dict:
            self._engine.record_final(state, reply)
            result = {
                "reply": reply,
                "status": status,
                "mode": "local",
                "model": VERSION,
                "observations_text": state.observation_text(),
                "context_updates": context_updates,
                "needs_input": needs_input,
                "intent": intent_label,
            }
            if questions:
                result["questions"] = questions
            return result

        def extract_order_id() -> int | None:
            match = _ORDER_ID_RE.search(text)
            return int(match.group(1)) if match else None

        def resolve_order(
            *,
            prefer: str | None = None,
            allow_last: bool = True,
        ) -> tuple[dict | None, str | None]:
            explicit = extract_order_id()
            if explicit is not None:
                ok, data = call("get_order", {"order_id": explicit})
                if ok and isinstance(data, dict) and isinstance(data.get("order"), dict):
                    order = data["order"]
                    context_updates["last_order_id"] = order.get("id")
                    return order, None
                error = data.get("error") if isinstance(data, dict) else str(data)
                return None, str(error or f"委托 #{explicit} 不存在或不属于当前用户")
            ok, data = call("list_orders", {"limit": 20})
            if not ok or not isinstance(data, dict):
                return None, f"查询委托失败：{data}"
            orders = [item for item in (data.get("orders") or []) if isinstance(item, dict)]
            if prefer in ("flight", "booked", "share", "active", "draft"):
                candidates = [
                    item for item in orders if item.get("category", "flight") == "flight"
                ]
                if prefer == "booked":
                    candidates = [item for item in candidates if item.get("status") == "executed"]
                elif prefer == "active":
                    candidates = [
                        item for item in candidates if item.get("status") in _ACTIVE_STATUSES
                    ]
                elif prefer == "draft":
                    candidates = [item for item in candidates if item.get("status") == "draft"]
                elif prefer == "share":
                    candidates = [
                        item for item in candidates if item.get("status") in _ACTIVE_STATUSES
                    ]
            else:
                candidates = orders
            if not candidates:
                if prefer == "booked":
                    return None, "你还没有已成交的机票委托，出行清单会在订票成功后生成。"
                return None, "你还没有符合条件的委托。可以先说：帮我蹲 明天福州飞成都 预算800 两张"
            if allow_last and last_order_id is not None:
                for item in candidates:
                    if item.get("id") == last_order_id:
                        context_updates["last_order_id"] = last_order_id
                        return item, None
            if len(candidates) == 1:
                context_updates["last_order_id"] = candidates[0].get("id")
                return candidates[0], None
            listing = "、".join(
                f"#{item.get('id')} {item.get('target')}" for item in candidates[:4]
            )
            return (
                None,
                f"你有 {len(candidates)} 个符合条件的委托：{listing}。"
                "请带上单号再问我，例如「预测 #3 的时机」。",
            )

        # ================= 飞书机器人工作流 =================
        if channel == "feishu" or workflow == "bot":
            if any(keyword in lowered for keyword in _HELP_KEYWORDS) or text in ("帮助",):
                return finish(
                    "可用命令：\n"
                    "· 我的委托\n"
                    "· 帮我蹲 <一句话条件>（例如：帮我蹲 明天福州飞成都 预算800 两张）\n"
                    "· 确认 <单号> / 取消 <单号>\n"
                    "也可以自然语言问我：预测 #1 的时机、为什么没蹲到、看出行清单。\n"
                    "（AI 只创建草稿与提醒，不代付、不自动下单；确认/取消请用上方明确命令）"
                )
            if any(keyword in text for keyword in _LIST_KEYWORDS) or text in ("委托", "订单", "列表"):
                ok, data = call("list_orders", {"limit": 8})
                if not ok:
                    return finish(f"查询失败：{data}")
                return finish(_format_orders_reply(data.get("orders") or []))
            if any(keyword in text for keyword in _CARD_KEYWORDS) and "list_pending_cards" in tools:
                ok, data = call("list_pending_cards", {"limit": 5})
                return finish(_cards_reply(data.get("cards") or []) if ok else f"查询失败：{data}")
            if any(keyword in lowered for keyword in _FARE_PROBE_KEYWORDS) and "probe_fare_total" in tools:
                order, error = resolve_order(prefer="flight")
                if error or order is None:
                    return finish(error or "未找到委托")
                ok, data = call("probe_fare_total", {"order_id": order["id"]})
                if not ok:
                    return finish(f"核价失败：{data}")
                return finish(_fare_probe_reply(order["id"], data.get("probe") or {}))
            if any(keyword in text for keyword in _TREND_KEYWORDS):
                order, error = resolve_order(prefer="flight")
                if error or order is None:
                    return finish(error or "未找到委托")
                ok, data = call("get_price_trend", {"order_id": order["id"]})
                return finish(
                    _trend_reply(order["id"], data.get("trend") or {}) if ok else f"查询失败：{data}"
                )
            if any(keyword in text for keyword in _SHARE_KEYWORDS) and "mediate_share_consensus" in tools:
                order, error = resolve_order(prefer="share")
                if error or order is None:
                    return finish(error or "未找到共享委托")
                ok, data = call("mediate_share_consensus", {"order_id": order["id"]})
                if not ok:
                    return finish(f"搭子协调分析失败：{data}")
                return finish(_mediate_reply(order["id"], data.get("mediation") or {}))
            if any(keyword in text for keyword in _HISTORY_KEYWORDS) and "search_my_history" in tools:
                ok, data = call("search_my_history", {"query": text[:200], "limit": 5})
                if not ok:
                    return finish(f"本地历史检索失败：{data}")
                return finish(_history_reply(data if isinstance(data, dict) else {}))
            if any(keyword in lowered for keyword in _INSIGHT_KEYWORDS):
                order, error = resolve_order(prefer="flight")
                if error or order is None:
                    return finish(error or "未找到委托")
                ok, data = call("get_wait_insight", {"order_id": order["id"]})
                return finish(
                    _insight_reply(order["id"], data.get("insight") or {}) if ok else f"分析失败：{data}"
                )
            if any(keyword in lowered for keyword in _FORECAST_KEYWORDS):
                order, error = resolve_order(prefer="flight")
                if error or order is None:
                    return finish(error or "未找到委托")
                ok, data = call("get_price_forecast", {"order_id": order["id"]})
                return finish(
                    _forecast_reply(order["id"], data.get("forecast") or {}) if ok else f"预测失败：{data}"
                )
            if any(keyword in text for keyword in _TRIP_KEYWORDS):
                order, error = resolve_order(prefer="flight")
                if error or order is None:
                    return finish(error or "未找到委托")
                ok, data = call("plan_trip", {"order_id": order["id"], "notes": ""})
                return finish(
                    _trip_reply(order["id"], data.get("trip_plan") or {}) if ok else f"规划失败：{data}"
                )
            if any(keyword in text for keyword in _REMINDER_KEYWORDS):
                order, error = resolve_order(prefer="booked")
                if error or order is None:
                    return finish(error or "未找到已成交委托")
                ok, data = call("get_trip_reminder", {"order_id": order["id"]})
                return finish(
                    _reminder_reply(order["id"], data.get("reminder") or {}) if ok else f"查询失败：{data}"
                )
            create_signal = any(keyword in text for keyword in _CREATE_VERBS) or (
                any(keyword in text for keyword in ("蹲", "盯", "机票", "航班"))
                and any(keyword in text for keyword in ("帮我", "预算", "往返", "一张", "两张", "几张"))
            )
            if create_signal and "create_order_draft" in tools:
                ok, data = call("create_order_draft", {"text": text})
                if not ok:
                    return finish(f"创建失败：{data}")
                if isinstance(data, dict) and data.get("created"):
                    return finish(
                        str(data.get("reply_hint") or f"已创建委托草稿 #{data.get('order_id')}：{data.get('target')}"),
                        status="completed",
                    )
                questions = "；".join(data.get("questions") or []) if isinstance(data, dict) else ""
                reason = data.get("reason") if isinstance(data, dict) else str(data)
                return finish(
                    f"{reason or '信息不足，暂时无法创建草稿'}\n{questions or '请补充航线和日期后再试。'}\n"
                    "示例：帮我蹲 明天福州飞成都 预算800 两张",
                    needs_input=True,
                )
            return finish(
                "没听懂。发送「帮助」查看可用命令，或直接说「帮我蹲 明天福州飞成都 预算800 两张」。"
            )

        # ================= 用户端 / API 综合智能体 =================
        is_update = any(keyword in text for keyword in _UPDATE_KEYWORDS) and not any(
            verb in text for verb in ("帮我蹲", "帮我盯", "新建委托", "创建委托")
        )
        is_forecast = any(keyword in lowered for keyword in _FORECAST_KEYWORDS)
        is_fare_probe = any(keyword in lowered for keyword in _FARE_PROBE_KEYWORDS)
        is_insight = any(keyword in lowered for keyword in _INSIGHT_KEYWORDS)
        is_trend = any(keyword in text for keyword in _TREND_KEYWORDS)
        is_trip = any(keyword in text for keyword in _TRIP_KEYWORDS)
        is_reminder = any(keyword in text for keyword in _REMINDER_KEYWORDS)
        is_share = any(keyword in text for keyword in _SHARE_KEYWORDS)
        is_share_mediate = is_share and any(
            keyword in text for keyword in _SHARE_MEDIATE_KEYWORDS
        )
        is_share_apply = is_share and any(
            keyword in text for keyword in _SHARE_APPLY_KEYWORDS
        )
        is_cards = any(keyword in text for keyword in _CARD_KEYWORDS)
        is_list = any(keyword in text for keyword in _LIST_KEYWORDS)
        is_cancel = any(keyword in text for keyword in _CANCEL_KEYWORDS) or (
            text.startswith(("取消", "终止"))
            and not any(verb in text for verb in ("取消关注",))
        )
        is_activate = any(keyword in text for keyword in _ACTIVATE_KEYWORDS)
        is_history = (
            "search_my_history" in tools
            and any(keyword in text for keyword in _HISTORY_KEYWORDS)
            and not (
                is_forecast
                or is_fare_probe
                or is_insight
                or is_trend
                or is_trip
                or is_reminder
                or is_share
                or is_update
                or is_cancel
                or is_activate
            )
        )
        is_help = any(keyword in lowered for keyword in _HELP_KEYWORDS)
        is_greeting = lowered in {kw.lower() for kw in _GREETING_KEYWORDS} or any(
            lowered.startswith(kw) for kw in ("你好", "您好", "hi", "hello")
        )
        explicit_id = extract_order_id()
        is_detail = (
            explicit_id is not None
            and not (
                is_forecast
                or is_fare_probe
                or is_insight
                or is_trend
                or is_trip
                or is_reminder
                or is_share
                or is_history
                or is_update
                or is_cancel
                or is_activate
            )
            and any(keyword in text for keyword in ("查", "详情", "看看", "状态", "怎么样", "是什么", "委托", "订单", "#"))
        )
        explicit_create = any(verb in text for verb in _CREATE_VERBS)
        route_like = bool(re.search(r"[\u4e00-\u9fa5]{2,6}(?:到|至|飞|-|—)[\u4e00-\u9fa5]{2,6}", text))
        create_hint = (
            not is_update
            and not (is_forecast or is_fare_probe or is_insight or is_trend or is_trip or is_reminder or is_share or is_history or is_list)
            and (
                explicit_create
                or (
                    intent_label == "create"
                    and any(keyword in text for keyword in ("机票", "航班", "飞", "往返", "蹲", "盯"))
                )
                or (
                    route_like
                    and any(keyword in text for keyword in ("预算", "张", "机票", "航班", "往返"))
                    and not any(keyword in text for keyword in ("预测", "体检", "走势", "清单"))
                )
            )
        )

        if is_help:
            return finish(_HELP_TEXT)
        if is_greeting and len(text) <= 12:
            return finish("你好！我是望航智能体，可以帮你查委托、蹲机票、看时机预测、做等待体检、规划行程。\n" + _HELP_TEXT)
        if is_cards and "list_pending_cards" in tools:
            ok, data = call("list_pending_cards", {"limit": 5})
            if not ok:
                return finish(f"查询失败：{data}")
            return finish(_cards_reply(data.get("cards") or []))
        if is_history:
            ok, data = call("search_my_history", {"query": text[:200], "limit": 5})
            if not ok:
                return finish(f"本地历史检索失败：{data}")
            return finish(_history_reply(data if isinstance(data, dict) else {}))
        if is_list and not explicit_id:
            ok, data = call("list_orders", {"limit": 8})
            if not ok:
                return finish(f"查询失败：{data}")
            return finish(_format_orders_reply(data.get("orders") or []))
        if is_detail and explicit_id is not None:
            ok, data = call("get_order", {"order_id": explicit_id})
            if not ok:
                return finish(f"查询失败：{data}")
            order = data.get("order") or {}
            context_updates["last_order_id"] = order.get("id")
            return finish(_order_detail_reply(order))
        if is_forecast:
            order, error = resolve_order(prefer="flight")
            if error or order is None:
                return finish(error or "未找到委托")
            ok, data = call("get_price_forecast", {"order_id": order["id"]})
            if not ok:
                return finish(f"时机预测失败：{data}")
            return finish(_forecast_reply(order["id"], data.get("forecast") or {}))
        if is_fare_probe:
            order, error = resolve_order(prefer="flight")
            if error or order is None:
                return finish(error or "未找到委托")
            ok, data = call("probe_fare_total", {"order_id": order["id"]})
            if not ok:
                return finish(f"核价失败：{data}")
            return finish(_fare_probe_reply(order["id"], data.get("probe") or {}))
        if is_insight:
            order, error = resolve_order(prefer="flight")
            if error or order is None:
                return finish(error or "未找到委托")
            ok, data = call("get_wait_insight", {"order_id": order["id"]})
            if not ok:
                return finish(f"等待体检失败：{data}")
            return finish(_insight_reply(order["id"], data.get("insight") or {}))
        if is_trend:
            order, error = resolve_order(prefer="flight")
            if error or order is None:
                return finish(error or "未找到委托")
            ok, data = call("get_price_trend", {"order_id": order["id"]})
            if not ok:
                return finish(f"价格走势查询失败：{data}")
            return finish(_trend_reply(order["id"], data.get("trend") or {}))
        if is_share:
            order, error = resolve_order(prefer="share")
            if error or order is None:
                return finish(error or "未找到委托")
            if is_share_mediate and "mediate_share_consensus" in tools:
                ok, data = call("mediate_share_consensus", {"order_id": order["id"]})
                if not ok:
                    return finish(f"搭子协调分析失败：{data}")
                return finish(_mediate_reply(order["id"], data.get("mediation") or {}))
            if is_share_apply:
                ok, data = call("propose_apply_share_consensus", {"order_id": order["id"]})
                if not ok:
                    return finish(f"生成共识改单方案失败：{data}")
                proposal = data.get("proposal") if isinstance(data, dict) else None
                if isinstance(proposal, dict):
                    return finish(
                        f"已生成搭子共识改单方案（待你确认）：{proposal.get('summary')}。\n"
                        "确认后才会按成员共识更新委托。",
                        status="proposed",
                    )
                return finish(
                    str(data.get("reason") or "当前无需改单"),
                    status="needs_input",
                    needs_input=True,
                )
            ok, data = call("get_share_consensus", {"order_id": order["id"]})
            if not ok:
                return finish(f"共享查询失败：{data}")
            return finish(_share_reply(order["id"], data.get("share") or {}))
        if is_reminder:
            order, error = resolve_order(prefer="booked")
            if error or order is None:
                return finish(error or "未找到已成交委托")
            ok, data = call("get_trip_reminder", {"order_id": order["id"]})
            if not ok:
                return finish(f"出行清单查询失败：{data}")
            return finish(_reminder_reply(order["id"], data.get("reminder") or {}))
        if is_trip:
            order, error = resolve_order(prefer="flight")
            if error or order is None:
                return finish(error or "未找到委托")
            notes = text[:300] if any(k in text for k in ("备注", "补充")) else ""
            ok, data = call("plan_trip", {"order_id": order["id"], "notes": notes})
            if not ok:
                return finish(f"行程规划失败：{data}")
            return finish(_trip_reply(order["id"], data.get("trip_plan") or {}))
        if is_cancel:
            order, error = resolve_order(prefer="active")
            if error or order is None:
                if error and "还没有符合条件的委托" in error:
                    return finish("你当前没有进行中的委托可以取消。")
                return finish(error or "未找到可取消的委托")
            ok, data = call("propose_cancel_order", {"order_id": order["id"]})
            if not ok:
                return finish(f"生成取消失败：{data}")
            proposal = data.get("proposal") if isinstance(data, dict) else None
            if isinstance(proposal, dict):
                context_updates["last_order_id"] = order["id"]
                return finish(
                    f"已生成取消方案（待你确认）：{proposal.get('summary')}。\n"
                    "确认后委托才会被取消；如不想取消可以点击忽略。",
                    status="proposed",
                )
            return finish(
                str(data.get("reason") or "该委托当前不能取消"),
                status="needs_input",
                needs_input=True,
            )
        if is_activate:
            order, error = resolve_order(prefer="draft")
            if error or order is None:
                return finish(error or "未找到草稿委托")
            ok, data = call("propose_activate_order", {"order_id": order["id"]})
            if not ok:
                return finish(f"生成开始盯守方案失败：{data}")
            proposal = data.get("proposal") if isinstance(data, dict) else None
            if isinstance(proposal, dict):
                context_updates["last_order_id"] = order["id"]
                return finish(
                    f"已生成开始盯守方案（待你确认）：{proposal.get('summary')}。\n"
                    "确认后才会激活并开始蹲守。",
                    status="proposed",
                )
            return finish(
                str(data.get("reason") or "该委托当前不能开始盯守"),
                status="needs_input",
                needs_input=True,
            )
        if is_update:
            order, error = resolve_order(prefer="active")
            if error or order is None:
                if error and "还没有符合条件的委托" in error:
                    return finish("你还没有可修改的委托。可以先说：帮我蹲 明天福州飞成都 预算800 两张")
                return finish(error or "未找到可修改的委托")
            ok, data = call(
                "propose_order_update", {"order_id": order["id"], "text": text}
            )
            if not ok:
                return finish(f"改单解析失败：{data}")
            proposal = data.get("proposal") if isinstance(data, dict) else None
            if isinstance(proposal, dict):
                context_updates["last_order_id"] = order["id"]
                return finish(
                    f"已生成改单方案（待你确认）：{proposal.get('summary')}。\n"
                    "确认后才会应用到委托；如果不对可以拒绝后换个说法。",
                    status="proposed",
                )
            questions = "；".join(data.get("questions") or []) if isinstance(data, dict) else ""
            reason = data.get("reason") if isinstance(data, dict) else str(data)
            return finish(
                f"{reason or '没听出要改什么'}。{questions or '可以这样说：预算改成 700、改到后天出发、只要直飞'}"
                f"（例如：把 #{order['id']} 的预算改成 700）",
                status="needs_input",
                needs_input=True,
            )
        if create_hint:
            ok, data = call("propose_create_order", {"text": text})
            if not ok:
                return finish(f"生成委托方案失败：{data}")
            proposal = data.get("proposal") if isinstance(data, dict) else None
            if isinstance(proposal, dict):
                return finish(
                    f"已生成委托方案（待你确认）：{proposal.get('summary')}。\n"
                    "确认后才会创建并开始盯守；信息有误可以拒绝后重新描述。",
                    status="proposed",
                )
            questions = "；".join(data.get("questions") or []) if isinstance(data, dict) else ""
            reason = data.get("reason") if isinstance(data, dict) else str(data)
            return finish(
                f"还需要补充信息：{reason or '关键条件缺失'}。"
                f"{questions or '请补充航线和日期'}\n示例：帮我蹲 明天福州飞成都 预算800 两张",
                status="needs_input",
                needs_input=True,
            )
        if intent_label == "query":
            ok, data = call("list_orders", {"limit": 8})
            if ok:
                return finish(_format_orders_reply(data.get("orders") or []))
        # 低置信度 / 无法归类：不硬猜，返回澄清问题（保留“没听懂”提示兼容旧文案）
        question_bank = [
            "你是想让我帮你盯机票、查委托，还是查看行程/时机预测？",
            "如果是盯机票，请补充航线和日期（例：帮我蹲 明天福州飞成都 预算800 两张）",
        ]
        reply = (
            "没听懂你的意思（意图置信度较低，我不硬猜）。可以试试：\n"
            "· 我的委托\n"
            "· 预测一下我这张委托的时机\n"
            "· 帮我蹲 明天福州飞成都 预算800 两张\n"
            "· 帮我把预算改成 700\n"
            "· 看看我的行程和出行清单"
        )
        return finish(
            reply,
            status="needs_input",
            needs_input=True,
            questions=question_bank,
        )


__all__ = ["LocalAgentPlanner", "VERSION"]
