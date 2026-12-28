"""委托单解析引擎：一句话 → 结构化委托单。

策略：DeepSeek LLM（JSON mode）优先；失败/超时/无效输出 → 规则模板兜底，演示永不中断。
输出 ParsedOrderSpec：valid_until 已换算为 naive UTC，可直接落库。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from app.enums import OrderCategory
from app.services.clock import (
    end_of_day,
    local_to_utc,
    next_weekday,
    shanghai_now,
    weekday_char,
)
from app.services.llm_client import DeepSeekClient, LLMError, chat_json_with_usage

logger = logging.getLogger(__name__)

_NUM_CN = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_WEEKDAY_KEYS = "一二三四五六天日"  # index % 7 == date.weekday()
_DT_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d")
_RE_ISO_DATE = re.compile(r"(?<!\d)(20\d{2})-(\d{1,2})-(\d{1,2})(?!\d)")

# 航司简称（与 FlyAI 返回的 marketingTransportName 对齐）
_AIRLINE_ALIASES = (
    "国航", "东航", "南航", "海航", "川航", "厦航", "深航", "山航",
    "春秋", "吉祥", "成都航空", "天津航空", "奥凯", "长龙", "昆明航空", "苏南瑞丽",
)
_CABIN_MAP = {"经济舱": "economy", "商务舱": "business", "头等舱": "first", "超级经济舱": "economy"}
_CABIN_NAMES = {"economy": "经济舱", "business": "商务舱", "first": "头等舱"}


def _mk_date(today: date, month: int, day: int) -> date:
    """未标年份的日期：早于今天按明年（蹲守只针对未来）。"""
    year = today.year if (month, day) >= (today.month, today.day) else today.year + 1
    return date(year, month, day)


def _next_week_range(today: date) -> tuple[date, date]:
    """下周一 ~ 下周日。"""
    days = (7 - today.weekday()) % 7 or 7
    start = today + timedelta(days=days)
    return start, start + timedelta(days=6)


_RE_RANGE = re.compile(
    r"(\d{1,2})\s*月\s*(\d{1,2})\s*日?\s*(?:到|至|-|—|~|～)\s*(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*日"
)


def _date_range(text: str, today: date) -> tuple[str, str] | None:
    """灵活日期窗口："下周" / "12月22日到24日" / "2月13到15日" → (start, end) ISO。"""
    if "下周" in text:
        s, e = _next_week_range(today)
        return s.isoformat(), e.isoformat()
    m = _RE_RANGE.search(text)
    if not m:
        return None
    m1, d1 = int(m.group(1)), int(m.group(2))
    m2 = int(m.group(3)) if m.group(3) else m1
    d2 = int(m.group(4))
    start = _mk_date(today, m1, d1)
    end = date(start.year, m2, d2) if (m2, d2) >= (m1, d1) else date(start.year + 1, m2, d2)
    if end < start:
        return None
    return start.isoformat(), end.isoformat()


def _roundtrip_dates(text: str, today: date) -> tuple[date, date] | None:
    """往返回程日期："去程2月14日，回程2月21日" / "2月14日去 2月21日回"。"""
    patterns = (
        r"去程.{0,6}?(\d{1,2})月(\d{1,2})日?.*?回程.{0,6}?(\d{1,2})月(\d{1,2})日?",
        r"(\d{1,2})月(\d{1,2})日?\s*(?:去|出发).{0,10}?(\d{1,2})月(\d{1,2})日?\s*(?:回|返回|返程|返)",
    )
    for pat in patterns:
        m = re.search(pat, text)
        if not m:
            continue
        out = _mk_date(today, int(m.group(1)), int(m.group(2)))
        bm, bd = int(m.group(3)), int(m.group(4))
        year = out.year if (bm, bd) >= (out.month, out.day) else out.year + 1
        return out, date(year, bm, bd)
    return None


def _extract_airline(text: str) -> str | None:
    """从文本识别航司简称（只认常见航司，避免误伤普通词汇）。"""
    for alias in _AIRLINE_ALIASES:
        if alias in text:
            return "成都航" if alias == "成都航空" else alias
    return None


def _extract_cabin(text: str) -> str | None:
    for cn, code in _CABIN_MAP.items():
        if cn in text:
            return code
    return None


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


_RE_TIME_PREF_REDEYE = ("红眼", "凌晨", "半夜", "午夜")
_RE_TIME_PREF_EVENING = ("晚班", "晚上", "傍晚", "夜间", "深夜")
_RE_TIME_PREF_MORNING = ("早班", "早上", "清晨", "上午")
_RE_TIME_PREF_NOON = ("午班", "中午", "下午")


def _time_pref(text: str) -> str | None:
    """"晚班/早班/中午/凌晨" → 时段偏好（凌晨/红眼单独成档，避免被误归早班）。"""
    if any(k in text for k in _RE_TIME_PREF_REDEYE):
        return "红眼"
    if any(k in text for k in _RE_TIME_PREF_EVENING):
        return "晚"
    if any(k in text for k in _RE_TIME_PREF_MORNING):
        return "早"
    if any(k in text for k in _RE_TIME_PREF_NOON):
        return "午"
    return None


def _extract_route(text: str) -> str | None:
    """"福州到成都/福州飞成都/福州-成都 的机票" → "福州-成都"。

    先剥离日期与引导词（"帮我蹲"等），避免"蹲"字/日期混进城市名；
    目的地后允许"特价/直飞/晚班"等修饰词。
    """
    cleaned = text
    cleaned = re.sub(r"\d{1,2}月\d{1,2}日?", " ", cleaned)
    cleaned = re.sub(r"周[一二三四五六天日]", " ", cleaned)
    cleaned = re.sub(r"大后天|后天|后晚|明天|明晚|明早|明日", " ", cleaned)
    cleaned = re.sub(r"(10|[1-9]|[一两二三四五六七八九])天[后以]", " ", cleaned)
    cleaned = re.sub(r"(帮我|麻烦|我?想?)(蹲|盯|抢)", " ", cleaned)
    cleaned = re.sub(r"下周|本周|这周|(?:下|这|本)个?月", " ", cleaned)

    m = re.search(
        r"([\u4e00-\u9fa5]{2,6}?)(?:到|至|飞往?|→|->|—|-)([\u4e00-\u9fa5]{2,6}?)"
        r"(?:的)?(?:特价|直飞|中转|晚班|早班|午班|往返|双程|来回)?的?(?:机票|航班)",
        cleaned,
    )
    if not m:
        # 没有“机票/航班”后缀时，仍识别「福州飞成都的往返/预算…」等常见口语说法
        m = re.search(
            r"([\u4e00-\u9fa5]{2,6}?)(?:到|至|飞往?|→|->|—|-)([\u4e00-\u9fa5]{2,6}?)"
            r"(?:的)?(?:往返|双程|来回|特价|直飞|中转|晚班|早班|午班|预算|经济舱|商务舱|头等舱|"
            r"两张|一张|[0-9一二三四五六七八九十]+张)",
            cleaned,
        )
    if not m:
        return None
    origin, dest = m.group(1), m.group(2)
    origin = re.sub(r"^(从|由)", "", origin)

    def _clean_city(value: str) -> str:
        # 规则正则可能把“晚班/直飞/的”等修饰词吞进城市名（如“成都的晚班”）
        cleaned = value
        for _ in range(3):
            cleaned = re.sub(
                r"的?(?:特价|直飞|中转|晚班|早班|午班|往返|双程|来回|的)+$", "", cleaned
            )
        return cleaned

    origin = _clean_city(origin)
    dest = _clean_city(dest)
    if origin == dest or not origin or not dest:
        return None
    return f"{origin}-{dest}"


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


class ParsedUpdate(BaseModel):
    """一句话改委托的解析产物：patch 只含要改的字段（值为 null 表示删除该条件）。"""

    patch: dict[str, Any] = Field(default_factory=dict)
    reply: str = ""
    parse_mode: Literal["llm", "rules"] = "rules"


def _system_prompt(today: date) -> str:
    soon = (today + timedelta(days=2)).isoformat()
    return f"""你是「望航」系统的委托单解析器，把用户的一句话委托解析成 JSON 候补委托单。
