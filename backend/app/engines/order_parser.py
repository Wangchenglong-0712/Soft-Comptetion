"""委托单解析引擎：一句话 → 结构化委托单。

策略：DeepSeek LLM（JSON mode）优先；失败/超时/无效输出 → 规则模板兜底，演示永不中断。
输出 ParsedOrderSpec：valid_until 已换算为 naive UTC，可直接落库。
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.enums import OrderCategory
from app.services.clock import (
    end_of_day,
    local_to_utc,
    next_weekday,
    shanghai_now,
    weekday_char,
)
from app.services.llm_client import DeepSeekClient, LLMError

logger = logging.getLogger(__name__)

_NUM_CN = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_WEEKDAY_KEYS = "一二三四五六天日"  # index % 7 == date.weekday()
_DT_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d")


def _relative_days(text: str) -> int | None:
    """"明天/明晚/后天/后晚/X天后" 等变体 → 天数；无则 None。"""
    if "大后天" in text:
        return 3
    if "后天" in text or "后晚" in text or "后日" in text:
        return 2
    if "明" in text and any(k in text for k in ("明天", "明晚", "明早", "明日", "明午")):
        return 1
    m = re.search(r"(10|[1-9]|[一两二三四五六七八九])\s*天[后以]", text)
    if m:
        token = m.group(1)
        return _NUM_CN.get(token) if not token.isdigit() else int(token)
    return None


class ParsedOrderSpec(BaseModel):
    """解析产物（未落库）。valid_until 为 naive UTC；budget_max 为空表示不限预算。"""

    target: str
    category: OrderCategory = OrderCategory.OTHER
    conditions: dict[str, str] = Field(default_factory=dict)
    quantity: int | None = None
    budget_max: int | None = None
    alternatives: list[str] = Field(default_factory=list)
    valid_until: datetime | None = None
    follow_up_questions: list[str] = Field(default_factory=list)
    raw_text: str = ""
    parse_mode: Literal["llm", "rules"] = "rules"


def _system_prompt(today: date) -> str:
    sat = next_weekday(5, today).isoformat()
    fri = next_weekday(4, today).isoformat()
    return f"""你是「替你等」系统的委托单解析器，把用户的一句话委托解析成 JSON 候补委托单。
今天是 {today.isoformat()}（Asia/Shanghai，星期{weekday_char(today)}）。相对日期按此换算。

只输出 JSON 对象，字段如下：
- target: 蹲守目标本体，去掉日期/数量/票种等修饰词（示例: "梵高光影艺术展"、"海底捞·软件园店"、"MU5108"）
- category: "ticket"（票务）| "restaurant"（餐厅等位）| "flight"（机票）| "other"
- conditions: 对象，可含 date(YYYY-MM-DD)、flight_no 等；没有就 {{}}
- quantity: 数量（张/人/位），未提及填 null
- budget_max: 单件预算上限（元），未提及填 null
- alternatives: 替代选项字符串数组，没有填 []
- valid_until: 有效期，"YYYY-MM-DD HH:MM:SS"（本地时间，只有日期时取 23:59:59），未提及填 null
- follow_up_questions: 当 quantity/budget_max/target 无法确定时的简短中文追问数组，否则 []

规则：只提取文本明确给出的信息，绝不编造；金额按"单件"理解；相对日期（明天/后天/X天后/周X）换算成绝对日期；必须输出合法 JSON。

