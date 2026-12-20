"""委托单解析引擎测试：LLM 路径（MockTransport）+ 规则兜底路径。"""

import json
from datetime import date, datetime

import httpx

from app.config import Settings
from app.engines.order_parser import OrderParser
from app.services.clock import end_of_day, local_to_utc
from app.services.llm_client import DeepSeekClient

# 固定"今天"为 2026-12-20（周日），保证相对日期换算可断言
NOW = datetime(2026, 12, 20, 10, 0)


def make_parser_with_llm(response_json: dict | None = None, *, status: int = 200) -> OrderParser:
    content = json.dumps(response_json or {}, ensure_ascii=False)

    def handler(request: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status, json={"error": "boom"})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    settings = Settings(deepseek_api_key="sk-test", deepseek_base_url="http://testserver")
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://testserver")
    return OrderParser(DeepSeekClient(settings, http), now_fn=lambda: NOW)


# ---------- 规则兜底路径 ----------


def test_rules_parses_ticket_demo_phrase():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效")

    assert spec.parse_mode == "rules"
    assert spec.target == "梵高光影艺术展"
    assert spec.category.value == "ticket"
    assert spec.quantity == 2
    assert spec.budget_max == 200
    assert spec.conditions["date"] == "2026-12-26"  # 周六
    # 周五(12-25) 23:59:59 本地 → UTC
    assert spec.valid_until == local_to_utc(end_of_day(date(2026, 12, 25)))
    assert spec.follow_up_questions == []


def test_rules_parses_flight_demo_phrase():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse(
        "帮我蹲2月14日MU5108的机票，预算800，两张，出现先问我，2月13日前有效"
    )

    assert spec.category.value == "flight"
    assert spec.conditions["flight_no"] == "MU5108"
    assert spec.conditions["date"] == "2027-02-14"  # 2月 < 12月，按明年
    assert spec.quantity == 2
    assert spec.budget_max == 800
    assert spec.valid_until == local_to_utc(end_of_day(date(2027, 2, 13)))
    assert spec.target == "MU5108"


def test_rules_parses_relative_days_flight_phrase():
    """话术四（天气演示）："后天MU5209" → 日期换算为 today+2。"""
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("帮我蹲后天MU5209的特价机票，预算800，一张，出现先问我")

    assert spec.category.value == "flight"
    assert spec.conditions["flight_no"] == "MU5209"
    assert spec.conditions["date"] == "2026-12-22"  # 2026-12-20 + 2 天
    assert spec.quantity == 1
    assert spec.budget_max == 800


def test_rules_parses_flight_route_and_time_pref():
    """机票聚焦：航线 + 晚班偏好解析。"""
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse(
        "帮我蹲2月14日福州到成都的晚班机票，预算800，两张，出现先问我"
    )

    assert spec.category.value == "flight"
    assert spec.conditions["route"] == "福州-成都"
    assert spec.conditions["date"] == "2027-02-14"
    assert spec.conditions["time_pref"] == "晚"
    assert spec.target == "福州-成都"
    assert spec.quantity == 2
    assert spec.budget_max == 800


def test_rules_parses_route_with_flight_no():
    """话术带航班号：target 为 "MU5209 福州-成都"。"""
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("帮我蹲后天MU5209福州到成都的特价机票，预算800，一张")

    assert spec.conditions["flight_no"] == "MU5209"
    assert spec.conditions["route"] == "福州-成都"
    assert spec.target == "MU5209 福州-成都"


def test_rules_parses_morning_pref():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("帮我蹲2月15日福州飞成都的早班机票，预算900，一张")
    assert spec.conditions["time_pref"] == "早"
    assert spec.conditions["route"] == "福州-成都"


def test_rules_parses_tomorrow_restaurant_phrase():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("帮我蹲明晚海底捞·软件园店的空位，四个人")
    assert spec.conditions["date"] == "2026-12-21"  # 明天
    assert spec.category.value == "restaurant"


def test_rules_parses_restaurant_phrase():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("帮我蹲周六晚上海底捞·软件园店的空位，四个人，周五前有效")

    assert spec.category.value == "restaurant"
    assert spec.quantity == 4
    assert spec.target == "海底捞·软件园店"
    assert spec.conditions["date"] == "2026-12-26"
    # 缺预算 → 追问
    assert any("预算" in q for q in spec.follow_up_questions)


def test_rules_missing_budget_asks_follow_up():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("帮我蹲周六的梵高光影艺术展退票，两张")
    assert spec.budget_max is None
    assert any("预算" in q for q in spec.follow_up_questions)


def test_empty_input_asks_goal():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("")
    assert spec.target == ""
    assert spec.follow_up_questions


# ---------- LLM 路径 ----------


