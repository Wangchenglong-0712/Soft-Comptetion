"""国内机票含税价估算：最终价 = 票面价 + 机场建设费（民航发展基金） + 燃油附加费。

背景：FlyAI ``search-flight`` 只返回票面价 ``ticketPrice``（不含税费），
而用户实际支付的是含税总价。本模块按公开的国内航线成人标准做**估算**，
用于预算比较、决策卡展示与历史快照，统一让 ``price`` 表示"含税估算价"：

- 机场建设费（民航发展基金）：国内航班 50 元/人/航段（成人；12 岁以下儿童、支线航班免收）；
- 燃油附加费：800 公里（含）以下航线 80 元/航段，800 公里以上航线 150 元/航段
  （2026-12-05 起国内航线标准；按月随航煤价格联动调整，变化时只需改配置或默认值）；
- 中转/经停行程：按 ``journeys[0].segments`` 逐航段累加（每段各收一次机场建设费与燃油附加费）；
- 航段距离：按城市经纬度球面距离（haversine）估算；城市未知时按长航线保守取值，避免低估。

以上均为估算，**最终以飞猪官方下单页结算为准**；实际费用随出票日期、旅客类型与航司规则变化。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# 快照价格口径（price_basis 列）：final = 含税估算价；ticket = 旧数据/关闭含税开关时的票面价
PRICE_BASIS_FINAL = "final"
PRICE_BASIS_TICKET = "ticket"

EARTH_RADIUS_KM = 6371.0


@dataclass(frozen=True)
class FlightFeeRule:
    """含税费用规则（金额单位：元）。默认值 = 2026-12-05 起国内航线成人标准。

    儿童/婴儿按公开规则近似建模（仅作预算估算，最终以官方页面为准）：
    - 儿童（2–12 岁）：票面价按成人票面价 50%，免机场建设费，燃油附加费按成人 50%；
    - 婴儿（<2 岁，不占座）：票面价按成人票面价 10%，免机场建设费与燃油附加费。
    可通过环境变量调整上述比例/费用（航司与航线可能不同）。
    """

    include_fees: bool = True
    airport_fee: int = 50
    fuel_short: int = 80
    fuel_long: int = 150
    distance_threshold_km: int = 800
    child_ticket_factor: float = 0.5
    infant_ticket_factor: float = 0.1
    child_fuel_factor: float = 0.5
    infant_fuel_factor: float = 0.0
    child_airport_fee: int = 0
    infant_airport_fee: int = 0
    # 国际 / 港澳台航线估算规则（任一航段跨境即按跨境规则；最终以官方页面为准）
    international_airport_fee: int = 90
    international_fuel_short: int = 250
    international_fuel_long: int = 700
    international_fuel_threshold_km: int = 1500
    international_tax_estimate: int = 120
    international_child_ticket_factor: float = 0.75
    international_infant_ticket_factor: float = 0.1
    international_child_airport_fee_factor: float = 1.0
    international_infant_airport_fee_factor: float = 0.0
    international_child_fuel_factor: float = 1.0
    international_infant_fuel_factor: float = 0.0
    international_child_tax_factor: float = 1.0
    international_infant_tax_factor: float = 0.0


DEFAULT_FEE_RULE = FlightFeeRule()


# 与 city_adcode.CITY_ADCODE 覆盖的常见通航城市保持一致（城市名 → (纬度, 经度)）
CITY_COORDS: dict[str, tuple[float, float]] = {
    # 直辖市
    "北京": (39.9042, 116.4074),
    "上海": (31.2304, 121.4737),
    "天津": (39.3434, 117.3616),
    "重庆": (29.5630, 106.5516),
    # 福建 / 华东
    "福州": (26.0745, 119.2965),
    "厦门": (24.4798, 118.0894),
    "泉州": (24.8741, 118.6757),
    "杭州": (30.2741, 120.1551),
    "宁波": (29.8683, 121.5440),
    "南京": (32.0603, 118.7969),
    "苏州": (31.2989, 120.5853),
    "无锡": (31.4912, 120.3119),
    "合肥": (31.8206, 117.2272),
    "济南": (36.6512, 117.1201),
    "青岛": (36.0671, 120.3826),
    "南昌": (28.6820, 115.8579),
    "温州": (28.0000, 120.7000),
    # 华南
    "广州": (23.1291, 113.2644),
    "桂林": (25.2736, 110.2900),
    "揭阳": (23.5497, 116.3728),
    "深圳": (22.5431, 114.0579),
    "珠海": (22.2707, 113.5767),
    "南宁": (22.8170, 108.3665),
    "海口": (20.0440, 110.3418),
    "三亚": (18.2528, 109.5119),
    # 西南 / 西北
    "成都": (30.5728, 104.0668),
    "绵阳": (31.4675, 104.6796),
    "泸州": (28.8718, 105.4433),
    "宜宾": (28.7518, 104.6432),
    "南充": (30.8373, 106.1107),
    "万州": (30.8077, 108.4087),
    "丽江": (26.8721, 100.2299),
    "昆明": (25.0389, 102.7183),
    "贵阳": (26.6470, 106.6302),
    "拉萨": (29.6520, 91.1721),
    "西安": (34.3416, 108.9398),
    "兰州": (36.0611, 103.8343),
    "西宁": (36.6171, 101.7782),
    "银川": (38.4872, 106.2309),
    "乌鲁木齐": (43.8256, 87.6168),
    # 华中 / 华北 / 东北
    "武汉": (30.5928, 114.3055),
    "长沙": (28.2282, 112.9388),
    "郑州": (34.7466, 113.6254),
    "太原": (37.8706, 112.5489),
    "石家庄": (38.0428, 114.5149),
    "呼和浩特": (40.8424, 111.7500),
    "沈阳": (41.8057, 123.4315),
    "大连": (38.9140, 121.6147),
    "长春": (43.8171, 125.3235),
    "哈尔滨": (45.8038, 126.5350),
    # 国际 / 港澳台常用目的地（用于跨境航线识别、距离/燃油估算与时区提示）
    "香港": (22.3193, 114.1694),
    "澳门": (22.1987, 113.5439),
    "台北": (25.0330, 121.5654),
    "东京": (35.6762, 139.6503),
    "大阪": (34.6937, 135.5023),
    "名古屋": (35.1815, 136.9066),
    "札幌": (43.0618, 141.3545),
    "福冈": (33.5902, 130.4017),
    "首尔": (37.5665, 126.9780),
    "釜山": (35.1796, 129.0756),
    "济州": (33.4996, 126.5312),
    "新加坡": (1.3521, 103.8198),
    "曼谷": (13.7563, 100.5018),
    "清迈": (18.7883, 98.9853),
    "普吉": (7.8804, 98.3923),
    "吉隆坡": (3.1390, 101.6869),
    "巴厘岛": (-8.4095, 115.1889),
    "河内": (21.0278, 105.8342),
    "胡志明市": (10.8231, 106.6297),
    "伦敦": (51.5074, -0.1278),
    "巴黎": (48.8566, 2.3522),
    "法兰克福": (50.1109, 8.6821),
    "慕尼黑": (48.1351, 11.5820),
    "阿姆斯特丹": (52.3676, 4.9041),
    "罗马": (41.9028, 12.4964),
    "马德里": (40.4168, -3.7038),
    "纽约": (40.7128, -74.0060),
    "洛杉矶": (34.0522, -118.2437),
    "旧金山": (37.7749, -122.4194),
    "西雅图": (47.6062, -122.3321),
    "芝加哥": (41.8781, -87.6298),
    "温哥华": (49.2827, -123.1207),
    "多伦多": (43.6532, -79.3832),
    "悉尼": (-33.8688, 151.2093),
    "墨尔本": (-37.8136, 144.9631),
    "奥克兰": (-36.8485, 174.7633),
    "迪拜": (25.2048, 55.2708),
    "多哈": (25.2854, 51.5310),
    "莫斯科": (55.7558, 37.6173),
    "伊斯坦布尔": (41.0082, 28.9784),
}

# 非大陆城市元数据：区域 / 国家地区 / 标准时区偏移 / 货币 / 签证提示
CITY_REGIONS: dict[str, dict] = {
    "香港": {"region": "hongkong", "country": "中国香港", "tz": 8, "currency": "HKD", "visa_hint": "港澳通行证及有效签注"},
    "澳门": {"region": "macau", "country": "中国澳门", "tz": 8, "currency": "MOP", "visa_hint": "港澳通行证及有效签注"},
    "台北": {"region": "taiwan", "country": "中国台湾", "tz": 8, "currency": "TWD", "visa_hint": "大陆居民往来台湾通行证及有效签注/入台许可（按最新政策准备）"},
    "东京": {"region": "international", "country": "日本", "tz": 9, "currency": "JPY", "visa_hint": "日本签证或免签/过境政策（按国籍与停留目的确认）"},
    "大阪": {"region": "international", "country": "日本", "tz": 9, "currency": "JPY", "visa_hint": "日本签证或免签/过境政策（按国籍与停留目的确认）"},
    "名古屋": {"region": "international", "country": "日本", "tz": 9, "currency": "JPY", "visa_hint": "日本签证或免签/过境政策（按国籍与停留目的确认）"},
    "札幌": {"region": "international", "country": "日本", "tz": 9, "currency": "JPY", "visa_hint": "日本签证或免签/过境政策（按国籍与停留目的确认）"},
    "福冈": {"region": "international", "country": "日本", "tz": 9, "currency": "JPY", "visa_hint": "日本签证或免签/过境政策（按国籍与停留目的确认）"},
    "首尔": {"region": "international", "country": "韩国", "tz": 9, "currency": "KRW", "visa_hint": "韩国签证或免签/过境政策（按国籍与行程确认）"},
    "釜山": {"region": "international", "country": "韩国", "tz": 9, "currency": "KRW", "visa_hint": "韩国签证或免签/过境政策（按国籍与行程确认）"},
    "济州": {"region": "international", "country": "韩国", "tz": 9, "currency": "KRW", "visa_hint": "韩国签证或免签/过境政策（按国籍与行程确认）"},
    "新加坡": {"region": "international", "country": "新加坡", "tz": 8, "currency": "SGD", "visa_hint": "新加坡签证/免签或过境政策（按国籍确认）"},
    "曼谷": {"region": "international", "country": "泰国", "tz": 7, "currency": "THB", "visa_hint": "泰国签证/免签或落地签政策（按最新规定确认）"},
    "清迈": {"region": "international", "country": "泰国", "tz": 7, "currency": "THB", "visa_hint": "泰国签证/免签或落地签政策（按最新规定确认）"},
    "普吉": {"region": "international", "country": "泰国", "tz": 7, "currency": "THB", "visa_hint": "泰国签证/免签或落地签政策（按最新规定确认）"},
    "吉隆坡": {"region": "international", "country": "马来西亚", "tz": 8, "currency": "MYR", "visa_hint": "马来西亚签证/免签或过境政策（按最新规定确认）"},
    "巴厘岛": {"region": "international", "country": "印度尼西亚", "tz": 8, "currency": "IDR", "visa_hint": "印度尼西亚签证/落地签或免签政策（按最新规定确认）"},
    "河内": {"region": "international", "country": "越南", "tz": 7, "currency": "VND", "visa_hint": "越南签证/电子签或免签政策（按最新规定确认）"},
    "胡志明市": {"region": "international", "country": "越南", "tz": 7, "currency": "VND", "visa_hint": "越南签证/电子签或免签政策（按最新规定确认）"},
    "伦敦": {"region": "international", "country": "英国", "tz": 0, "currency": "GBP", "visa_hint": "英国签证或过境政策（按国籍确认）"},
    "巴黎": {"region": "international", "country": "法国", "tz": 1, "currency": "EUR", "visa_hint": "申根签证或过境政策（按国籍确认）"},
    "法兰克福": {"region": "international", "country": "德国", "tz": 1, "currency": "EUR", "visa_hint": "申根签证或过境政策（按国籍确认）"},
    "慕尼黑": {"region": "international", "country": "德国", "tz": 1, "currency": "EUR", "visa_hint": "申根签证或过境政策（按国籍确认）"},
    "阿姆斯特丹": {"region": "international", "country": "荷兰", "tz": 1, "currency": "EUR", "visa_hint": "申根签证或过境政策（按国籍确认）"},
    "罗马": {"region": "international", "country": "意大利", "tz": 1, "currency": "EUR", "visa_hint": "申根签证或过境政策（按国籍确认）"},
    "马德里": {"region": "international", "country": "西班牙", "tz": 1, "currency": "EUR", "visa_hint": "申根签证或过境政策（按国籍确认）"},
    "纽约": {"region": "international", "country": "美国", "tz": -5, "currency": "USD", "visa_hint": "美国签证或 EVUS/过境政策（按国籍与行程确认）"},
    "洛杉矶": {"region": "international", "country": "美国", "tz": -8, "currency": "USD", "visa_hint": "美国签证或 EVUS/过境政策（按国籍与行程确认）"},
    "旧金山": {"region": "international", "country": "美国", "tz": -8, "currency": "USD", "visa_hint": "美国签证或 EVUS/过境政策（按国籍与行程确认）"},
    "西雅图": {"region": "international", "country": "美国", "tz": -8, "currency": "USD", "visa_hint": "美国签证或 EVUS/过境政策（按国籍与行程确认）"},
    "芝加哥": {"region": "international", "country": "美国", "tz": -6, "currency": "USD", "visa_hint": "美国签证或 EVUS/过境政策（按国籍与行程确认）"},
    "温哥华": {"region": "international", "country": "加拿大", "tz": -8, "currency": "CAD", "visa_hint": "加拿大签证或过境政策（按国籍确认）"},
    "多伦多": {"region": "international", "country": "加拿大", "tz": -5, "currency": "CAD", "visa_hint": "加拿大签证或过境政策（按国籍确认）"},
    "悉尼": {"region": "international", "country": "澳大利亚", "tz": 10, "currency": "AUD", "visa_hint": "澳大利亚签证或过境政策（按国籍确认）"},
    "墨尔本": {"region": "international", "country": "澳大利亚", "tz": 10, "currency": "AUD", "visa_hint": "澳大利亚签证或过境政策（按国籍确认）"},
    "奥克兰": {"region": "international", "country": "新西兰", "tz": 12, "currency": "NZD", "visa_hint": "新西兰签证或过境政策（按国籍确认）"},
    "迪拜": {"region": "international", "country": "阿联酋", "tz": 4, "currency": "AED", "visa_hint": "阿联酋签证/免签或过境政策（按国籍确认）"},
    "多哈": {"region": "international", "country": "卡塔尔", "tz": 3, "currency": "QAR", "visa_hint": "卡塔尔签证/免签或过境政策（按国籍确认）"},
    "莫斯科": {"region": "international", "country": "俄罗斯", "tz": 3, "currency": "RUB", "visa_hint": "俄罗斯签证/电子签或过境政策（按国籍确认）"},
    "伊斯坦布尔": {"region": "international", "country": "土耳其", "tz": 3, "currency": "TRY", "visa_hint": "土耳其签证/电子签或过境政策（按国籍确认）"},
}
_MAINLAND_INFO = {"region": "mainland", "country": "中国大陆", "tz": 8, "currency": "CNY"}


def city_info(name: str | None) -> dict | None:
    """城市/机场名 → {region, country, tz, currency, visa_hint}；未知返回 None。"""
    text = str(name or "").strip()
    if not text:
        return None
    if text in CITY_REGIONS:
        return {"name": text, **CITY_REGIONS[text]}
    for city in sorted(CITY_REGIONS, key=len, reverse=True):
        if text.startswith(city):
            return {"name": city, **CITY_REGIONS[city]}
    if city_coordinates(text) is not None:
        return {"name": text, **_MAINLAND_INFO}
    return None


def route_region(route_or_origin: str | None, dest: str | None = None) -> str:
    """航线区域：domestic / hongkong_macau / taiwan / international（未知城市按 domestic）。"""
    if dest is None:
        text = str(route_or_origin or "").strip()
        for sep in ("-", "—", "－", "→"):
            if sep in text:
                origin, dest = (p.strip() for p in text.split(sep, 1))
                break
        else:
            return "domestic"
    else:
        origin = str(route_or_origin or "").strip()
        dest = str(dest).strip()
    regions = set()
    for city in (origin, dest):
        info = city_info(city)
        if info:
            regions.add(info["region"])
    if "international" in regions:
        return "international"
    if "taiwan" in regions:
        return "taiwan"
    if "hongkong" in regions or "macau" in regions:
        return "hongkong_macau"
    return "domestic"


def is_cross_border_route(route_or_origin: str | None, dest: str | None = None) -> bool:
    return route_region(route_or_origin, dest) != "domestic"


def combine_route_regions(regions: list[str]) -> str:
    """多程航线合并区域：任一国际→international；其次台湾、港澳。"""
    values = set(regions)
    if "international" in values:
        return "international"
    if "taiwan" in values:
        return "taiwan"
    if "hongkong_macau" in values or "hongkong" in values or "macau" in values:
        return "hongkong_macau"
    return "domestic"


def travel_advice(route: str | None) -> list[str]:
    """跨境航线证件/签证与时区提示（国内航线返回空列表）。"""
    text = str(route or "").strip()
    origin, dest = "", ""
    for sep in ("-", "—", "－", "→"):
        if sep in text:
            origin, dest = (p.strip() for p in text.split(sep, 1))
            break
    region = route_region(origin, dest)
    if region == "domestic":
        return []
    hints: list[str] = []
    if region == "hongkong_macau":
        hints.append("证件提示：往来港澳通行证及有效签注（检查签注次数与有效期）")
    elif region == "taiwan":
        hints.append("证件提示：大陆居民往来台湾通行证及有效签注/入台许可（按最新政策准备）")
    else:
        hints.append("证件提示：护照（建议有效期≥6个月）+ 目的地签证/免签/过境签（按国籍与行程确认）")
    info_o, info_d = city_info(origin), city_info(dest)
    if region == "international" and info_d and info_d.get("visa_hint"):
        hints.append(f"入境/签证：{info_d['visa_hint']}")
    if info_o and info_d:
        diff = int(info_d["tz"]) - int(info_o["tz"])
        if diff == 0:
            hints.append("时区提示：目的地与出发地同一时区（标准时区，夏令时可能变化）")
        else:
            direction = "快" if diff > 0 else "慢"
            hints.append(f"时区提示：目的地比出发地{direction} {abs(diff)} 小时（标准时区，夏令时可能变化）")
    hints.append("跨境/地区航班建议提前约 3 小时到机场，并确认行李直挂与转机签证要求")
    return hints


def city_coordinates(name: str | None) -> tuple[float, float] | None:
    """城市名 → (纬度, 经度)；容忍「成都天府」「长乐国际机场」这类带后缀写法（最长前缀匹配）。"""
    text = str(name or "").strip()
    if not text:
        return None
    if text in CITY_COORDS:
        return CITY_COORDS[text]
    for city_name in sorted(CITY_COORDS, key=len, reverse=True):
        if text.startswith(city_name):
            return CITY_COORDS[city_name]
    return None


def great_circle_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """两点球面距离（公里，haversine）。"""
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, h)))


def segment_distance_km(dep_city: str | None, arr_city: str | None) -> float | None:
    """航段城市间球面距离（公里）；任一城市未知返回 None。"""
    a = city_coordinates(dep_city)
    b = city_coordinates(arr_city)
    if a is None or b is None:
        return None
    return great_circle_km(a, b)


@dataclass(frozen=True)
class FlightFees:
    """一张机票的含税费用估算结果（元/人）。"""

    ticket_price: int
    airport_fee: int
    fuel_surcharge: int
    tax: int = 0

    @property
    def fees_total(self) -> int:
        return self.airport_fee + self.fuel_surcharge + self.tax

    @property
    def final_price(self) -> int:
        return self.ticket_price + self.airport_fee + self.fuel_surcharge + self.tax


def _segment_cross_border(dep_city: str | None, arr_city: str | None) -> bool:
    for city in (dep_city, arr_city):
        info = city_info(city)
        if info is not None and info.get("region") != "mainland":
            return True
    return False


def compute_flight_fees(
    ticket_price: int,
    segments: list[tuple[str | None, str | None]] | None = None,
    rule: FlightFeeRule | None = None,
) -> FlightFees:
    """按航段计算含税估算价。

    ``segments`` 为 ``[(出发城市, 到达城市), ...]``（中转行程多段）；缺省或为空时按 1 段处理。
    - 国内航段：机场建设费/燃油按国内标准（默认 50 + 80/150）；
    - 任一城市为港澳台/国际的航段：按跨境标准（机场建设费/燃油/境外税费估算，可配置）。
    关闭 ``include_fees`` 时费用为 0（``price`` 退化为票面价）。
    """
    rule = rule or DEFAULT_FEE_RULE
    ticket = max(0, int(ticket_price or 0))
    if not rule.include_fees:
        return FlightFees(ticket_price=ticket, airport_fee=0, fuel_surcharge=0, tax=0)

    segs = list(segments or [])
    if not segs:
        segs = [(None, None)]  # 至少收取 1 段
    airport_fee = 0
    fuel_surcharge = 0
    tax = 0
    for dep_city, arr_city in segs:
        distance = segment_distance_km(dep_city, arr_city)
        if _segment_cross_border(dep_city, arr_city):
            airport_fee += int(rule.international_airport_fee)
            tax += int(rule.international_tax_estimate)
            if distance is not None and distance <= rule.international_fuel_threshold_km:
                fuel_surcharge += int(rule.international_fuel_short)
            else:
                fuel_surcharge += int(rule.international_fuel_long)
        else:
            airport_fee += int(rule.airport_fee)
            if distance is not None and distance <= rule.distance_threshold_km:
                fuel_surcharge += int(rule.fuel_short)
            else:
                # 城市未知 / 超阈值：按长航线（或用户配置的长航线价）保守估算，避免低估含税价
                fuel_surcharge += int(rule.fuel_long)
    return FlightFees(
        ticket_price=ticket,
        airport_fee=airport_fee,
        fuel_surcharge=fuel_surcharge,
        tax=tax,
    )


def fee_breakdown_text(
    ticket_price: int, airport_fee: int, fuel_surcharge: int, tax: int = 0
) -> str:
    """人话明细：票面价 ¥475 + 机场建设费 ¥50 + 燃油附加费 ¥150（+ 境外税费 ¥120）（元/人）。"""
    text = (
        f"票面价 ¥{int(ticket_price)} + 机场建设费 ¥{int(airport_fee)}"
        f" + 燃油附加费 ¥{int(fuel_surcharge)}"
    )
    if tax:
        text += f" + 境外税费估算 ¥{int(tax)}"
    return text


# ---------- 乘客类型（成人/儿童/婴儿）票价与税费估算 ----------


@dataclass(frozen=True)
class PassengerCounts:
    adults: int = 1
    children: int = 0
    infants: int = 0

    @property
    def travelers(self) -> int:
        return self.adults + self.children + self.infants

    @property
    def seats(self) -> int:
        """占座人数：婴儿不占座（lap infant）。"""
        return self.adults + self.children

    @property
    def has_dependents(self) -> bool:
        return self.children > 0 or self.infants > 0


def _round_yuan(value: float) -> int:
    return max(0, int(round(value)))


def _assemble_passenger_fares(
    adult_ticket: int,
    adult_airport: int,
    adult_fuel: int,
    adult_tax: int,
    rule: FlightFeeRule,
    adults: int,
    children: int,
    infants: int,
    *,
    cross_border: bool = False,
) -> dict:
    adults = max(1, int(adults or 1))
    children = max(0, int(children or 0))
    infants = max(0, int(infants or 0))
    if cross_border:
        child_ticket = _round_yuan(adult_ticket * rule.international_child_ticket_factor)
        child_airport = _round_yuan(adult_airport * rule.international_child_airport_fee_factor)
        child_fuel = _round_yuan(adult_fuel * rule.international_child_fuel_factor)
        child_tax = _round_yuan(adult_tax * rule.international_child_tax_factor)
        infant_ticket = _round_yuan(adult_ticket * rule.international_infant_ticket_factor)
        infant_airport = _round_yuan(adult_airport * rule.international_infant_airport_fee_factor)
        infant_fuel = _round_yuan(adult_fuel * rule.international_infant_fuel_factor)
        infant_tax = _round_yuan(adult_tax * rule.international_infant_tax_factor)
    elif rule.include_fees:
        child_ticket = _round_yuan(adult_ticket * rule.child_ticket_factor)
        child_airport = max(0, int(rule.child_airport_fee))
        child_fuel = _round_yuan(adult_fuel * rule.child_fuel_factor)
        child_tax = 0
        infant_ticket = _round_yuan(adult_ticket * rule.infant_ticket_factor)
        infant_airport = max(0, int(rule.infant_airport_fee))
        infant_fuel = _round_yuan(adult_fuel * rule.infant_fuel_factor)
        infant_tax = 0
    else:
        child_ticket = _round_yuan(adult_ticket * rule.child_ticket_factor)
        child_airport = child_fuel = child_tax = 0
        infant_ticket = _round_yuan(adult_ticket * rule.infant_ticket_factor)
        infant_airport = infant_fuel = infant_tax = 0

    lines: list[dict] = []

    def add_line(
        kind: str, label: str, count: int, ticket: int, airport: int, fuel: int, tax: int
    ):
        if count <= 0:
            return
        unit_final = ticket + airport + fuel + tax
        lines.append(
            {
                "type": kind,
                "label": label,
                "count": count,
                "unit_ticket_price": ticket,
                "unit_airport_fee": airport,
                "unit_fuel_surcharge": fuel,
                "unit_tax": tax,
                "unit_final_price": unit_final,
                "subtotal": unit_final * count,
            }
        )

    add_line("adult", "成人", adults, adult_ticket, adult_airport, adult_fuel, adult_tax)
    add_line("child", "儿童", children, child_ticket, child_airport, child_fuel, child_tax)
    add_line("infant", "婴儿", infants, infant_ticket, infant_airport, infant_fuel, infant_tax)
    total_ticket = sum(line["unit_ticket_price"] * line["count"] for line in lines)
    total_airport = sum(line["unit_airport_fee"] * line["count"] for line in lines)
    total_fuel = sum(line["unit_fuel_surcharge"] * line["count"] for line in lines)
    total_tax = sum(line["unit_tax"] * line["count"] for line in lines)
    return {
        "passengers": {
            "adults": adults,
            "children": children,
            "infants": infants,
            "seats": adults + children,
            "travelers": adults + children + infants,
        },
        "lines": lines,
        "total_ticket_price": total_ticket,
        "total_airport_fee": total_airport,
        "total_fuel_surcharge": total_fuel,
        "total_tax": total_tax,
        "total_price": total_ticket + total_airport + total_fuel + total_tax,
        "currency": "CNY",
        "cross_border": bool(cross_border),
    }


def compute_passenger_fares(
    ticket_price: int,
    segments: list[tuple[str | None, str | None]] | None = None,
    rule: FlightFeeRule | None = None,
    *,
    adults: int = 1,
    children: int = 0,
    infants: int = 0,
    cross_border: bool | None = None,
) -> dict:
    """按乘客构成估算总票价与税费（元），返回可序列化 dict。"""
    rule = rule or DEFAULT_FEE_RULE
    base = compute_flight_fees(ticket_price, segments, rule)
    if cross_border is None:
        cross_border = any(
            _segment_cross_border(dep, arr) for dep, arr in (segments or [])
        )
    return _assemble_passenger_fares(
        base.ticket_price,
        base.airport_fee,
        base.fuel_surcharge,
        base.tax,
        rule,
        adults,
        children,
        infants,
        cross_border=bool(cross_border),
    )


def passenger_fares_from_event(
    payload: dict,
    rule: FlightFeeRule | None = None,
    *,
    adults: int = 1,
    children: int = 0,
    infants: int = 0,
) -> dict:
    """基于事件 payload 的成人价/含税明细，估算含儿童/婴儿的整单总价。"""
    rule = rule or DEFAULT_FEE_RULE
    if payload.get("ticket_price") is not None:
        ticket = int(payload.get("ticket_price") or 0)
        airport = int(payload.get("airport_fee") or 0)
        fuel = int(payload.get("fuel_surcharge") or 0)
        tax = int(payload.get("tax") or 0)
    else:
        # 无税费明细（Mock/旧事件）：把 price 当作唯一票面成本，附加费按 0 处理
        ticket, airport, fuel, tax = int(payload.get("price") or 0), 0, 0, 0
    if not rule.include_fees:
        airport = fuel = tax = 0
    cross_border = is_cross_border_route(payload.get("route"))
    return _assemble_passenger_fares(
        ticket,
        airport,
        fuel,
        tax,
        rule,
        adults,
        children,
        infants,
        cross_border=cross_border,
    )


def summarize_passenger_fares(breakdown: dict) -> str:
    """人话摘要：2 成人 + 1 儿童 + 1 婴儿，共 ¥xxxx（成人 ¥x + 儿童 ¥y + 婴儿 ¥z）。"""
    if not breakdown:
        return ""
    parts = []
    for line in breakdown.get("lines") or []:
        parts.append(f"{line['count']} {line['label']} ¥{line['subtotal']}")
    return f"估算总价 ¥{breakdown.get('total_price', 0)}（{' + '.join(parts)}）"