示例：
用户：帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效
输出：{{"target": "梵高光影艺术展", "category": "ticket", "conditions": {{"date": "{sat}"}}, "quantity": 2, "budget_max": 200, "alternatives": [], "valid_until": "{fri} 23:59:59", "follow_up_questions": []}}"""


def _parse_local_dt(raw: str | None) -> datetime | None:
    """容忍三种格式；只有日期时按当天 23:59:59。"""
    if not raw:
        return None
    raw = str(raw).strip()
    for fmt in _DT_FORMATS:
        try:
            dt = datetime.strptime(raw, fmt)
        except ValueError:
            continue
        if fmt == "%Y-%m-%d":
            dt = dt.replace(hour=23, minute=59, second=59)
        return dt
    return None


class OrderParser:
    """一句话委托 → ParsedOrderSpec。LLM 不可用时规则兜底。"""

    def __init__(self, llm: DeepSeekClient | None = None, *, now_fn=None) -> None:
        self._llm = llm
        self._now_fn = now_fn or shanghai_now

    def parse(self, text: str) -> ParsedOrderSpec:
        text = (text or "").strip()
        if not text:
            return ParsedOrderSpec(
                target="",
                follow_up_questions=["想蹲点什么？告诉我目标、数量和预算～"],
            )
        if self._llm is not None:
            try:
                return self._parse_via_llm(text)
            except LLMError:
                logger.warning("LLM 解析失败，自动降级到规则模板解析", exc_info=True)
        return self._parse_via_rules(text)

    # ---------- LLM 路径 ----------

    def _parse_via_llm(self, text: str) -> ParsedOrderSpec:
        today = self._now_fn().date()
        data = self._llm.parse_json(_system_prompt(today), f"用户：{text}")
        try:
            category = OrderCategory(str(data.get("category") or "other"))
        except ValueError as exc:
            raise LLMError(f"LLM 返回非法 category: {data.get('category')!r}") from exc
        local_dt = _parse_local_dt(data.get("valid_until"))
        conditions = {str(k): str(v) for k, v in (data.get("conditions") or {}).items()}
        try:
            spec = ParsedOrderSpec(
                target=str(data.get("target") or "").strip(),
                category=category,
                conditions=conditions,
                quantity=data.get("quantity"),
                budget_max=data.get("budget_max"),
                alternatives=[str(a) for a in (data.get("alternatives") or [])],
                valid_until=local_to_utc(local_dt) if local_dt else None,
                follow_up_questions=[str(q) for q in (data.get("follow_up_questions") or [])],
                raw_text=text,
                parse_mode="llm",
            )
        except ValidationError as exc:
            raise LLMError(f"LLM 输出不符合委托单 Schema: {exc}") from exc
        self._fill_missing_questions(spec)
        return spec

    # ---------- 规则兜底路径 ----------

    _RE_QUANTITY = re.compile(r"(\d+|[一两二三四五六七八九十])\s*(?:张|人|位|个)")
    _RE_BUDGET = re.compile(r"预算\s*(\d+)")
    _RE_BUDGET_FALLBACK = re.compile(r"(\d{2,})\s*元")
    _RE_FLIGHT_NO = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2}\d{3,5})(?!\d)")
    _RE_WEEKDAY = re.compile(r"周([一二三四五六天日])")
    _RE_VALID_WEEKDAY = re.compile(r"周([一二三四五六天日])前?有效")
    _RE_ABS_DATE = re.compile(r"(\d{1,2})月(\d{1,2})日?")
    _RE_VALID_ABS = re.compile(r"(\d{1,2})月(\d{1,2})日?(?:前|之内|内)?(?:有效|为止|截止)")
    _RE_TARGET_TICKET = re.compile(r"蹲(?:周[一二三四五六天日](?:的)?)?(.+?)(?:的)?(?:退票|门票|的票|票)")
    _RE_TARGET_RESTAURANT = re.compile(
        r"蹲(?:周[一二三四五六天日](?:早|中|晚)上?)?(?:的)?(.+?)(?:的)?(?:空位|位置|桌位|位子)"
    )

    def _parse_via_rules(self, text: str) -> ParsedOrderSpec:
        today = self._now_fn().date()

        # 类别
        if any(k in text for k in ("火锅", "餐厅", "空位", "桌", "位子", "店")):
            category = OrderCategory.RESTAURANT
        elif any(k in text for k in ("机票", "航班", "飞机")):
            category = OrderCategory.FLIGHT
        else:
            category = OrderCategory.TICKET

        # 数量
        quantity: int | None = None
        m = self._RE_QUANTITY.search(text)
        if m:
            token = m.group(1)
            quantity = int(token) if token.isdigit() else _NUM_CN.get(token)

        # 预算
        budget: int | None = None
        m = self._RE_BUDGET.search(text) or self._RE_BUDGET_FALLBACK.search(text)
        if m:
            budget = int(m.group(1))

        # 条件与目标
        conditions: dict[str, str] = {}
        resolved_date = self._resolve_date(text, today)
        if resolved_date:
            conditions["date"] = resolved_date
        if category is OrderCategory.FLIGHT:
            fm = self._RE_FLIGHT_NO.search(text)
            if fm:
                conditions["flight_no"] = fm.group(1)
            target = conditions.get("flight_no") or text[:30]
        else:
            if category is OrderCategory.RESTAURANT:
                tm = self._RE_TARGET_RESTAURANT.search(text)
            else:
                tm = self._RE_TARGET_TICKET.search(text)
            target = (tm.group(1).strip() if tm else "") or text[:30]

        # 有效期
        valid_until: datetime | None = None
        vm = self._RE_VALID_WEEKDAY.search(text)
        if vm:
            weekday = _WEEKDAY_KEYS.index(vm.group(1)) % 7
            valid_until = local_to_utc(end_of_day(next_weekday(weekday, today)))
        else:
            am = self._RE_VALID_ABS.search(text)
            if am:
                month, day = int(am.group(1)), int(am.group(2))
                year = today.year if (month, day) >= (today.month, today.day) else today.year + 1
                valid_until = local_to_utc(end_of_day(date(year, month, day)))
            else:
                valid_until = local_to_utc(end_of_day(today + timedelta(days=7)))

        spec = ParsedOrderSpec(
            target=target,
            category=category,
            conditions=conditions,
            quantity=quantity,
            budget_max=budget,
            valid_until=valid_until,
            raw_text=text,
            parse_mode="rules",
        )
        self._fill_missing_questions(spec)
        return spec

    @staticmethod
    def _resolve_date(text: str, today: date) -> str | None:
        """条件日期解析：周X → 明天/后天/X天后 → X月X日；都没有返回 None。"""
        wm = OrderParser._RE_WEEKDAY.search(text)
        if wm:
            weekday = _WEEKDAY_KEYS.index(wm.group(1)) % 7
            return next_weekday(weekday, today).isoformat()
        rel = _relative_days(text)
        if rel is not None:
            return (today + timedelta(days=rel)).isoformat()
        year, month, day = OrderParser._abs_date(text, today)
        if year:
            return date(year, month, day).isoformat()
        return None

    @staticmethod
    def _abs_date(text: str, today: date) -> tuple[int | None, int, int]:
        """文本中第一个"X月X日"；早于今天的按明年。"""
        m = OrderParser._RE_ABS_DATE.search(text)
        if not m:
            return None, 0, 0
        month, day = int(m.group(1)), int(m.group(2))
        year = today.year if (month, day) >= (today.month, today.day) else today.year + 1
        return year, month, day

    @staticmethod
    def _fill_missing_questions(spec: ParsedOrderSpec) -> None:
        """关键信息缺失时补追问（LLM 漏问了也兜底）。"""
        joined = " ".join(spec.follow_up_questions)
        if not spec.target and "目标" not in joined:
            spec.follow_up_questions.append("想蹲的目标是什么？")
        if spec.quantity is None and not any(k in joined for k in ("数量", "几张", "几位")):
            spec.follow_up_questions.append("需要几张/几位？")
        if spec.budget_max is None and "预算" not in joined:
            spec.follow_up_questions.append("单件预算上限是多少（元）？")
