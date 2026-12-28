"""搭子出行 AI 协调员：在多人共享委托中解释冲突、给出折中建议与每位成员的影响说明。

可信约束：
- 只读共享委托事实（成员偏好、最严格共识、决策卡投票），不写库、不自动改单；
- 云端 LLM 叙述必须基于事实 JSON 且数字全部来自事实，否则回退本地协调模板；
- 用户开启「仅本地 AI」/未配置模型/云端失败时优雅降级；
- 改单仍由发起人确认后调用既有共识应用接口；写入 AI 审计（purpose='share_mediate'）。
"""

from __future__ import annotations

import json
import logging
import re
import time

from app.config import Settings
from app.services.ai_audit import AIAuditService
from app.services.ai_policy import cloud_allowed_for
from app.services.clock import shanghai_now
from app.services.llm_client import DeepSeekClient, LLMError, chat_json_with_usage

logger = logging.getLogger(__name__)

DISCLAIMER = "AI 协调建议仅作参考，不会自动改单、自动确认决策卡或代付；是否应用共识由发起人本人确认"

_STANCE_LABELS = {
    "coordination_needed": "存在偏好冲突，需要协调",
    "consensus_ready": "已形成共识，可确认应用",
    "aligned": "当前条件与成员共识一致",
}

_TIME_LABELS = {"早": "早班", "午": "午间", "晚": "晚班", "红眼": "凌晨/红眼"}
_CABIN_LABELS = {"economy": "经济舱", "business": "商务舱", "first": "头等舱"}


class ShareMediatorError(ValueError):
    """共享委托当前无法生成协调建议。"""


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", str(text or "")))


def _strip_generic(text: str) -> str:
    cleaned = re.sub(r"\d{1,2}:\d{2}", " ", str(text or ""))
    cleaned = re.sub(
        r"\d+(?:\.\d+)?\s*(?:小时|分钟|天|ml|mL|ML|Wh|wh|cm|kg|公里|km)", " ", cleaned
    )
    return cleaned


def _grounded(output, allowed_text: str) -> bool:
    allowed = _numbers(allowed_text)
    output_text = _strip_generic(json.dumps(output, ensure_ascii=False))
    return _numbers(output_text).issubset(allowed)


