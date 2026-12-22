"""机票委托条件校验（服务端强制，与前端表单保持同一套边界）。

支持：
- 单程（单日 / 最长 14 天灵活日期窗口）；
- 往返（去程、回程各自单日或灵活日期窗口，回程航线必须是去程返程）；
- 多程/缺口程（conditions["legs"]，2–4 程，每程可独立设置日期/窗口、预算上限、数量）；
- 行李额（min_checked_baggage_kg）与退改签（refundable/changeable）约束；
- 委托级免打扰与站外提醒开关、最多时长/最晚到达等偏好。

本模块返回规范化后的 conditions，在创建/改单时统一抛出 ValueError（API 映射 422/409）。
"""

from __future__ import annotations

import json
import re
from datetime import date as date_cls
from datetime import timedelta

from app.services.flight_fees import (
    CITY_COORDS,
    city_coordinates,
    combine_route_regions,
    route_region,
)
from app.services.fare_rules import FARE_TIER_KEYS

MAX_WINDOW_DAYS = 14
TIME_PREFS = {"早", "午", "晚", "红眼"}
CABINS = {"economy", "business", "first"}
MAX_MULTI_LEGS = 4
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_ROUTE_SEPARATORS = ("-", "—", "－", "→")
_FLIGHT_NO_RE = re.compile(r"^[A-Z0-9]{2}\d{3,5}$")


def _parse_date(value, field_label: str) -> date_cls:
    raw = str(value or "").strip()
    if not raw:
        raise ValueError(f"{field_label}不能为空")
    try:
        return date_cls.fromisoformat(raw[:10])
    except ValueError as exc:
        raise ValueError(f"{field_label}格式不对（应为 YYYY-MM-DD）: {raw}") from exc


def _split_route(route: str) -> tuple[str, str]:
    text = str(route or "").strip()
    for sep in _ROUTE_SEPARATORS:
        if sep in text:
            parts = [p.strip() for p in text.split(sep)]
            if len(parts) != 2 or not parts[0] or not parts[1]:
                break
            return parts[0], parts[1]
    raise ValueError(f"航线格式不对（应为 出发城市-到达城市）: {route!r}")


def _is_supported_city(name: str) -> bool:
    text = str(name or "").strip()
    if not text or city_coordinates(text) is None:
        return False
    # 最长前缀匹配到已知城市名（含港澳台/国际城市与机场后缀写法）
    for city in sorted(CITY_COORDS, key=len, reverse=True):
        if text == city or text.startswith(city):
            return True
    return False


def _validate_route(route: str, field_label: str = "航线") -> tuple[str, str]:
    origin, dest = _split_route(route)
    if origin == dest:
        raise ValueError("出发地和目的地不能相同")
    for city in (origin, dest):
        if not _is_supported_city(city):
            raise ValueError(f"暂不支持该城市（未收录城市/机场）: {city!r}")
    return origin, dest


def _validate_flight_nos(raw) -> None:
    text = str(raw or "").strip()
    if not text:
        return
    tokens = [t for t in re.split(r"[,，\s]+", text) if t]
    for token in tokens:
        if not _FLIGHT_NO_RE.match(token.upper()):
            raise ValueError(f"航班号格式不对: {token}（示例 MU5108，多个用逗号分隔）")


def _parse_leg_dates(
    item: dict, today: date_cls, label: str
) -> tuple[date_cls | None, date_cls | None, date_cls | None]:
    """校验一程的日期（单日或窗口），返回 (date, start, end) 的日期对象。"""
    raw_date = str(item.get("date") or "").strip()
    raw_start = str(item.get("date_start") or "").strip()
    raw_end = str(item.get("date_end") or "").strip()
    has_date = bool(raw_date)
    has_start = bool(raw_start)
    has_end = bool(raw_end)
    if has_date and (has_start or has_end):
        raise ValueError(f"{label}单日与灵活日期窗口不能同时设置")
    if has_start != has_end:
        raise ValueError(f"{label}日期窗口需要同时提供起始日与结束日")
    if has_date:
        d = _parse_date(raw_date, f"{label}日期")
        if d < today:
            raise ValueError(f"{label}日期不能早于今天")
        return d, None, None
    if has_start and has_end:
        start = _parse_date(raw_start, f"{label}最早日期")
        end = _parse_date(raw_end, f"{label}最晚日期")
        if start < today:
            raise ValueError(f"{label}最早日期不能早于今天")
        if end < start:
            raise ValueError(f"{label}最晚日期不能早于最早日期")
        if (end - start) + timedelta(days=1) > timedelta(days=MAX_WINDOW_DAYS):
            raise ValueError(f"{label}灵活日期窗口最长 {MAX_WINDOW_DAYS} 天")
        return None, start, end
    raise ValueError(f"{label}请选择日期或日期窗口")