今天是 {today.isoformat()}（Asia/Shanghai，星期{weekday_char(today)}）。相对日期按此换算。

只输出 JSON 对象，字段如下：
- target: 蹲守目标本体，去掉日期/数量/票种等修饰词（机票填航线，如 "福州-成都"；也可带航班号如 "MU5108 福州-成都"；往返填 "福州-成都 往返"）
- category: "ticket"（票务）| "restaurant"（餐厅等位）| "flight"（机票）| "other"
- conditions: 对象（值都是字符串），机票可含：
    route(如 "福州-成都")、date(单日 YYYY-MM-DD)、date_start+date_end(灵活日期窗口，如"下周""某日到某日")、
    time_pref("早"|"午"|"晚")、flight_no(航班号，多个用英文逗号)、direct_only("true" 表示只要直飞)、
    cabin("economy"|"business"|"first" 舱等)、airline(航司简称，如 "国航"、"东航"、"川航")、
    round_trip("1") + back_date + back_route（往返：去程用 route/date，回程用 back_route/back_date）
  没有的条件不要出现
- quantity: 数量（张/人/位），未提及填 null
- budget_max: 单件预算上限（元），未提及填 null
- alternatives: 替代选项字符串数组，没有填 []
- valid_until: 有效期，"YYYY-MM-DD HH:MM:SS"（本地时间，只有日期时取 23:59:59），未提及填 null
- follow_up_questions: 当 quantity/budget_max/target 无法确定时的简短中文追问数组，否则 []

