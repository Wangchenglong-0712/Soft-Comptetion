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
    """含税费用规则（金额单位：元）。默认值 = 2026-12-05 起国内航线成人标准。"""

    include_fees: bool = True
    airport_fee: int = 50
    fuel_short: int = 80
    fuel_long: int = 150
    distance_threshold_km: int = 800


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
    "香港": (22.3193, 114.1694),
    "澳门": (22.1987, 113.5439),
    "台北": (25.0330, 121.5654),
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
}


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

    @property
    def fees_total(self) -> int:
        return self.airport_fee + self.fuel_surcharge

    @property
    def final_price(self) -> int:
        return self.ticket_price + self.airport_fee + self.fuel_surcharge


def compute_flight_fees(
    ticket_price: int,
    segments: list[tuple[str | None, str | None]] | None = None,
    rule: FlightFeeRule | None = None,
) -> FlightFees:
    """按航段计算含税估算价。

    ``segments`` 为 ``[(出发城市, 到达城市), ...]``（中转行程多段）；缺省或为空时按 1 段处理。
    关闭 ``include_fees`` 时费用为 0（``price`` 退化为票面价）。
    """
    rule = rule or DEFAULT_FEE_RULE
    ticket = max(0, int(ticket_price or 0))
    if not rule.include_fees:
        return FlightFees(ticket_price=ticket, airport_fee=0, fuel_surcharge=0)

    segs = list(segments or [])
    if not segs:
        segs = [(None, None)]  # 至少收取 1 段
    airport_fee = 0
    fuel_surcharge = 0
    for dep_city, arr_city in segs:
        airport_fee += int(rule.airport_fee)
        distance = segment_distance_km(dep_city, arr_city)
        if distance is not None and distance <= rule.distance_threshold_km:
            fuel_surcharge += int(rule.fuel_short)
        else:
            # 城市未知 / 超阈值：按长航线（或用户配置的长航线价）保守估算，避免低估含税价
            fuel_surcharge += int(rule.fuel_long)
    return FlightFees(
        ticket_price=ticket, airport_fee=airport_fee, fuel_surcharge=fuel_surcharge
    )


def fee_breakdown_text(ticket_price: int, airport_fee: int, fuel_surcharge: int) -> str:
    """人话明细：票面价 ¥475 + 机场建设费 ¥50 + 燃油附加费 ¥150（元/人）。"""
    return (
        f"票面价 ¥{int(ticket_price)} + 机场建设费 ¥{int(airport_fee)}"
        f" + 燃油附加费 ¥{int(fuel_surcharge)}"
    )
