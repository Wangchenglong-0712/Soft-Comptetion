"""机票委托条件校验（服务端强制，与前端表单保持同一套边界）。

背景：此前日期格式/先后、14 天窗口、航班号正则、往返字段一致性只在前端校验，
直接调用 API 或旧版自然语言入口可以创建「能落库但永远不生效/被静默截断」的委托。
本模块提供 ``validate_flight_conditions``，在创建/改单时统一抛出 ValueError（API 映射 422/409）。
"""

from __future__ import annotations

import re
from datetime import date as date_cls
from datetime import timedelta

from app.services.flight_fees import CITY_COORDS, city_coordinates

MAX_WINDOW_DAYS = 14
TIME_PREFS = {"早", "午", "晚", "红眼"}
CABINS = {"economy", "business", "first"}
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
# 仅支持中国大陆通航城市（不含港澳台/国际：税费与时区模型不适用）
_SUPPORTED_CITY_NAMES = set(CITY_COORDS) - {"香港", "澳门", "台北"}
SUPPORTED_CITIES = frozenset(_SUPPORTED_CITY_NAMES)
_FLIGHT_NO_RE = re.compile(r"^[A-Z0-9]{2}\d{3,5}$")
_ROUTE_SEPARATORS = ("-", "—", "－", "→")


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
    # 最长前缀匹配到已知城市名，并排除港澳台
    for city in sorted(SUPPORTED_CITIES, key=len, reverse=True):
        if text == city or text.startswith(city):
            return True
    return False


def _validate_route(route: str, field_label: str = "航线") -> tuple[str, str]:
    origin, dest = _split_route(route)
    if origin == dest:
        raise ValueError("出发地和目的地不能相同")
    for city in (origin, dest):
        if not _is_supported_city(city):
            raise ValueError(
                f"暂仅支持中国大陆通航城市（不支持国际/港澳台航线）: {city!r}"
            )
    return origin, dest


def _validate_flight_nos(raw) -> None:
    text = str(raw or "").strip()
    if not text:
        return
    tokens = [t for t in re.split(r"[,，\s]+", text) if t]
    for token in tokens:
        if not _FLIGHT_NO_RE.match(token.upper()):
            raise ValueError(f"航班号格式不对: {token}（示例 MU5108，多个用逗号分隔）")


def validate_flight_conditions(conditions: dict | None, *, today: date_cls | None = None) -> None:
    """校验机票 conditions；不合法抛 ValueError（中文说明）。"""
    cond = conditions or {}
    if today is None:
        from app.services.clock import shanghai_now

        today = shanghai_now().date()

    route = str(cond.get("route") or "").strip()
    flight_no_raw = str(cond.get("flight_no") or "").strip()
    if route:
        _validate_route(route, "航线")
    elif not flight_no_raw:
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
    # 按委托的通知设置（可选）：免打扰时段（本地小时 0–23，起止需同时配置）与是否允许站外推送
    qs = str(cond.get("quiet_start") or "").strip()
    qe = str(cond.get("quiet_end") or "").strip()
    if bool(qs) != bool(qe):
        raise ValueError("免打扰开始与结束时间需同时填写或同时留空")
    if qs and qe:
        for label, raw in (("免打扰开始时间", qs), ("免打扰结束时间", qe)):
            if not raw.isdigit() or not (0 <= int(raw) <= 23):
                raise ValueError(f"{label}需为 0–23 的整数（本地小时）")
    notify_external = str(cond.get("notify_external") or "").strip().lower()
    if notify_external and notify_external not in ("true", "false", "1", "0"):
        raise ValueError("notify_external 只能是 true 或 false")

    has_date = bool(str(cond.get("date") or "").strip())
    has_start = bool(str(cond.get("date_start") or "").strip())
    has_end = bool(str(cond.get("date_end") or "").strip())
    round_trip = str(cond.get("round_trip") or "") == "1"
    back_date_raw = str(cond.get("back_date") or "").strip()
    back_route = str(cond.get("back_route") or "").strip()

    if has_date and (has_start or has_end):
        raise ValueError("单日出发与灵活日期窗口不能同时设置")
    if has_start != has_end:
        raise ValueError("日期窗口需要同时提供起始日与结束日")

    if round_trip:
        if not has_date or not back_date_raw:
            raise ValueError("往返委托需要同时填写去程日期与回程日期")
        if has_start or has_end:
            raise ValueError("往返暂不支持灵活日期窗口，请先选择单程灵活日期")
        if not route:
            raise ValueError("往返委托需要填写航线")
        out_date = _parse_date(cond.get("date"), "去程日期")
        back_date = _parse_date(back_date_raw, "回程日期")
        if out_date < today:
            raise ValueError("去程日期不能早于今天")
        if back_date < out_date:
            raise ValueError("回程日期不能早于去程日期")
        if not back_route:
            raise ValueError("往返委托需要填写回程航线")
        origin, dest = _split_route(route)
        back_origin, back_dest = _validate_route(back_route, "回程航线")
        if (back_origin, back_dest) != (dest, origin):
            raise ValueError("回程航线应为去程的返程（目的地-出发地）")
    else:
        if back_date_raw or back_route:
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
        if not has_date and not (has_start and has_end) and route:
            raise ValueError("请选择出发日期或日期窗口")
    if route and not round_trip and not has_date and not (has_start and has_end):
        raise ValueError("请选择出发日期或日期窗口")