规则：只提取文本明确给出的信息，绝不编造；金额按"单件"理解；相对日期（明天/后天/X天后/周X/下周）换算成绝对日期；**未标年份的日期若早于今天，按明年同期理解（蹲守只针对未来）**；用户说"晚班/凌晨/红眼"→ time_pref="晚"/"红眼"（早班/中午同理）；"直飞/只要直飞"→ direct_only="true"；必须输出合法 JSON。

示例：
用户：帮我蹲2月14日福州到成都的晚班机票，预算800，两张，出现先问我
输出：{{"target": "福州-成都", "category": "flight", "conditions": {{"route": "福州-成都", "date": "2027-02-14", "time_pref": "晚"}}, "quantity": 2, "budget_max": 800, "alternatives": [], "valid_until": null, "follow_up_questions": []}}
用户：帮我盯下周福州到成都的机票，哪天便宜哪天走，直飞，经济舱，预算800，一张
输出：{{"target": "福州-成都", "category": "flight", "conditions": {{"route": "福州-成都", "date_start": "{today.isoformat()}", "date_end": "{today.isoformat()}", "direct_only": "true", "cabin": "economy"}}, "quantity": 1, "budget_max": 800, "alternatives": [], "valid_until": null, "follow_up_questions": []}}
用户：帮我盯福州到成都的往返机票，预算1000，去程2月14日，回程2月21日，各一张
输出：{{"target": "福州-成都 往返", "category": "flight", "conditions": {{"route": "福州-成都", "date": "2027-02-14", "round_trip": "1", "back_route": "成都-福州", "back_date": "2027-02-21"}}, "quantity": 1, "budget_max": 1000, "alternatives": [], "valid_until": null, "follow_up_questions": []}}"""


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

    def parse(self, text: str, *, allow_cloud: bool = True) -> ParsedOrderSpec:
        text = (text or "").strip()
        if not text:
            return ParsedOrderSpec(
                target="",
                follow_up_questions=["想蹲点什么？告诉我目标、数量和预算～"],
            )
        if self._llm is not None and allow_cloud:
            try:
                return self._parse_via_llm(text)
            except LLMError:
                logger.warning("LLM 解析失败，自动降级到规则模板解析", exc_info=True)
        return self._parse_via_rules(text)

    # ---------- LLM 路径 ----------

    def _parse_via_llm(self, text: str) -> ParsedOrderSpec:
        spec, _usage = self._parse_via_llm_with_usage(text)
        return spec

    def _parse_via_llm_with_usage(self, text: str) -> tuple[ParsedOrderSpec, dict]:
        """云端 LLM 解析委托并返回 (spec, usage)，供 AI 审计记录 token 用量。"""
        today = self._now_fn().date()
        data, usage = chat_json_with_usage(self._llm, _system_prompt(today), f"用户：{text}")
        return self._spec_from_llm_data(data, text), usage

    def _spec_from_llm_data(self, data: dict, text: str) -> ParsedOrderSpec:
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
    _RE_ABS_DATE = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日?")
    _RE_VALID_ABS = re.compile(
        r"(\d{1,2})\s*月\s*(\d{1,2})\s*日?(?:前|之内|内)?(?:有效|为止|截止)"
    )
    _RE_TARGET_TICKET = re.compile(r"蹲(?:周[一二三四五六天日](?:的)?)?(.+?)(?:的)?(?:退票|门票|的票|票)")
    _RE_TARGET_RESTAURANT = re.compile(
        r"蹲(?:周[一二三四五六天日](?:早|中|晚)上?)?(?:的)?(.+?)(?:的)?(?:空位|位置|桌位|位子)"
    )

    def _parse_via_rules(self, text: str) -> ParsedOrderSpec:
        today = self._now_fn().date()

        # 类别（「往返/双程/来回 + 航线」也按机票处理，不必出现“机票”二字）
        if any(k in text for k in ("火锅", "餐厅", "空位", "桌", "位子", "店")):
            category = OrderCategory.RESTAURANT
        elif any(k in text for k in ("机票", "航班", "飞机")) or (
            any(k in text for k in ("往返", "双程", "来回")) and _extract_route(text)
        ):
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
        follow_up: str | None = None
        if category is OrderCategory.FLIGHT:
            flight_nos = list(dict.fromkeys(self._RE_FLIGHT_NO.findall(text)))
            if flight_nos:
                conditions["flight_no"] = ",".join(flight_nos)
            route = _extract_route(text)
            if route:
                conditions["route"] = route
            is_roundtrip = any(k in text for k in ("往返", "双程", "来回", "往返程"))
            if is_roundtrip and route:
                rt = _roundtrip_dates(text, today)
                if rt:
                    out_d, back_d = rt
                    conditions["round_trip"] = "1"
                    conditions["date"] = out_d.isoformat()
                    conditions["back_route"] = "-".join(reversed(route.split("-", 1)))
                    conditions["back_date"] = back_d.isoformat()
                else:
                    follow_up = "往返的话，去程和回程分别是哪天？"
            if "date" not in conditions:
                rng = _date_range(text, today)
                if rng:
                    conditions["date_start"], conditions["date_end"] = rng
                else:
                    d = self._resolve_date(text, today)
                    if d:
                        conditions["date"] = d
            if is_roundtrip and route:
                target = f"{route} 往返"
            elif route:
                target = f"{flight_nos[0]} {route}" if flight_nos else route
            else:
                target = conditions.get("flight_no") or text[:30]
            pref = _time_pref(text)
            if pref:
                conditions["time_pref"] = pref
            if any(k in text for k in ("直飞", "不要中转", "只坐直飞")):
                conditions["direct_only"] = "true"
            cabin = _extract_cabin(text)
            if cabin:
                conditions["cabin"] = cabin
            airline = _extract_airline(text)
            if airline:
                conditions["airline"] = airline
        else:
            resolved_date = self._resolve_date(text, today)
            if resolved_date:
                conditions["date"] = resolved_date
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
        if follow_up:
            spec.follow_up_questions.append(follow_up)
        self._fill_missing_questions(spec)
        return spec

    @staticmethod
    def _resolve_date(text: str, today: date) -> str | None:
        """条件日期解析：ISO 日期（2027-02-14）→ 周X → 明天/后天/X天后 → X月X日；都没有返回 None。"""
        iso = _RE_ISO_DATE.search(str(text or ""))
        if iso:
            try:
                return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3))).isoformat()
            except ValueError:
                pass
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

    # ---------- 一句话改委托（在已有委托单上做修改，不取消重建） ----------

    def parse_update(
        self, text: str, order_ctx: dict[str, Any], *, allow_cloud: bool = True
    ) -> ParsedUpdate:
        """把“预算改成700 / 改到后天出发 / 只要直飞”解析成 patch。"""
        text = (text or "").strip()
        if not text:
            return ParsedUpdate(reply="想怎么改？比如：预算改成 700、改到后天出发")
        if self._llm is not None and allow_cloud:
            try:
                return self._parse_update_via_llm(text, order_ctx)
            except LLMError:
                logger.warning("LLM 改单解析失败，降级规则解析", exc_info=True)
        return self._parse_update_via_rules(text)

    def _parse_update_via_llm(self, text: str, order_ctx: dict[str, Any]) -> ParsedUpdate:
        parsed, _usage = self._parse_update_via_llm_with_usage(text, order_ctx)
        return parsed

    def _parse_update_via_llm_with_usage(
        self, text: str, order_ctx: dict[str, Any]
    ) -> tuple[ParsedUpdate, dict]:
        today = self._now_fn().date()
        data, usage = chat_json_with_usage(
            self._llm, _update_system_prompt(today, order_ctx), f"用户说：{text}"
        )
        raw_patch = data.get("patch") if isinstance(data.get("patch"), dict) else {}
        parsed = ParsedUpdate(
            patch=self._normalize_patch(raw_patch),
            reply=str(data.get("reply") or ""),
            parse_mode="llm",
        )
        return parsed, usage

    @staticmethod
    def _normalize_patch(raw: dict[str, Any]) -> dict[str, Any]:
        """统一 patch 值类型：条件类一律字符串（或 None=删除），数量/预算转整数。"""
        str_keys = {
            "date", "date_start", "date_end", "time_pref", "direct_only", "cabin",
            "airline", "flight_no", "route", "back_date", "back_route", "round_trip",
            "arrive_before", "max_duration_hours", "quiet_start", "quiet_end", "notify_external",
            "back_date_start", "back_date_end", "min_checked_baggage_kg", "refundable", "changeable",
            "adults", "children", "infants", "budget_scope", "priority", "fare_tier",
        }
        legs_raw = raw.get("legs")
        patch: dict[str, Any] = {}
        if legs_raw is not None:
            patch["legs"] = legs_raw
        for key, value in raw.items():
            if key == "legs":
                continue
            if key in ("quantity", "budget_max"):
                if value is None:
                    patch[key] = None
                else:
                    try:
                        patch[key] = int(value)
                    except (TypeError, ValueError):
                        continue
            elif key == "valid_until":
                if value is None:
                    patch[key] = None
                else:
                    dt = _parse_local_dt(str(value))
                    if dt is not None:
                        patch[key] = local_to_utc(dt).isoformat()
            elif key in str_keys:
                if value is None or value is False:
                    patch[key] = None
                elif value is True:
                    patch[key] = "true"
                else:
                    text_value = str(value).strip()
                    patch[key] = text_value or None
        return patch

    def _parse_update_via_rules(self, text: str) -> ParsedUpdate:
        today = self._now_fn().date()
        patch: dict[str, Any] = {}

        # 有效期（"周五前有效" / "12月25日前有效"）
        vm = self._RE_VALID_WEEKDAY.search(text)
        if vm:
            weekday = _WEEKDAY_KEYS.index(vm.group(1)) % 7
            patch["valid_until"] = local_to_utc(
                end_of_day(next_weekday(weekday, today))
            ).isoformat()
        else:
            am = self._RE_VALID_ABS.search(text)
            if am:
                patch["valid_until"] = local_to_utc(
                    end_of_day(_mk_date(today, int(am.group(1)), int(am.group(2))))
                ).isoformat()

        # 数量（"改成两张"）
        qm = re.search(r"(\d+|[一两二三四五六七八九十])\s*(?:张|人|位)", text)
        if qm:
            token = qm.group(1)
            patch["quantity"] = int(token) if token.isdigit() else _NUM_CN.get(token)

        # 预算（"预算改成700" / "改到 700 元"）
        bm = re.search(r"预算[^\d]{0,6}(\d+)", text)
        if not bm:
            bm = re.search(
                r"(?:改成|改到|改为|调到|调成|降到|变成|换成|设为|设成)\s*(\d+)\s*(?:元|块)",
                text,
            )
        if bm:
            patch["budget_max"] = int(bm.group(1))

        # 日期（"改到后天" / "改到周五" / "2月15日到2月17日之间"）
        if "valid_until" not in patch:
            is_roundtrip = any(k in text for k in ("往返", "双程", "来回"))
            rt = _roundtrip_dates(text, today) if is_roundtrip else None
            if rt:
                patch["date"] = rt[0].isoformat()
                patch["back_date"] = rt[1].isoformat()
                patch["round_trip"] = "1"
            else:
                rng = _date_range(text, today)
                if rng:
                    patch["date_start"], patch["date_end"] = rng
                    patch["date"] = None
                else:
                    resolved = self._resolve_date(text, today)
                    if resolved:
                        # “回程改到 2 月 21 日”只改回程日期；其余按出发日期处理
                        if "回程" in text and "去程" not in text:
                            patch["back_date"] = resolved
                        else:
                            patch["date"] = resolved

        pref = _time_pref(text)
        if pref:
            patch["time_pref"] = pref
        if "不限时段" in text or "什么时间都行" in text or "全天都行" in text:
            patch["time_pref"] = None
        if "不要直飞" in text or (
            "中转" in text and any(k in text for k in ("也行", "可以", "接受"))
        ):
            patch["direct_only"] = None
        elif "直飞" in text:
            patch["direct_only"] = "true"
        cabin = _extract_cabin(text)
        if cabin:
            patch["cabin"] = cabin
        if "不限舱等" in text or "什么舱等都行" in text:
            patch["cabin"] = None
        airline = _extract_airline(text)
        if airline:
            patch["airline"] = airline
        if "不限航司" in text or "什么航司都行" in text:
            patch["airline"] = None
        flight_nos = list(dict.fromkeys(self._RE_FLIGHT_NO.findall(text)))
        if flight_nos:
            patch["flight_no"] = ",".join(flight_nos)
        if "不限航班" in text:
            patch["flight_no"] = None

        reply = "" if patch else "没听出要改什么，换个说法试试（比如：预算改成 700、改到后天出发）"
        return ParsedUpdate(patch=patch, reply=reply, parse_mode="rules")


def _update_system_prompt(today: date, order_ctx: dict[str, Any]) -> str:
    soon = (today + timedelta(days=2)).isoformat()
    ctx = json.dumps(order_ctx, ensure_ascii=False)
    return f"""你是「望航」系统的委托单修改解析器。用户已有一张候补委托单，现在说了一句话想修改它。
