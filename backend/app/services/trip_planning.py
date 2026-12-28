"""多模态 AI 行程规划（P2-2）：订单事实 + 天气 + 地图距离 + 截图/文字补充 → 可执行行程方案。

可信约束：
- 只用传入事实（订单、快照、天气、城市经纬度距离、图片识别、用户备注）；
- 云端 LLM 输出做数字事实校验：出现输入事实中不存在的数字即拒绝并回退本地规划；
- 视觉/文本模型不可用时优雅降级，明确告知图片未识别，不编造图片内容；
- 只给建议，不自动改单、不代付。
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import date as date_cls

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.models import (
    DecisionCard,
    DelegationOrder,
    FlightOfferSnapshot,
    TripPlan,
)
from app.services.ai_audit import AIAuditService
from app.services.ai_policy import cloud_allowed_for
from app.services.city_adcode import city_adcode
from app.services.clock import shanghai_now, utc_to_local
from app.services.flight_fees import PRICE_BASIS_FINAL, segment_distance_km
from app.services.llm_client import (
    DeepSeekClient,
    LLMError,
    VisionClient,
    chat_json_with_usage,
    extract_json_with_usage,
)
from app.services.local_ai import LocalAIEngine

logger = logging.getLogger(__name__)

DISCLAIMER = "行程规划为 AI 辅助建议，航班动态、天气与地面交通请以官方最新信息为准"


class TripPlanningError(ValueError):
    """委托单不支持行程规划（如非机票）。"""


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", str(text or "")))


def _strip_generic_suggestions(text: str) -> str:
    """去掉通用建议里的时间点/时长/容量（如 17:00、提前 2 小时、100ml），不当作事实数字。"""
    cleaned = re.sub(r"\d{1,2}:\d{2}", " ", str(text or ""))
    cleaned = re.sub(
        r"\d+(?:\.\d+)?\s*(?:小时|分钟|天|ml|mL|ML|Wh|wh|cm|kg|公里|km)", " ", cleaned
    )
    return cleaned


def _grounded(output: dict, allowed_text: str) -> bool:
    """LLM 输出中出现的数字必须全部来自输入事实/备注（防止编造价格、航班号、日期等）。

    通用建议时间/时长（如“提前 2 小时到机场”“17:00 出发”“100ml”）会先被剔除；
    价格/金额/日期/距离等非通用数字若凭空出现（如编造 1234 元）则判定为幻觉并拒绝。
    """
    allowed = _numbers(allowed_text)
    output_text = _strip_generic_suggestions(json.dumps(output, ensure_ascii=False))
    return _numbers(output_text).issubset(allowed)


class TripPlanningService:
    def __init__(
        self,
        session_factory: sessionmaker,
        settings: Settings,
        *,
        weather_client=None,
        intel=None,
        llm: DeepSeekClient | None = None,
        vision: VisionClient | None = None,
        local_engine: LocalAIEngine | None = None,
        audit: AIAuditService | None = None,
        ai_policy=None,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._weather = weather_client
        self._intel = intel
        self._llm = llm
        self._vision = vision
        self._local = local_engine or LocalAIEngine(enabled=settings.local_ai_enabled)
        self._audit = audit
        self._ai_policy = ai_policy
        self._now_fn = now_fn or shanghai_now

    def _cloud_allowed(self, user_id: str | None) -> bool:
        return cloud_allowed_for(self._ai_policy, user_id)

    def _record(self, **kwargs) -> int | None:
        if self._audit is None:
            return None
        return self._audit.record(**kwargs)

    def _load_facts(self, order_id: int) -> tuple[DelegationOrder, dict]:
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            if order.category.value != "flight":
                raise TripPlanningError("仅机票委托支持 AI 行程规划")
            cond = dict(order.conditions or {})
            route = str(cond.get("route") or "")
            origin = route.split("-", 1)[0] if "-" in route else ""
            destination = route.split("-", 1)[1] if "-" in route else ""
            dates = []
            for key in ("date", "back_date"):
                if cond.get(key):
                    dates.append(str(cond[key]))
            if not dates and cond.get("date_start"):
                dates.append(str(cond["date_start"]))
            # 最近一张决策卡 / 最新报价快照补充航班号、起飞时间、舱等
            latest_card = session.scalars(
                select(DecisionCard)
                .where(DecisionCard.order_id == order_id)
                .order_by(DecisionCard.id.desc())
                .limit(1)
            ).first()
            offer = None
            if route and dates:
                basis = PRICE_BASIS_FINAL if self._settings.flight_fare_include_fees else "ticket"
                offer = session.scalars(
                    select(FlightOfferSnapshot)
                    .where(
                        FlightOfferSnapshot.route == route,
                        FlightOfferSnapshot.date.in_(dates),
                        FlightOfferSnapshot.price_basis == basis,
                    )
                    .order_by(FlightOfferSnapshot.observed_at.desc(), FlightOfferSnapshot.id.desc())
                    .limit(1)
                ).first()
            session.expunge(order)
        facts = {
            "order_id": order.id,
            "target": order.target,
            "route": route,
            "origin": origin,
            "destination": destination,
            "date": cond.get("date") or cond.get("date_start") or dates[0] if dates else None,
            "back_date": cond.get("back_date"),
            "round_trip": cond.get("round_trip") == "1",
            "budget_max": order.budget_max,
            "quantity": order.quantity,
            "status": order.status.value,
            "conditions": {
                k: v for k, v in cond.items() if k in ("date", "date_start", "date_end", "time_pref", "direct_only", "cabin", "airline", "flight_no")
            },
            "flight_no": (offer.flight_no if offer and offer.flight_no else cond.get("flight_no") or ""),
            "airline": (offer.airline if offer and offer.airline else cond.get("airline") or ""),
            "depart_time": (offer.depart_time if offer and offer.depart_time else ""),
            "cabin_class": (offer.cabin_class if offer and offer.cabin_class else cond.get("cabin") or ""),
            "price": (offer.price if offer else None),
            "weather": (latest_card.weather if latest_card and latest_card.weather else None),
            "weather_back": None,
            "distance_km": segment_distance_km(origin, destination) if origin and destination else None,
            "destination_adcode": city_adcode(destination) if destination else None,
            "latest_card_title": latest_card.title if latest_card else None,
            "map_note": None,
        }
        if facts["distance_km"]:
            facts["map_note"] = (
                f"{origin}→{destination} 航线直线距离约 {round(facts['distance_km'])} km"
                "（按城市经纬度球面距离估算）"
            )
        # 天气：优先决策卡已有摘要，否则尝试高德天气（无 key/失败静默缺失）
        if self._weather is not None and facts["destination"] and facts["date"]:
            adcode = facts["destination_adcode"]
            if adcode and not facts["weather"]:
                facts["weather"] = self._weather.forecast_brief(adcode, facts["date"])
            if facts["round_trip"] and facts["back_date"] and origin:
                back_adcode = city_adcode(origin)
                if back_adcode:
                    facts["weather_back"] = self._weather.forecast_brief(
                        back_adcode, str(facts["back_date"])
                    )
        # 免 Key 公开情报：Open-Meteo 天气/空气质量、NOAA 机场气象、高德接驳、节假日、汇率、OpenSky
        live_intel = None
        if self._intel is not None:
            try:
                live_intel = self._intel.trip_context(
                    route,
                    str(facts["date"]) if facts.get("date") else None,
                    flight_no=str(facts.get("flight_no") or cond.get("flight_no") or "") or None,
                    back_date=str(facts["back_date"]) if facts.get("back_date") else None,
                )
            except Exception:  # noqa: BLE001 - 外部情报失败不阻塞行程规划
                logger.warning("行程规划外部情报聚合失败（忽略）", exc_info=True)
                live_intel = None
        if isinstance(live_intel, dict):
            dest_weather = ((live_intel.get("destination") or {}).get("weather") or {})
            if not facts.get("weather") and dest_weather.get("brief"):
                facts["weather"] = dest_weather["brief"]
            transfer = live_intel.get("ground_transfer") or {}
            route_info = transfer.get("route") if isinstance(transfer, dict) else None
            if isinstance(route_info, dict) and route_info.get("distance_km") is not None:
                note = f"{transfer.get('city') or '目的地'}机场到市区约 {route_info['distance_km']} km"
                if route_info.get("duration_minutes"):
                    note += f" / 驾车约 {route_info['duration_minutes']} 分钟"
                note += "（高德路径规划，实时路况以实际为准）"
                facts["map_note"] = f"{facts['map_note']}；{note}" if facts.get("map_note") else note
        facts["live_intel"] = live_intel
        return order, facts

    def _vision_extract(self, image_b64: str, media_type: str) -> tuple[dict, dict]:
        if self._vision is None or not getattr(self._vision, "configured", True):
            raise LLMError("未配置多模态模型（AI_VISION_API_KEY 或 DEEPSEEK_API_KEY + deepseek-flash）")
        prompt = (
            "你是「望航」的行程图片识别器。请从图片（酒店/机票/行程/聊天截图）中提取与出行相关的信息。"
            "只输出 JSON：{\"recognized_text\": \"...\", \"facts\": [{\"title\": \"...\", \"detail\": \"...\"}], "
            "\"notes\": \"...\"}。只提取明确出现的信息，不要编造。"
        )
        data, usage = extract_json_with_usage(
            self._vision, prompt, "请提取图片中的行程相关事实并输出 JSON。", image_b64, media_type
        )
        return (data if isinstance(data, dict) else {}), usage

    def build_plan(
        self,
        order_id: int,
        *,
        notes: str = "",
        image_b64: str | None = None,
        image_media_type: str = "image/png",
    ) -> dict:
        started = time.monotonic()
        order, facts = self._load_facts(order_id)
        cloud_allowed = self._cloud_allowed(order.user_id)
        notes = (notes or "").strip()[:500]
        image_facts: list[dict] = []
        image_note: str | None = None
        image_used = False
        if image_b64 and not cloud_allowed:
            image_note = "已开启仅本地 AI：图片不上传云端，本次仅使用订单事实与文字备注"
        if image_b64 and cloud_allowed:
            v_started = time.monotonic()
            try:
                vision_data, vision_usage = self._vision_extract(image_b64, image_media_type)
                image_used = True
                for item in vision_data.get("facts") or []:
                    if isinstance(item, dict):
                        image_facts.append(
                            {
                                "title": str(item.get("title") or "图片信息")[:80],
                                "detail": str(item.get("detail") or "")[:300],
                            }
                        )
                if not image_facts and vision_data.get("recognized_text"):
                    image_facts.append(
                        {"title": "图片识别文字", "detail": str(vision_data.get("recognized_text"))[:300]}
                    )
                self._record(
                    purpose="trip_plan_vision",
                    provider="vision",
                    model=getattr(self._vision, "model", self._settings.ai_vision_model),
                    mode="cloud",
                    status="ok",
                    latency_ms=int((time.monotonic() - v_started) * 1000),
                    user_id=order.user_id,
                    order_id=order.id,
                    input_summary=f"订单 #{order.id} 图片 {image_media_type}",
                    output_summary="；".join(item["title"] for item in image_facts) or "已识别",
                    checks_passed=True,
                    detail={"facts_count": len(image_facts)},
                    usage=vision_usage,
                )
            except LLMError as exc:
                image_note = f"图片识别失败或未配置多模态模型，已仅使用订单/文字信息：{str(exc)[:120]}"
                self._record(
                    purpose="trip_plan_vision",
                    provider="vision",
                    model=getattr(self._vision, "model", self._settings.ai_vision_model),
                    mode="fallback",
                    status="fallback",
                    latency_ms=int((time.monotonic() - v_started) * 1000),
                    user_id=order.user_id,
                    order_id=order.id,
                    input_summary=f"订单 #{order.id} 图片 {image_media_type}",
                    output_summary="图片未识别，降级为订单事实 + 文字",
                    checks_passed=False,
                    detail={"error": str(exc)[:200]},
                )
        facts = {
            **facts,
            "notes": notes,
            "image_facts": image_facts,
            "weather_back": facts.get("weather_back"),
        }
        local_plan = self._local.plan_trip(facts)
        source = "local_model"
        provider = "local"
        model = "local-trip-planner-v1"
        mode = "local"
        status = "ok"
        checks_passed: bool | None = True
        fallback_reason: str | None = None
        llm_detail: dict = {}

        # 云端 LLM 自然语言增强（可选；用户开启仅本地 AI 时跳过）：数字必须全部来自事实，否则回退本地规划
        if self._llm is not None and self._settings.ai_trip_plan_enabled and cloud_allowed:
            l_started = time.monotonic()
            system_prompt = (
                "你是「望航」的行程规划助手。只能使用给定事实 JSON 中的信息，不得编造价格、航班号、时间、距离。\n"
                "只输出 JSON：{\"summary\": \"一句话总结\", \"tips\": [\"建议1\", \"建议2\"], "
                "\"timeline_additions\": [{\"time\": \"时间\", \"title\": \"标题\", \"detail\": \"详情\"}], "
                "\"checklist_additions\": [\"额外携带物品\"]}。\n"
                "注意：所有数字（包括日期、时间、金额）必须原样来自事实或用户备注，否则不要写。"
            )
            narrative_usage = None
            try:
                data, narrative_usage = chat_json_with_usage(
                    self._llm, system_prompt, json.dumps(facts, ensure_ascii=False)
                )
                allowed_text = json.dumps(facts, ensure_ascii=False)
                if not _grounded(data, allowed_text):
                    raise LLMError("LLM 输出包含事实之外的数字，已拒绝（防幻觉）")
                summary = str(data.get("summary") or "").strip()
                tips = [str(t) for t in (data.get("tips") or []) if str(t).strip()][:6]
                additions = [
                    {
                        "time": str(item.get("time") or "AI 建议"),
                        "title": str(item.get("title") or "行程建议"),
                        "detail": str(item.get("detail") or "")[:300],
                    }
                    for item in (data.get("timeline_additions") or [])
                    if isinstance(item, dict)
                ][:6]
                check_add = [str(t) for t in (data.get("checklist_additions") or []) if str(t).strip()][:6]
                plan = {
                    **local_plan,
                    "summary": summary or local_plan["summary"],
                    "tips": tips or local_plan["tips"],
                    "timeline": additions + local_plan["timeline"],
                    "checklist_additions": list(dict.fromkeys(local_plan["checklist_additions"] + check_add)),
                    "source": "cloud_llm",
                    "model": getattr(self._llm, "model", self._settings.deepseek_model),
                }
                source, provider, model, mode = (
                    "cloud_llm", "deepseek", getattr(self._llm, "model", self._settings.deepseek_model), "cloud",
                )
                llm_detail = {"latency_ms": int((time.monotonic() - l_started) * 1000)}
            except LLMError as exc:
                fallback_reason = str(exc)[:160]
                status = "fallback"
                checks_passed = "事实之外的数字" not in str(exc)
                logger.warning("行程规划云端增强失败，使用本地规划: %s", exc)
                plan = local_plan
            self._record(
                purpose="trip_plan_narrative",
                provider="deepseek" if status == "ok" else "local",
                model=model if status == "ok" else "local-trip-planner-v1",
                mode=mode if status == "ok" else "fallback",
                status=status,
                latency_ms=int((time.monotonic() - l_started) * 1000),
                user_id=order.user_id,
                order_id=order.id,
                input_summary=f"订单 #{order.id} {facts.get('route')} {facts.get('date')}",
                output_summary=plan.get("summary", ""),
                checks_passed=checks_passed,
                detail={"fallback_reason": fallback_reason, **llm_detail},
                usage=narrative_usage,
            )
        else:
            plan = local_plan
            self._record(
                purpose="trip_plan_narrative",
                provider="local",
                model="local-trip-planner-v1",
                mode="local",
                status="ok",
                latency_ms=int((time.monotonic() - started) * 1000),
                user_id=order.user_id,
                order_id=order.id,
                input_summary=f"订单 #{order.id} {facts.get('route')} {facts.get('date')}",
                output_summary=plan.get("summary", ""),
                checks_passed=True,
                detail={"fallback_reason": "云端模型未配置，使用本地规划"},
            )

        payload = {
            "order_id": order.id,
            "order_target": order.target,
            "generated_at_local": self._now_fn().strftime("%Y-%m-%d %H:%M"),
            "plan": plan,
            "facts": {
                "route": facts.get("route"),
                "date": facts.get("date"),
                "back_date": facts.get("back_date"),
                "flight_no": facts.get("flight_no"),
                "depart_time": facts.get("depart_time"),
                "weather": facts.get("weather"),
                "weather_back": facts.get("weather_back"),
                "live_intel": facts.get("live_intel"),
                "distance_km": round(facts["distance_km"]) if facts.get("distance_km") else None,
                "map_note": facts.get("map_note"),
                "price": facts.get("price"),
                "notes": notes,
                "image_facts": image_facts,
            },
            "image_used": image_used,
            "image_note": image_note,
            "fallback_reason": fallback_reason,
            "disclaimer": DISCLAIMER,
        }
        with self._session_factory.begin() as session:
            row = TripPlan(
                order_id=order.id,
                user_id=order.user_id,
                source=plan.get("source") or source,
                payload=payload,
            )
            session.add(row)
            session.flush()
            plan_id = row.id
        payload["id"] = plan_id
        return payload

    def latest_plan(self, order_id: int) -> dict | None:
        with self._session_factory() as session:
            row = session.scalars(
                select(TripPlan)
                .where(TripPlan.order_id == order_id)
                .order_by(TripPlan.id.desc())
                .limit(1)
            ).first()
            if row is None:
                return None
            payload = dict(row.payload or {})
            payload["id"] = row.id
            payload["created_at_local"] = utc_to_local(row.created_at).strftime("%m-%d %H:%M")
            return payload


__all__ = ["TripPlanningService", "TripPlanningError", "DISCLAIMER"]
