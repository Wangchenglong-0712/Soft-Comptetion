"""航班过滤纯函数测试：抽取到 flight_filters 后行为与原因码保持一致。"""

from __future__ import annotations

from datetime import datetime

from app.services.flight_filters import ineligible_reason, is_departed


def _leg(**overrides):
    base = {
        "direct_only": False,
        "flight_nos": set(),
        "cabin": None,
        "airline": None,
        "max_duration_hours": None,
        "arrive_before": None,
        "min_checked_baggage_kg": None,
        "refundable": None,
        "changeable": None,
        "fare_tier": None,
        "time_pref": None,
    }
    base.update(overrides)
    return base


def _flight(**overrides):
    base = {
        "flight_no": "ZH9494",
        "seats": 9,
        "date": "2027-02-14",
        "depart_time": "18:50",
        "arr_time": "21:55",
        "duration_min": 185,
        "journey_type": "直达",
        "airline": "深航",
        "cabin_class": "经济舱",
        "baggage_kg": "20kg",
        "refundable": True,
        "changeable": True,
        "fare_tier": "standard",
    }
    base.update(overrides)
    return base


def test_ineligible_reason_codes_cover_preferences_and_budget():
    now = datetime(2027, 2, 14, 12, 0)
    assert ineligible_reason(_flight(), _leg(), now) is None
    cases = [
        (_flight(seats=0), _leg(), "sold_out_or_invalid"),
        (_flight(date="2027-02-13"), _leg(), "departed"),
        (_flight(journey_type="中转"), _leg(direct_only=True), "not_direct"),
        (_flight(flight_no="MF1111"), _leg(flight_nos={"ZH9494"}), "flight_no_mismatch"),
        (_flight(cabin_class="商务舱"), _leg(cabin="economy"), "cabin_mismatch"),
        (_flight(airline="国航"), _leg(airline="深航"), "airline_mismatch"),
        (_flight(duration_min=400), _leg(max_duration_hours=3), "duration_exceeded"),
        (_flight(arr_time="23:30", duration_min=280), _leg(arrive_before="22:00"), "arrive_too_late"),
        (_flight(baggage_kg="10kg"), _leg(min_checked_baggage_kg="20"), "baggage_insufficient"),
        (_flight(refundable=False), _leg(refundable="true"), "refundable_mismatch"),
        (_flight(changeable=False), _leg(changeable="true"), "changeable_mismatch"),
        (_flight(fare_tier=None), _leg(fare_tier="premium"), "fare_tier_mismatch"),
        (_flight(date="2027-02-15", depart_time="09:00"), _leg(time_pref="晚"), "time_pref_mismatch"),
        (_flight(date="2027-02-15", depart_time="bad"), _leg(time_pref="晚"), "time_pref_mismatch"),
    ]
    for flight, leg, expected in cases:
        assert ineligible_reason(flight, leg, now) == expected


def test_is_departed_handles_same_day_and_future_and_past():
    now = datetime(2027, 2, 14, 12, 30)
    assert is_departed(_flight(depart_time="12:00", date="2027-02-14"), now) is True
    assert is_departed(_flight(depart_time="18:00", date="2027-02-14"), now) is False
    assert is_departed(_flight(date="2027-02-13"), now) is True
    assert is_departed(_flight(date="2027-02-15"), now) is False
    assert is_departed(_flight(date="", depart_time="00:00"), now) is False