当前委托单：{ctx}
今天是 {today.isoformat()}（Asia/Shanghai）。相对日期按此换算。

只输出 JSON 对象：
- patch: 只写要修改的字段（没提到的不要出现；删除某条件填 null）：
  quantity(整数张数) / budget_max(整数，每张预算上限元) / date("YYYY-MM-DD" 单日) /
  date_start 与 date_end("YYYY-MM-DD" 日期窗口) / time_pref("早"|"午"|"晚"|"红眼") /
  direct_only("true" 只要直飞) / cabin("economy"|"business"|"first") / airline(航司简称如 "国航") /
  flight_no(航班号，多个用英文逗号) / valid_until("YYYY-MM-DD HH:MM:SS" 本地时间)
- reply: 一句简短中文说明你改了什么；没听懂就 patch={{}} 并在 reply 里提示用户怎么说

规则：只输出 JSON；未标年份的日期早于今天按明年；相对日期（明天/后天/周X）换算绝对日期。
单日与日期窗口互斥：改成日期窗口时同时写 "date": null；改成单日时同时写 "date_start": null, "date_end": null。
示例：
用户说：预算改成700 → {{"patch": {{"budget_max": 700}}, "reply": "预算改成 ¥700"}}
用户说：改到后天出发 → {{"patch": {{"date": "{soon}"}}, "reply": "改到后天出发"}}
用户说：只要直飞 → {{"patch": {{"direct_only": "true"}}, "reply": "只盯直飞航班"}}"""
