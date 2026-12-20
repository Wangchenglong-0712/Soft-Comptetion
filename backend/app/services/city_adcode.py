"""城市名 → 高德 adcode 映射：让真实巡检的决策卡也能带上目的地天气预报。

只覆盖常见通航城市；未命中时返回 None（天气是点缀能力，绝不阻塞主链路）。
"""

from __future__ import annotations

CITY_ADCODE: dict[str, str] = {
    # 直辖市
    "北京": "110000",
    "上海": "310000",
    "天津": "120000",
    "重庆": "500000",
    # 福建 / 华东
    "福州": "350100",
    "厦门": "350200",
    "泉州": "350500",
    "杭州": "330100",
    "宁波": "330200",
    "南京": "320100",
    "苏州": "320500",
    "无锡": "320200",
    "合肥": "340100",
    "济南": "370100",
    "青岛": "370200",
    "南昌": "360100",
    # 华南
    "广州": "440100",
    "深圳": "440300",
    "珠海": "440400",
    "南宁": "450100",
    "海口": "460100",
    "三亚": "460200",
    "香港": "810000",
    "澳门": "820000",
    "台北": "710000",
    # 西南 / 西北
    "成都": "510100",
    "昆明": "530100",
    "贵阳": "520100",
    "拉萨": "540100",
    "西安": "610100",
    "兰州": "620100",
    "西宁": "630100",
    "银川": "640100",
    "乌鲁木齐": "650100",
    # 华中 / 华北 / 东北
    "武汉": "420100",
    "长沙": "430100",
    "郑州": "410100",
    "太原": "140100",
    "石家庄": "130100",
    "呼和浩特": "150100",
    "沈阳": "210100",
    "大连": "210200",
    "长春": "220100",
    "哈尔滨": "230100",
}


def city_adcode(city: str | None) -> str | None:
    """城市名 → adcode；容忍「成都天府」这类带机场后缀的写法（最长前缀匹配）。"""
    name = str(city or "").strip()
    if not name:
        return None
    if name in CITY_ADCODE:
        return CITY_ADCODE[name]
    for city_name in sorted(CITY_ADCODE, key=len, reverse=True):
        if name.startswith(city_name):
            return CITY_ADCODE[city_name]
    return None


def route_destination_adcode(route: str | None) -> str | None:
    """航线「出发-到达」→ 目的地城市 adcode。"""
    text = str(route or "")
    if "-" not in text:
        return None
    _, dest = text.split("-", 1)
    return city_adcode(dest)