class ShareMediatorService:
    def __init__(
        self,
        settings: Settings,
        *,
        shared_delegation,
        forecast=None,
        llm: DeepSeekClient | None = None,
        audit: AIAuditService | None = None,
        ai_policy=None,
        now_fn=None,
    ) -> None:
        self._settings = settings
        self._shared = shared_delegation
        self._forecast = forecast
        self._llm = llm
        self._audit = audit
        self._ai_policy = ai_policy
        self._now_fn = now_fn or shanghai_now

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._settings, "ai_share_mediator_enabled", True))

    def _record(self, **kwargs) -> int | None:
        if self._audit is None:
            return None
        return self._audit.record(**kwargs)

    def _cloud_quota_left(self, user_id: str | None) -> bool:
        if not user_id or self._audit is None:
            return True
        limit = int(getattr(self._settings, "ai_daily_cloud_call_limit", 0) or 0)
        token_limit = int(getattr(self._settings, "ai_daily_cloud_token_limit", 0) or 0)
        if limit <= 0 and token_limit <= 0:
            return True
        try:
            if limit > 0 and self._audit.count_cloud_today(user_id) >= limit:
                return False
            if token_limit > 0 and self._audit.count_cloud_tokens_today(user_id) >= token_limit:
                return False
            return True
        except Exception:  # noqa: BLE001
            return True

    def _share_facts(self, share: dict, order_id: int) -> dict:
        members = list(share.get("members") or [])
        consensus = dict(share.get("consensus") or {})
        forecast_summary = None
        if self._forecast is not None and share.get("order_status") in (
            "watching",
            "triggered",
            "awaiting_payment",
        ):
            try:
                report = self._forecast.build_forecast(order_id)
                forecast_summary = {
                    "sufficient_data": bool(report.get("sufficient_data")),
                    "current_price": report.get("current_price"),
                    "history_low": report.get("history_low"),
                    "history_high": report.get("history_high"),
                    "buy_score": report.get("buy_score"),
                    "recommendation": report.get("recommendation"),
                    "recommendation_label": report.get("recommendation_label"),
                    "probability_percent": report.get("probability_percent"),
                    "confidence": report.get("confidence"),
                }
            except Exception:  # noqa: BLE001  # 预测失败不影响协调
                logger.exception("AI 搭子协调读取预测失败（忽略）: order=%s", order_id)
        cards = []
        for card in (share.get("cards") or []):
            votes = card.get("votes") or {}
            cards.append(
                {
                    "id": card.get("id"),
                    "title": card.get("title"),
                    "price": card.get("price"),
                    "quantity": card.get("quantity"),
                    "status": card.get("status"),
                    "agree": votes.get("agree"),
                    "wait": votes.get("wait"),
                    "voted_count": len(votes.get("votes") or []),
                }
            )
        return {
            "order_id": share.get("order_id"),
            "order_target": share.get("order_target"),
            "order_status": share.get("order_status"),
            "member_count": len(members),
            "conflict_count": len(consensus.get("conflicts") or []),
            "conditions": {
                key: value
                for key, value in (share.get("order_conditions") or {}).items()
                if key
                in (
                    "route",
                    "date",
                    "date_start",
                    "date_end",
                    "time_pref",
                    "direct_only",
                    "cabin",
                    "airline",
                )
            },
            "order_budget_max": share.get("order_budget_max"),
            "order_quantity": share.get("order_quantity"),
            "members": [
                {
                    "display_name": member.get("display_name"),
                    "role": member.get("role"),
                    "budget_max": member.get("budget_max"),
                    "time_pref": member.get("time_pref"),
                    "direct_only": member.get("direct_only"),
                    "cabin": member.get("cabin"),
                    "airline": member.get("airline"),
                }
                for member in members
            ],
            "consensus": {
                "budget_max": consensus.get("budget_max"),
                "time_pref": consensus.get("time_pref"),
                "direct_only": consensus.get("direct_only"),
                "cabin": consensus.get("cabin"),
                "airline": consensus.get("airline"),
                "conflicts": consensus.get("conflicts") or [],
                "patch": consensus.get("patch") or {},
                "needs_update": consensus.get("needs_update"),
            },
            "forecast": forecast_summary,
            "cards": cards,
        }

    @staticmethod
    def _local_mediate(share: dict, facts: dict) -> dict:
        members = facts["members"]
        consensus = facts["consensus"]
        conflicts = consensus["conflicts"]
        impacts: list[dict] = []
        for member in members:
            name = member.get("display_name") or "成员"
            notes: list[str] = []
            concede = False
            budget = member.get("budget_max")
            cons_budget = consensus.get("budget_max")
            if budget is not None and cons_budget is not None:
                if int(budget) > int(cons_budget):
                    notes.append(f"预算 ¥{budget} 高于最严格共识 ¥{cons_budget}，需要让步到 ¥{cons_budget} 或协商放宽")
                    concede = True
                else:
                    notes.append(f"预算 ¥{budget} 与最严格共识一致")
            elif budget is None:
                notes.append("未填写预算，按其他成员的最严格约束执行")
            time_pref = member.get("time_pref")
            cons_time = consensus.get("time_pref")
            if time_pref:
                label = _TIME_LABELS.get(time_pref, time_pref)
                if cons_time == time_pref:
                    notes.append(f"时段偏好（{label}）与共识一致")
                elif cons_time is None:
                    notes.append(f"时段偏好（{label}）与其他成员不一致，需要投票或改为不限时段")
                    concede = True
            if member.get("direct_only") and not consensus.get("direct_only"):
                notes.append("要求直飞与其他成员不一致，需要协商")
                concede = True
            if member.get("airline") and consensus.get("airline") is None:
                notes.append(f"指定航司 {member.get('airline')} 与其他成员不一致")
                concede = True
            if member.get("role") == "owner":
                notes.append("发起人：只有你确认后才会应用改单")
            impacts.append(
                {
                    "display_name": name,
                    "role": member.get("role"),
                    "impact": "；".join(notes) or "偏好未填写具体限制",
                    "asked_to_concede": concede,
                }
            )
        suggestions: list[str] = []
        if len(members) <= 1:
            suggestions.append("还没有搭子加入：把邀请码发给同伴，大家各自填写预算与偏好后我再帮你协调")
        for conflict in conflicts:
            if "预算" in conflict and consensus.get("budget_max") is not None:
                suggestions.append(
                    f"预算冲突：建议按最严格成员预算 ¥{consensus['budget_max']} 执行；"
                    "预算较高的成员可让步，或接受日期/时段更灵活来换取可接受价格"
                )
            elif "时段" in conflict:
                times = sorted({m.get("time_pref") for m in members if m.get("time_pref")})
                options = " / ".join(_TIME_LABELS.get(t, str(t)) for t in times)
                suggestions.append(f"时段冲突（{options}）：发起投票选定一个时段，或改为「不限时段」提高命中率")
            elif "舱等" in conflict:
                cabins = sorted({m.get("cabin") for m in members if m.get("cabin")})
                options = " / ".join(_CABIN_LABELS.get(c, str(c)) for c in cabins)
                suggestions.append(f"舱等冲突（{options}）：建议取消舱等硬约束或发起投票决定")
            elif "航司" in conflict:
                airlines = sorted({m.get("airline") for m in members if m.get("airline")})
                suggestions.append(f"航司冲突（{' / '.join(airlines)}）：建议取消指定航司，或投票选定一个航司")
        if not conflicts:
            if consensus.get("needs_update"):
                budget_text = (
                    f"预算 ¥{consensus['budget_max']}" if consensus.get("budget_max") is not None else "当前条件"
                )
                suggestions.append(f"成员偏好一致：建议发起人确认按共识（{budget_text}）更新委托条件")
            else:
                suggestions.append("当前委托条件已符合成员共识，无需改单，继续蹲守即可")
        pending_cards = [c for c in facts.get("cards") or [] if c.get("status") == "pending"]
        for card in pending_cards:
            missing = max(0, len(members) - int(card.get("voted_count") or 0))
            if missing:
                suggestions.append(
                    f"待确认决策卡 #{card.get('id')}（¥{card.get('price')}）还有 {missing} 位成员未投票，"
                    "可提醒搭子投票；最终仍需本人确认购买"
                )
            else:
                suggestions.append(
                    f"待确认决策卡 #{card.get('id')} 成员均已投票（同意 {card.get('agree')} / 再等等 {card.get('wait')}），"
                    "请发起人参考投票并由本人决定是否确认"
                )
        suggestions = list(dict.fromkeys(suggestions))[:6]
        if conflicts:
            stance = "coordination_needed"
            headline = f"{len(members)} 人里有 {len(conflicts)} 项偏好冲突，建议这样协调"
        elif consensus.get("needs_update"):
            stance = "consensus_ready"
            headline = "成员偏好已形成一致共识，可由发起人确认应用"
        else:
            stance = "aligned"
            headline = "当前委托条件与成员共识一致，继续保持即可"
        summary = (
            f"「{facts.get('order_target')}」现有 {len(members)} 位成员、"
            f"{len(conflicts)} 项冲突。{suggestions[0] if suggestions else '继续蹲守即可'}。"
        )
        talking_points: list[str] = []
        if conflicts:
            talking_points.append("先确认大家最在意的是预算还是时段/直飞，再决定谁让步")
        if consensus.get("budget_max") is not None:
            talking_points.append(f"统一口径：预算按最严格成员的 ¥{consensus['budget_max']} 比较")
        talking_points.append("所有改单都会由发起人在望航确认后才生效，不会自动修改")
        return {
            "stance": stance,
            "stance_label": _STANCE_LABELS.get(stance, stance),
            "headline": headline,
            "summary": summary,
            "member_impacts": impacts,
            "suggestions": suggestions,
            "talking_points": talking_points[:4],
            "consensus": consensus,
            "suggested_patch": consensus.get("patch") or {},
            "forecast": facts.get("forecast"),
            "vote_status": [
                {
                    "card_id": card.get("id"),
                    "agree": card.get("agree"),
                    "wait": card.get("wait"),
                    "voted_count": card.get("voted_count"),
                    "member_count": len(members),
                }
                for card in pending_cards
            ],
        }

    def _enhance_cloud(self, viewer_user_id: str | None, order_id: int, facts: dict,
                       local: dict) -> dict:
        started = time.monotonic()
        facts_text = json.dumps(facts, ensure_ascii=False)
        system_prompt = (
            "你是「望航 WingWatch」的搭子出行协调员。只能使用给定事实 JSON 中的成员偏好、共识与决策卡信息，"
            "不得编造价格、日期、航班号，不得声称已改单/已下单/已付款。\n"
            "只输出 JSON 对象：{\"headline\": \"一句话结论\", \"summary\": \"2-3 句协调摘要\", "
            "\"member_impacts\": [{\"display_name\": \"成员名\", \"impact\": \"对其的影响/让步建议\"}], "
            "\"suggestions\": [\"可执行协调建议，最多4条\"], \"talking_points\": [\"沟通要点，最多3条\"]}。\n"
            "注意：输出中出现的数字（金额/人数/日期/评分）必须原样来自事实 JSON，否则不要写；"
            "语气中立，不偏袒任何成员；提醒最终由发起人确认后才会改单，AI 不代付、不自动下单。"
        )
        data, usage = chat_json_with_usage(self._llm, system_prompt, facts_text)
        if not isinstance(data, dict) or not _grounded(data, facts_text):
            error = LLMError("LLM 输出包含事实之外的数字，已拒绝（防幻觉）")
            error.usage = usage  # type: ignore[attr-defined]
            raise error
        merged = {
            **local,
            "headline": str(data.get("headline") or "").strip()[:160] or local["headline"],
            "summary": str(data.get("summary") or "").strip()[:600] or local["summary"],
            "suggestions": [
                str(s).strip()[:200] for s in (data.get("suggestions") or []) if str(s).strip()
            ][:4]
            or local["suggestions"],
            "talking_points": [
                str(s).strip()[:200] for s in (data.get("talking_points") or []) if str(s).strip()
            ][:4]
            or local["talking_points"],
        }
        cloud_impacts = data.get("member_impacts")
        if isinstance(cloud_impacts, list) and cloud_impacts:
            by_name = {}
            for entry in cloud_impacts:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("display_name") or "").strip()
                text = str(entry.get("impact") or "").strip()[:260]
                if name and text:
                    by_name[name] = text
            if by_name:
                merged["member_impacts"] = [
                    {**item, "impact": by_name.get(item["display_name"], item["impact"])}
                    for item in local["member_impacts"]
                ]
        merged.update(
            {
                "source": "cloud_llm",
                "provider": "deepseek",
                "model": getattr(self._llm, "model", self._settings.deepseek_model),
                "mode": "cloud",
                "fallback_reason": None,
            }
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        invocation_id = self._record(
            purpose="share_mediate",
            provider="deepseek",
            model=merged["model"],
            mode="cloud",
            status="ok",
            latency_ms=latency_ms,
            user_id=viewer_user_id,
            order_id=order_id,
            input_summary=f"共享委托 #{order_id} 协调 · {len(facts.get('members') or [])} 人",
            output_summary=merged.get("headline", ""),
            checks_passed=True,
            detail={"stance": merged["stance"], "source": "cloud_llm"},
            usage=usage,
        )
        merged["invocation_id"] = invocation_id
        return merged

    def mediate(
        self,
        *,
        order_id: int | None = None,
        code: str | None = None,
        viewer_user_id: str | None = None,
        is_admin: bool = False,
    ) -> dict:
        if not self.enabled:
            raise ShareMediatorError("AI 搭子协调员已关闭")
        if not code and order_id is None:
            raise ShareMediatorError("需要提供共享码或委托 id")
        if code:
            share = self._shared.get_share_by_code(
                code, viewer_user_id or "", is_admin=is_admin
            )
        else:
            share = self._shared.get_share_for_order(
                int(order_id), viewer_user_id or "", is_admin=is_admin
            )
        resolved_order_id = int(share.get("order_id") or order_id)
        facts = self._share_facts(share, resolved_order_id)
        local = self._local_mediate(share, facts)
        owner_for_policy = viewer_user_id or None
        cloud_allowed = cloud_allowed_for(self._ai_policy, owner_for_policy)
        cloud_eligible = (
            self._llm is not None
            and cloud_allowed
            and self._cloud_quota_left(owner_for_policy)
        )
        started = time.monotonic()
        if cloud_eligible:
            try:
                payload = self._enhance_cloud(owner_for_policy, resolved_order_id, facts, local)
            except LLMError as exc:
                reason = str(exc)[:200]
                logger.warning("AI 搭子协调云端叙述失败，使用本地协调模板: %s", exc)
                payload = {
                    **local,
                    "source": "local_model",
                    "provider": "local",
                    "model": "local-share-mediator-v1",
                    "mode": "fallback",
                    "fallback_reason": reason,
                }
                invocation_id = self._record(
                    purpose="share_mediate",
                    provider="local",
                    model="local-share-mediator-v1",
                    mode="fallback",
                    status="fallback",
                    latency_ms=int((time.monotonic() - started) * 1000),
                    user_id=owner_for_policy,
                    order_id=resolved_order_id,
                    input_summary=f"共享委托 #{resolved_order_id} 协调 · {len(facts.get('members') or [])} 人",
                    output_summary=payload.get("headline", ""),
                    checks_passed="事实之外的数字" not in reason,
                    detail={"fallback_reason": reason},
                    usage=getattr(exc, "usage", None),
                )
                payload["invocation_id"] = invocation_id
        else:
            if self._llm is None:
                fallback_reason = "未配置云端模型，使用本地协调模板"
            elif not cloud_allowed:
                fallback_reason = "用户已开启仅本地 AI，跳过云端调用"
            else:
                fallback_reason = "今日云端 AI 调用已达上限，使用本地协调模板"
            payload = {
                **local,
                "source": "local_model",
                "provider": "local",
                "model": "local-share-mediator-v1",
                "mode": "local",
                "fallback_reason": fallback_reason,
            }
            invocation_id = self._record(
                purpose="share_mediate",
                provider="local",
                model="local-share-mediator-v1",
                mode="local",
                status="ok",
                latency_ms=int((time.monotonic() - started) * 1000),
                user_id=owner_for_policy,
                order_id=resolved_order_id,
                input_summary=f"共享委托 #{resolved_order_id} 协调 · {len(facts.get('members') or [])} 人",
                output_summary=payload.get("headline", ""),
                checks_passed=True,
                detail={"fallback_reason": fallback_reason},
            )
            payload["invocation_id"] = invocation_id
        payload.update(
            {
                "order_id": resolved_order_id,
                "code": share.get("code"),
                "generated_at_local": self._now_fn().strftime("%Y-%m-%d %H:%M"),
                "member_count": len(facts.get("members") or []),
                "conflicts": facts["consensus"].get("conflicts") or [],
                "disclaimer": DISCLAIMER,
            }
        )
        return payload

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "cloud_llm_available": self._llm is not None,
            "note": "读取搭子成员偏好/共识/投票事实，给出冲突解释、让步影响与可执行协调建议（需发起人确认后改单）",
        }


__all__ = ["ShareMediatorService", "ShareMediatorError", "DISCLAIMER"]