def _normalize_multi_legs(raw, today: date_cls) -> list[dict]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise ValueError("多程 legs 需为 JSON 数组") from exc
    if not isinstance(raw, list):
        raise ValueError("多程 legs 需为数组")
    if not (2 <= len(raw) <= MAX_MULTI_LEGS):
        raise ValueError(f"多程/缺口程需包含 2–{MAX_MULTI_LEGS} 程")
    normalized: list[dict] = []
    used_ids: set[str] = set()
    for index, item in enumerate(raw):
        label = f"第{index + 1}程"
        if not isinstance(item, dict):
            raise ValueError(f"{label}格式不对")
        route = str(item.get("route") or "").strip()
        if not route:
            raise ValueError(f"{label}缺少航线")
        _validate_route(route, f"{label}航线")
        d, start, end = _parse_leg_dates(item, today, label)
        leg_id = str(item.get("id") or f"leg{index + 1}").strip()
        if not leg_id or len(leg_id) > 16:
            raise ValueError(f"{label} id 长度需在 1–16 之间")
        if leg_id in used_ids:
            raise ValueError(f"多程 legs 的 id 不能重复: {leg_id}")
        used_ids.add(leg_id)
        leg: dict = {"id": leg_id, "route": route}
        if d is not None:
            leg["date"] = d.isoformat()
        else:
            leg["date_start"] = start.isoformat() if start else ""
            leg["date_end"] = end.isoformat() if end else ""
        budget = item.get("budget_max")
        if budget not in (None, ""):
            try:
                budget_int = int(str(budget).strip())
            except ValueError as exc:
                raise ValueError(f"{label}预算需为整数") from exc
            if not (1 <= budget_int <= 10_000_000):
                raise ValueError(f"{label}预算需在 1–10,000,000 元之间")
            leg["budget_max"] = str(budget_int)
        quantity = item.get("quantity")
        if quantity not in (None, ""):
            try:
                qty_int = int(str(quantity).strip())
            except ValueError as exc:
                raise ValueError(f"{label}数量需为整数") from exc
            if not (1 <= qty_int <= 99):
                raise ValueError(f"{label}数量需在 1–99 之间")
            leg["quantity"] = str(qty_int)
        normalized.append(leg)
    return normalized


