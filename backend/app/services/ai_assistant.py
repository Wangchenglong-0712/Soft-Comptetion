"""AI 副驾：一句话/截图 → 结构化委托草稿（只回填预览，不直接提交/下单）。

降级链（保证无网络/无 Key 也能演示）：
1. 可选多模态模型（OpenAI 兼容视觉接口）识别图片中的航班/行程信息；
2. DeepSeek 云端大模型解析自然语言为结构化委托单；
3. 云端不可用/失败 → 本地端侧小模型（意图分类 + 槽位抽取）；
4. 仍不可用 → 规则解析兜底。
偏好记忆只在字段缺失时作为默认建议回填，全部显式标注来源，最终由用户确认。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

from app.config import Settings
from app.engines.order_parser import ParsedOrderSpec
from app.services.ai_audit import AIAuditService
from app.services.ai_policy import cloud_allowed_for
from app.services.clock import shanghai_now, weekday_char
from app.services.llm_client import (
    DeepSeekClient,
    LLMError,
    VisionClient,
    empty_usage,
    extract_json_with_usage,
    merge_usage,
)
from app.services.local_ai import LocalAIEngine
from app.services.preference_memory import PreferenceMemoryService

logger = logging.getLogger(__name__)


def _vision_prompt(today) -> str:
    return f"""你是「望航」的多模态行程信息抽取器。请识别图片（航班列表/聊天记录/行程单/机票截图）中与出行有关的信息。