def test_llm_path_produces_spec():
    llm_json = {
        "target": "梵高光影艺术展",
        "category": "ticket",
        "conditions": {"date": "2026-12-26"},
        "quantity": 2,
        "budget_max": 200,
        "alternatives": ["周日场"],
        "valid_until": "2026-12-25 23:59:59",
        "follow_up_questions": [],
    }
    parser = make_parser_with_llm(llm_json)
    spec = parser.parse("帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效")

    assert spec.parse_mode == "llm"
    assert spec.target == "梵高光影艺术展"
    assert spec.quantity == 2
    assert spec.budget_max == 200
    assert spec.alternatives == ["周日场"]
    # LLM 给的是本地时间，解析器负责换算成 UTC
    assert spec.valid_until == local_to_utc(datetime(2026, 12, 25, 23, 59, 59))


def test_llm_failure_falls_back_to_rules():
    parser = make_parser_with_llm(status=500)
    spec = parser.parse("帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效")

    assert spec.parse_mode == "rules"
    assert spec.target == "梵高光影艺术展"
    assert spec.budget_max == 200


def test_llm_invalid_output_falls_back_to_rules():
    parser = make_parser_with_llm({"category": "cinema", "target": "x"})
    spec = parser.parse("帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效")

    assert spec.parse_mode == "rules"


# ---------- 纵深解析：灵活日期 / 出行偏好 / 往返 / 一句话改单 ----------


def test_rules_parses_next_week_window():
    """“下周” → 下周一~下周日（NOW=2026-12-20 周日）。"""
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("帮我盯下周福州到成都的机票，哪天便宜哪天走，直飞，经济舱，预算800，一张")

    assert spec.category.value == "flight"
    assert spec.conditions["route"] == "福州-成都"
    assert spec.conditions["date_start"] == "2026-12-21"
    assert spec.conditions["date_end"] == "2026-12-27"
    assert "date" not in spec.conditions
    assert spec.conditions["direct_only"] == "true"
    assert spec.conditions["cabin"] == "economy"
    assert spec.budget_max == 800
    assert spec.quantity == 1


def test_rules_parses_explicit_date_range():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("帮我盯12月22日到24日福州到成都的机票，预算800，一张")

    assert spec.conditions["date_start"] == "2026-12-22"
    assert spec.conditions["date_end"] == "2026-12-24"


def test_rules_parses_preferences():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse(
        "帮我盯2月14日MU5108和MU5209福州到成都的晚班机票，国航直飞，经济舱，预算800，两张"
    )

    assert spec.conditions["flight_no"] == "MU5108,MU5209"
    assert spec.conditions["time_pref"] == "晚"
    assert spec.conditions["direct_only"] == "true"
    assert spec.conditions["airline"] == "国航"
    assert spec.conditions["cabin"] == "economy"


def test_rules_parses_roundtrip():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("帮我盯福州到成都的往返机票，预算1000，去程2月14日，回程2月21日，各一张")

    assert spec.category.value == "flight"
    assert spec.target == "福州-成都 往返"
    assert spec.conditions["round_trip"] == "1"
    assert spec.conditions["route"] == "福州-成都"
    assert spec.conditions["date"] == "2027-02-14"
    assert spec.conditions["back_route"] == "成都-福州"
    assert spec.conditions["back_date"] == "2027-02-21"
    assert spec.quantity == 1
    assert spec.budget_max == 1000


def test_rules_parses_roundtrip_alt_phrasing():
    parser = OrderParser(now_fn=lambda: NOW)
    spec = parser.parse("福州到成都往返机票，2月14日去，2月21日回，预算1000，一张")
    assert spec.conditions.get("round_trip") == "1"
    assert spec.conditions.get("back_date") == "2027-02-21"


# ---------- 一句话改委托（规则解析） ----------


def test_update_rules_budget():
    parser = OrderParser(now_fn=lambda: NOW)
    out = parser.parse_update("预算改成700", {"target": "福州-成都"})
    assert out.patch == {"budget_max": 700}
    assert out.parse_mode == "rules"


def test_update_rules_quantity_and_date():
    parser = OrderParser(now_fn=lambda: NOW)
    out = parser.parse_update("改到后天出发，改成三张", {"target": "福州-成都"})
    assert out.patch["date"] == "2026-12-22"
    assert out.patch["quantity"] == 3


def test_update_rules_preferences():
    parser = OrderParser(now_fn=lambda: NOW)
    out = parser.parse_update("只要直飞，晚班也行，国航", {"target": "福州-成都"})
    assert out.patch["direct_only"] == "true"
    assert out.patch["time_pref"] == "晚"
    assert out.patch["airline"] == "国航"


def test_update_rules_unknown_text_gives_hint():
    parser = OrderParser(now_fn=lambda: NOW)
    out = parser.parse_update("嗯……就那样吧", {"target": "福州-成都"})
    assert out.patch == {}
    assert "换个说法" in out.reply