def validate_flight_conditions(
    conditions: dict | None, *, today: date_cls | None = None
) -> dict:
    """校验并规范化机票 conditions；不合法抛 ValueError（中文说明）。"""
    cond = dict(conditions or {})
    if today is None:
        from app.services.clock import shanghai_now

        today = shanghai_now().date()

    # ---------- 多程 / 缺口程 ----------
    raw_legs = cond.get("legs")
    if raw_legs not in (None, "", []):
        legs = _normalize_multi_legs(raw_legs, today)
        cond["legs"] = legs
        cond["route"] = legs[0]["route"]
        first = legs[0]
        if first.get("date"):
            cond["date"] = first["date"]
            cond.pop("date_start", None)
            cond.pop("date_end", None)
        else:
            cond.pop("date", None)
            cond["date_start"] = first.get("date_start", "")
            cond["date_end"] = first.get("date_end", "")
        for stale in (
            "round_trip",
            "back_route",
            "back_date",
            "back_date_start",
            "back_date_end",
        ):
            cond.pop(stale, None)
        round_trip = False
        has_date = bool(cond.get("date"))
        has_start = bool(cond.get("date_start"))
        has_end = bool(cond.get("date_end"))
        route = str(cond["route"])
    else:
        cond.pop("legs", None)
        route = str(cond.get("route") or "").strip()
        flight_no_raw = str(cond.get("flight_no") or "").strip()
        if route:
            _validate_route(route, "航线")
        elif not flight_no_raw:
            raise ValueError("机票委托需要填写航线（出发城市-到达城市）或指定航班号")

        round_trip = str(cond.get("round_trip") or "") == "1"
        has_date = bool(str(cond.get("date") or "").strip())
        has_start = bool(str(cond.get("date_start") or "").strip())
        has_end = bool(str(cond.get("date_end") or "").strip())

        if round_trip:
            if not route:
                raise ValueError("往返委托需要填写航线")
            back_route = str(cond.get("back_route") or "").strip()
            if not back_route:
                raise ValueError("往返委托需要填写回程航线")
            origin, dest = _split_route(route)
            back_origin, back_dest = _validate_route(back_route, "回程航线")
            if (back_origin, back_dest) != (dest, origin):
                raise ValueError("回程航线应为去程的返程（目的地-出发地）")
            out_d, out_s, out_e = _parse_leg_dates(cond, today, "去程")
            back_view = {
                "date": cond.get("back_date"),
                "date_start": cond.get("back_date_start"),
                "date_end": cond.get("back_date_end"),
            }
            back_d, back_s, back_e = _parse_leg_dates(back_view, today, "回程")
            out_first = out_d or out_s
            back_first = back_d or back_s
            if out_first and back_first and back_first < out_first:
                raise ValueError("回程日期不能早于去程日期")
            # 规范化：保留各自单日/窗口字段，去掉混杂字段
            if out_d is not None:
                cond.pop("date_start", None)
                cond.pop("date_end", None)
            else:
                cond.pop("date", None)
            if back_d is not None:
                cond.pop("back_date_start", None)
                cond.pop("back_date_end", None)
            else:
                cond.pop("back_date", None)
            has_date = bool(cond.get("date"))
            has_start = bool(cond.get("date_start"))
            has_end = bool(cond.get("date_end"))
        else:
            if cond.get("back_date") or cond.get("back_route") or cond.get(
                "back_date_start"
            ) or cond.get("back_date_end"):
                raise ValueError("仅往返委托可以设置回程日期/回程航线")
            if has_date:
                out_date = _parse_date(cond.get("date"), "出发日期")
                if out_date < today:
                    raise ValueError("出发日期不能早于今天")
            if has_start and has_end:
                start = _parse_date(cond.get("date_start"), "最早出发日期")
                end = _parse_date(cond.get("date_end"), "最晚出发日期")
                if start < today:
                    raise ValueError("最早出发日期不能早于今天")
                if end < start:
                    raise ValueError("最晚出发日期不能早于最早出发日期")
                if (end - start) + timedelta(days=1) > timedelta(days=MAX_WINDOW_DAYS):
                    raise ValueError(f"灵活日期窗口最长 {MAX_WINDOW_DAYS} 天")
            if has_date and (has_start or has_end):
                raise ValueError("单日出发与灵活日期窗口不能同时设置")
            if has_start != has_end:
                raise ValueError("日期窗口需要同时提供起始日与结束日")
            if route and not has_date and not (has_start and has_end):
                raise ValueError("请选择出发日期或日期窗口")

    # ---------- 公共偏好与约束 ----------
    flight_no_raw = str(cond.get("flight_no") or "").strip()
    if not route and not flight_no_raw:
        raise ValueError("机票委托需要填写航线（出发城市-到达城市）或指定航班号")
    time_pref = str(cond.get("time_pref") or "").strip()
    if time_pref and time_pref not in TIME_PREFS:
        raise ValueError(f"不支持的起飞时段偏好: {time_pref}（可选 早/午/晚/红眼）")
    cabin = str(cond.get("cabin") or "").strip()
    if cabin and cabin not in CABINS:
        raise ValueError(f"不支持的舱等: {cabin}")
    airline = str(cond.get("airline") or "").strip()
    if len(airline) > 32:
        raise ValueError("航司名称过长")
    _validate_flight_nos(cond.get("flight_no"))

    max_duration = str(cond.get("max_duration_hours") or "").strip()
    if max_duration:
        if not max_duration.isdigit() or not (1 <= int(max_duration) <= 48):
            raise ValueError("最长总时长需为 1–48 的整数（小时）")
    arrive_before = str(cond.get("arrive_before") or "").strip()
    if arrive_before:
        if not _HHMM_RE.match(arrive_before):
            raise ValueError("最晚到达时间格式应为 HH:MM（24 小时制）")
    min_baggage = str(cond.get("min_checked_baggage_kg") or "").strip()
    if min_baggage:
        if not min_baggage.isdigit() or not (0 <= int(min_baggage) <= 50):
            raise ValueError("免费托运行李额需为 0–50 的整数（kg）")
    fare_tier_raw = str(cond.get("fare_tier") or "").strip().lower()
    if fare_tier_raw and fare_tier_raw not in FARE_TIER_KEYS:
        raise ValueError(
            f"不支持的票价档位: {fare_tier_raw}（可选 {', '.join(FARE_TIER_KEYS)}）"
        )
    if fare_tier_raw:
        cond["fare_tier"] = fare_tier_raw
    for flag_key, label in (("refundable", "可退票"), ("changeable", "可改签")):
        flag_value = str(cond.get(flag_key) or "").strip().lower()
        if flag_value and flag_value not in ("true", "false", "1", "0"):
            raise ValueError(f"{label}约束只能是 true 或 false")

    # 乘客构成（成人/儿童/婴儿）与预算口径
    has_passenger_keys = any(key in cond for key in ("adults", "children", "infants"))
    raw_scope = str(cond.get("budget_scope") or "").strip()
    if raw_scope and raw_scope not in ("per_ticket", "total"):
        raise ValueError("budget_scope 只能是 per_ticket（按张）或 total（整单总预算）")
    if raw_scope == "total" and not has_passenger_keys:
        raise ValueError("设置整单总预算口径时需同时填写乘客构成（adults/children/infants）")
    if has_passenger_keys:
        adults_raw = str(cond.get("adults") if cond.get("adults") not in (None, "") else "1").strip()
        children_raw = str(cond.get("children") if cond.get("children") not in (None, "") else "0").strip()
        infants_raw = str(cond.get("infants") if cond.get("infants") not in (None, "") else "0").strip()
        for label, raw, lo, hi in (
            ("成人数", adults_raw, 1, 99),
            ("儿童数", children_raw, 0, 99),
            ("婴儿数", infants_raw, 0, 99),
        ):
            if not raw.isdigit() or not (lo <= int(raw) <= hi):
                raise ValueError(f"{label}需为 {lo}–{hi} 的整数")
        adults_i, children_i, infants_i = int(adults_raw), int(children_raw), int(infants_raw)
        if infants_i > adults_i:
            raise ValueError("婴儿数不能超过成人数（每名成人最多带 1 名不占座婴儿）")
        if adults_i + children_i > 99:
            raise ValueError("占座乘客（成人+儿童）不能超过 99 人")
        cond["adults"] = str(adults_i)
        cond["children"] = str(children_i)
        cond["infants"] = str(infants_i)
        if not raw_scope:
            cond["budget_scope"] = "total"

    # 按委托的通知设置（可选）：免打扰时段（本地小时 0–23，起止需同时配置）与是否允许站外推送
    qs = str(cond.get("quiet_start") or "").strip()
    qe = str(cond.get("quiet_end") or "").strip()
    if bool(qs) != bool(qe):
        raise ValueError("免打扰开始与结束时间需同时填写或同时留空")
    if qs and qe:
        for label, raw in (("免打扰开始时间", qs), ("免打扰结束时间", qe)):
            if not raw.isdigit() or not (0 <= int(raw) <= 23):
                raise ValueError(f"{label}需为 0–23 的整数（本地小时）")
    priority = str(cond.get("priority") or "").strip().lower()
    if priority and priority not in ("high", "normal"):
        raise ValueError("priority 只能是 high 或 normal")
    notify_external = str(cond.get("notify_external") or "").strip().lower()
    if notify_external and notify_external not in ("true", "false", "1", "0"):
        raise ValueError("notify_external 只能是 true 或 false")
    # 航线区域派生标记（国内/港澳/台湾/国际）：用于国际税费、证件与时区提示
    if isinstance(cond.get("legs"), list) and len(cond["legs"]) >= 2:
        leg_regions = []
        for leg in cond["legs"]:
            leg_region = route_region(str(leg.get("route") or ""))
            leg["region"] = leg_region
            leg_regions.append(leg_region)
        cond["route_region"] = combine_route_regions(leg_regions)
    elif cond.get("route"):
        cond["route_region"] = route_region(str(cond.get("route")))
    else:
        cond.pop("route_region", None)
    return cond