今天是 {today.isoformat()}（Asia/Shanghai，星期{weekday_char(today)}）。
只输出 JSON 对象：
- recognized_text: 图片中与航班/出行相关的关键文字（简洁）
- route: 出发地-目的地（中文城市名，如 "福州-成都"；没有填 null）
- date: 出发日期 YYYY-MM-DD（没有填 null）
- flight_no: 航班号（没有填 null）
- time_pref: "早"|"午"|"晚"|"红眼"|null
- notes: 其他值得注意的信息（如酒店、同行人、时间）
规则：只提取图片明确出现的信息，绝不编造；未标年份的月日按今天之后的最近未来日期补全年份
（例如今天是 2026-12-21 时，2月14日 → 2027-02-14）；无法确定日期填 null。"""


def _draft_summary(spec: dict) -> str:
    cond = spec.get("conditions") or {}
    parts = [str(spec.get("target") or "未识别目标")]
    if cond.get("date"):
        parts.append(str(cond["date"]))
    elif cond.get("date_start") and cond.get("date_end"):
        parts.append(f"{cond['date_start']}~{cond['date_end']}")
    if spec.get("budget_max") is not None:
        parts.append(f"预算 ¥{spec['budget_max']}")
    if spec.get("quantity") is not None:
        parts.append(f"{spec['quantity']} 张")
    return " · ".join(parts)


class AIAssistantService:
    def __init__(
        self,
        settings: Settings,
        *,
        parser=None,
        llm: DeepSeekClient | None = None,
        vision: VisionClient | None = None,
        local_engine: LocalAIEngine | None = None,
        preferences: PreferenceMemoryService | None = None,
        audit: AIAuditService | None = None,
        ai_policy=None,
        now_fn=None,
    ) -> None:
        self._settings = settings
        self._parser = parser
        self._llm = llm
        self._vision = vision
        self._local = local_engine or LocalAIEngine(enabled=settings.local_ai_enabled)
        self._preferences = preferences
        self._audit = audit
        self._ai_policy = ai_policy
        self._now_fn = now_fn or shanghai_now

    def _cloud_allowed(self, user_id: str | None) -> bool:
        return cloud_allowed_for(self._ai_policy, user_id)

    def _record(self, **kwargs) -> int | None:
        if self._audit is None:
            return None
        return self._audit.record(**kwargs)

    def _parse_cloud(self, text: str) -> ParsedOrderSpec:
        if self._parser is None:
            raise LLMError("解析器未装配")
        return self._parser._parse_via_llm(text)  # noqa: SLF001

    def _parse_cloud_with_usage(self, text: str) -> tuple[ParsedOrderSpec, dict]:
        if self._parser is None:
            raise LLMError("解析器未装配")
        fn = getattr(self._parser, "_parse_via_llm_with_usage", None)
        if callable(fn):
            spec, usage = fn(text)
            return spec, usage
        return self._parse_cloud(text), empty_usage()

    def _parse_local(self, text: str) -> dict:
        local = self._local.draft_flight_spec(text)
        spec = ParsedOrderSpec.model_validate(
            {**local["spec"], "parse_mode": "rules"}
        )
        return {
            "spec": spec,
            "model": local.get("model") or "local",
            "confidence": local.get("confidence", 0.0),
            "follow_up": local.get("follow_up_questions") or [],
            "missing": local.get("missing_fields") or [],
        }

    def draft(
        self,
        *,
        text: str = "",
        image_b64: str | None = None,
        image_media_type: str = "image/png",
        user_id: str | None = None,
        use_preferences: bool = True,
        allow_cloud: bool = True,
    ) -> dict:
        started = time.monotonic()
        raw_text = (text or "").strip()
        image_used = False
        image_note: str | None = None
        vision_facts: dict = {}
        vision_meta: dict = {}
        usage_total = empty_usage()
        today = self._now_fn().date()
        cloud_allowed = bool(allow_cloud) and self._cloud_allowed(user_id)

        # 1) 可选多模态识别（配置了视觉模型且用户未关闭云端 AI 才调用；失败优雅降级）
        if image_b64:
            if not cloud_allowed:
                image_note = "已开启仅本地 AI：图片不上传云端，本次仅使用文字与本地解析"
            elif self._vision is not None and getattr(self._vision, "configured", True):
                v_started = time.monotonic()
                try:
                    data, vision_usage = extract_json_with_usage(
                        self._vision,
                        _vision_prompt(today),
                        "请识别这张图片中的出行信息并输出 JSON。",
                        image_b64,
                        image_media_type,
                    )
                    usage_total = merge_usage(usage_total, vision_usage)
                    vision_facts = data if isinstance(data, dict) else {}
                    image_used = True
                    vision_meta = {
                        "provider": "vision",
                        "model": self._vision.model,
                        "mode": "cloud",
                        "status": "ok",
                        "latency_ms": int((time.monotonic() - v_started) * 1000),
                    }
                    self._record(
                        purpose="multimodal_intake",
                        provider="vision",
                        model=self._vision.model,
                        mode="cloud",
                        status="ok",
                        latency_ms=vision_meta["latency_ms"],
                        user_id=user_id,
                        input_summary=f"图片 {image_media_type} + 文本：{raw_text}",
                        output_summary=str(vision_facts.get("recognized_text") or ""),
                        checks_passed=True,
                        detail={"route": vision_facts.get("route"), "date": vision_facts.get("date")},
                        usage=vision_usage,
                    )
                    recognized = str(vision_facts.get("recognized_text") or "").strip()
                    if recognized:
                        raw_text = f"{raw_text} {recognized}".strip()
                except LLMError as exc:
                    image_note = f"图片识别失败，已降级为文本/本地解析：{exc}"
                    self._record(
                        purpose="multimodal_intake",
                        provider="vision",
                        model=self._vision.model,
                        mode="fallback",
                        status="fallback",
                        latency_ms=int((time.monotonic() - v_started) * 1000),
                        user_id=user_id,
                        input_summary=f"图片 {image_media_type}",
                        output_summary="多模态识别失败，降级",
                        checks_passed=False,
                        detail={"error": str(exc)[:200]},
                    )
            else:
                image_note = (
                    "未配置多模态模型（AI_VISION_API_KEY 或 DEEPSEEK_API_KEY + deepseek-flash），"
                    "本次仅使用文字与订单信息"
                )

        if not raw_text and not image_used:
            return {
                "draft": {
                    "spec": None,
                    "reply": "请先输入一句话或上传截图，例如：明天福州飞成都，预算 800 两张，晚班直飞",
                    "source": "none",
                    "provider": "rules",
                    "model": "",
                    "confidence": 0.0,
                    "missing_fields": ["text"],
                    "follow_up_questions": ["想蹲哪条航线、哪天出发、预算多少？"],
                    "preference_applied": [],
                    "image_used": False,
                    "image_note": image_note,
                    "disclaimer": "AI 只生成草稿，不直接下单；请核对后提交",
                },
                "invocation_id": None,
            }

        source = "rules"
        provider = "rules"
        model = "rules-parser"
        mode = "rules"
        confidence = 0.4
        fallback_reason: str | None = None
        follow_up: list[str] = []

        # 2) 云端 LLM 优先（用户开启仅本地 AI 时跳过）
        if raw_text and self._llm is not None and self._settings.ai_assistant_enabled and cloud_allowed:
            try:
                spec, parse_usage = self._parse_cloud_with_usage(raw_text)
                usage_total = merge_usage(usage_total, parse_usage)
                source, provider, model, mode, confidence = (
                    "cloud_llm", "deepseek", getattr(self._llm, "model", self._settings.deepseek_model), "cloud", 0.92,
                )
            except LLMError as exc:
                fallback_reason = str(exc)[:160]
                logger.warning("AI 草稿云端解析失败，降级本地模型: %s", exc)
                spec = None
        else:
            spec = None
            if not cloud_allowed:
                fallback_reason = "用户已开启仅本地 AI，跳过云端调用"
            elif self._settings.ai_assistant_enabled and self._llm is None:
                fallback_reason = "未配置云端模型密钥"

        # 3) 本地端侧模型
        if spec is None and raw_text and self._local.available:
            try:
                local = self._parse_local(raw_text)
                spec = local["spec"]
                source, provider, model, mode = (
                    "local_model", "local", str(local["model"]), "local",
                )
                confidence = max(0.5, min(0.9, float(local.get("confidence") or 0.5)))
                follow_up = list(local.get("follow_up") or [])
            except Exception as exc:  # noqa: BLE001
                logger.warning("本地模型草稿失败，继续规则兜底: %s", exc)
                spec = None

        # 4) 规则兜底
        if spec is None and raw_text:
            if self._parser is not None:
                spec = self._parser._parse_via_rules(raw_text)  # noqa: SLF001
            else:
                from app.engines.order_parser import OrderParser

                spec = OrderParser(None, now_fn=self._now_fn).parse(raw_text)
            source, provider, model, mode, confidence = (
                "rules", "rules", "rules-parser", "rules", 0.35,
            )

        if spec is None:
            spec = ParsedOrderSpec(target="", raw_text=raw_text)

        spec_dict = spec.model_dump(mode="json")
        spec_dict["raw_text"] = raw_text
        # 图片结构化事实补充（仅补空缺）
        if vision_facts:
            cond = dict(spec_dict.get("conditions") or {})
            if vision_facts.get("route") and not cond.get("route") and not cond.get("flight_no"):
                cond["route"] = str(vision_facts["route"])
                if not spec_dict.get("target") or spec_dict.get("target") == raw_text[:30]:
                    spec_dict["target"] = str(vision_facts["route"])
            if vision_facts.get("date") and not cond.get("date") and not cond.get("date_start"):
                cond["date"] = str(vision_facts["date"])
            if vision_facts.get("flight_no") and not cond.get("flight_no"):
                cond["flight_no"] = str(vision_facts["flight_no"]).upper()
            if vision_facts.get("time_pref") and not cond.get("time_pref"):
                cond["time_pref"] = str(vision_facts["time_pref"])
            spec_dict["conditions"] = cond
            if vision_facts.get("route") or vision_facts.get("date") or vision_facts.get("flight_no"):
                source = "cloud_vision" if image_used else source
                confidence = max(confidence, 0.85)

        # 5) 偏好记忆作为缺失字段默认值
        preference_applied: list[dict] = []
        if user_id and use_preferences and self._preferences is not None:
            try:
                spec_dict, preference_applied = self._preferences.apply_to_spec(user_id, spec_dict)
            except Exception:  # noqa: BLE001
                logger.exception("应用偏好记忆失败（忽略）")

        cond = spec_dict.get("conditions") or {}
        missing: list[str] = []
        if spec_dict.get("category") != "flight":
            missing.append("category")
        if not cond.get("route") and not cond.get("flight_no"):
            missing.append("route")
        if not cond.get("date") and not (cond.get("date_start") and cond.get("date_end")):
            missing.append("date")
        if spec_dict.get("quantity") is None:
            missing.append("quantity")
        questions = list(spec_dict.get("follow_up_questions") or follow_up)
        # 本地/规则已给出结构化 missing 时避免重复追问文案
        if not questions and missing:
            prompts = {
                "category": "目前只支持机票委托，请确认这是机票蹲守",
                "route": "出发地和目的地是哪两个城市？",
                "date": "打算哪天出发（或哪几天灵活）？",
                "quantity": "需要几张票？",
            }
            questions = [prompts[key] for key in missing if key in prompts]

        reply = "已生成结构化草稿，请核对后确认提交"
        if source == "cloud_vision":
            reply = "已结合图片与文字生成结构化草稿，请核对后确认提交"
        elif source == "local_model":
            reply = "云端不可用，已由本地端侧模型生成草稿，请核对后确认提交"
        elif source == "rules":
            reply = "已用规则兜底生成草稿，建议手动核对缺失项"
        if preference_applied:
            reply += f"（已按 AI 记忆补全 {len(preference_applied)} 项默认值）"
        if missing:
            reply += "；还有 " + str(len(missing)) + " 项需要补充"

        latency_ms = int((time.monotonic() - started) * 1000)
        invocation_id = self._record(
            purpose="ai_draft",
            provider=provider,
            model=model,
            mode=mode,
            status="ok" if source in ("cloud_llm", "cloud_vision", "local_model") else "fallback",
            latency_ms=latency_ms,
            user_id=user_id,
            input_summary=raw_text or ("[图片]" + (image_note or "")),
            output_summary=_draft_summary(spec_dict),
            checks_passed=len(missing) == 0,
            detail={
                "source": source,
                "missing_fields": missing,
                "preference_applied": [item["key"] for item in preference_applied],
                "image_used": image_used,
                "fallback_reason": fallback_reason,
                "vision": vision_meta,
            },
            usage=usage_total,
        )
        spec_dict["parse_mode"] = "llm" if source in ("cloud_llm", "cloud_vision") else "rules"
        return {
            "draft": {
                "spec": spec_dict,
                "reply": reply,
                "source": source,
                "provider": provider,
                "model": model,
                "confidence": round(float(confidence), 2),
                "missing_fields": missing,
                "follow_up_questions": questions,
                "preference_applied": preference_applied,
                "image_used": image_used,
                "image_note": image_note,
                "fallback_reason": fallback_reason,
                "disclaimer": "AI 只生成草稿并回填表单，不直接提交或下单；请核对后点击开始盯守",
            },
            "invocation_id": invocation_id,
        }

    def status(self) -> dict:
        return {
            "assistant_enabled": bool(self._settings.ai_assistant_enabled),
            "cloud_llm_available": self._llm is not None,
            "cloud_model": getattr(self._llm, "model", None) if self._llm else None,
            "vision_available": self._vision is not None,
            "vision_model": self._settings.ai_vision_model if self._vision is not None else None,
            "vision_provider": (
                "deepseek"
                if self._vision is not None and "deepseek" in self._settings.ai_vision_base_url.lower()
                else ("openai_compatible" if self._vision is not None else None)
            ),
            "local_model": self._local.info(),
            "audit_enabled": bool(self._audit and self._audit.enabled),
            "preference_memory_enabled": bool(
                self._preferences is not None and self._preferences._enabled  # noqa: SLF001
            ),
            "fallback_chain": ["cloud_llm", "cloud_vision", "local_model", "rules"],
        }


__all__ = ["AIAssistantService"]
