"""AI 提案反馈回流：把真实用户确认/拒绝/失败记录脱敏为评测候选与可重放用例。

安全边界：
- 不导出 user_id/session_id/proposal_id/run_id 或任何密钥；仅保留稳定引用哈希；
- 文本脱敏：邮箱、手机号、身份证、长订单号、用户标识；
- 仅把「用户确认的建单提案（create_order）」自动转成可重放 agent 评测用例；
  拒绝/失败/其他动作只进入人工复核队列（review_queue），不把拒绝误当错误真值。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models import AgentRun, AgentSession
from app.services.clock import utc_to_local

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_LONG_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])\d{8,32}(?![A-Za-z0-9])")
_USER_ID_RE = re.compile(r"\bu_[a-z0-9]{4,}\b")

_SAFE_CONDITION_KEYS = (
    "route",
    "direct_only",
    "time_pref",
    "cabin",
    "date",
    "round_trip",
    "live_only",
)


def mask_sensitive_text(text: str) -> str:
    """脱敏用户输入：邮箱/手机号/身份证/长数字单号/用户标识。"""
    cleaned = str(text or "").strip()
    cleaned = _EMAIL_RE.sub("[邮箱]", cleaned)
    cleaned = _PHONE_RE.sub("[手机号]", cleaned)
    cleaned = _ID_CARD_RE.sub("[证件号]", cleaned)
    cleaned = _LONG_NUMBER_RE.sub("[单号]", cleaned)
    cleaned = _USER_ID_RE.sub("[用户]", cleaned)
    return cleaned[:500]


def _ref(*parts: str) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return "fb_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]


def _safe_conditions(proposal: dict, recorded_conditions: dict | None = None) -> dict:
    if isinstance(recorded_conditions, dict) and recorded_conditions:
        conditions = recorded_conditions
    else:
        payload = proposal.get("payload") if isinstance(proposal.get("payload"), dict) else {}
        spec = payload.get("spec") if isinstance(payload.get("spec"), dict) else {}
        conditions = spec.get("conditions") if isinstance(spec.get("conditions"), dict) else {}
    safe: dict = {}
    for key in _SAFE_CONDITION_KEYS:
        value = conditions.get(key)
        if value not in (None, ""):
            safe[key] = mask_sensitive_text(str(value))
    return safe


def collect_ai_feedback(
    session_factory: sessionmaker, *, limit: int = 200
) -> dict:
    """聚合真实提案确认/拒绝/失败结果，返回脱敏报告与可重放用例。"""
    cap = max(1, min(int(limit or 200), 2000))
    with session_factory() as session:
        sessions = list(session.scalars(select(AgentSession)).all())
        runs = list(
            session.scalars(select(AgentRun).order_by(AgentRun.id.desc()).limit(cap * 5)).all()
        )
    run_proposal: dict[str, tuple[AgentRun, dict]] = {}
    for run in runs:
        for proposal in run.proposals if isinstance(run.proposals, list) else []:
            if isinstance(proposal, dict) and proposal.get("proposal_id"):
                run_proposal.setdefault(str(proposal["proposal_id"]), (run, proposal))

    confirmed = rejected = failed = 0
    by_action: dict[str, dict[str, int]] = {}
    agent_cases: list[dict] = []
    review_queue: list[dict] = []
    seen_inputs: set[tuple[str, str]] = set()

    for sess in sessions:
        ctx = sess.context if isinstance(sess.context, dict) else {}
        for action_record in ctx.get("recent_actions") or []:
            if not isinstance(action_record, dict):
                continue
            status = str(action_record.get("status") or "")
            if status not in ("confirmed", "rejected", "failed"):
                continue
            if status == "confirmed":
                confirmed += 1
            elif status == "rejected":
                rejected += 1
            else:
                failed += 1
            matched = run_proposal.get(str(action_record.get("proposal_id") or ""))
            run = matched[0] if matched else None
            proposal = matched[1] if matched else {}
            action = str(
                action_record.get("action") or proposal.get("action") or "unknown"
            )
            bucket = by_action.setdefault(action, {"confirmed": 0, "rejected": 0, "failed": 0})
            bucket[status] += 1
            input_text = mask_sensitive_text(
                run.input_text if run is not None else action_record.get("summary")
            )
            summary = mask_sensitive_text(
                str(action_record.get("summary") or proposal.get("summary") or "")
            )
            ref = _ref(sess.session_id, str(action_record.get("proposal_id") or ""))
            item = {
                "ref": ref,
                "action": action,
                "status": status,
                "input_text": input_text,
                "summary": summary,
                "workflow": run.workflow if run is not None else sess.workflow,
                "decided_at_local": _local_time(action_record.get("at")),
            }
            if status == "confirmed" and action == "create_order" and input_text:
                key = (input_text, action)
                if key in seen_inputs:
                    continue
                seen_inputs.add(key)
                conditions = _safe_conditions(proposal, action_record.get("conditions"))
                expect: dict = {"status": "proposed", "proposal_action": action}
                if conditions:
                    expect["proposal_conditions"] = conditions
                agent_cases.append(
                    {
                        "name": f"feedback-{ref}",
                        "text": input_text,
                        "expect": expect,
                        "source": "user_confirmed_feedback",
                        "ref": ref,
                    }
                )
            else:
                review_queue.append(item)

    decided = confirmed + rejected + failed
    report = {
        "version": "ww-ai-feedback-v1",
        "generated_at": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        + "Z",
        "masking": {
            "user_ids_removed": True,
            "emails_masked": True,
            "phones_masked": True,
            "id_cards_masked": True,
            "long_order_numbers_masked": True,
        },
        "summary": {
            "confirmed": confirmed,
            "rejected": rejected,
            "failed": failed,
            "decided_total": decided,
            "confirmation_rate": round(confirmed / decided, 4) if decided else 0.0,
            "by_action": by_action,
            "replayable_cases": len(agent_cases),
            "review_queue_items": len(review_queue),
        },
        "agent_cases": agent_cases,
        "review_queue": review_queue[:cap],
    }
    return report


def _local_time(raw) -> str | None:
    if not raw:
        return None
    if isinstance(raw, datetime):
        return utc_to_local(raw).strftime("%Y-%m-%d %H:%M")
    text = str(raw)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return utc_to_local(parsed).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return text[:32]


def write_feedback_outputs(
    report: dict,
    *,
    output_path: Path | None = None,
    eval_output_path: Path | None = None,
) -> dict:
    """写出反馈报告与可直接重放的 agent 评测集（均脱敏，无用户标识）。"""
    written: dict = {}
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        written["report"] = str(output_path)
    if eval_output_path is not None:
        eval_output_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": "ww-ai-eval-feedback-v1",
            "description": "来自真实用户确认提案的脱敏反馈回流用例（脚本导出，勿手改）",
            "agent": report.get("agent_cases") or [],
        }
        eval_output_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        written["eval"] = str(eval_output_path)
    return written


__all__ = [
    "collect_ai_feedback",
    "mask_sensitive_text",
    "write_feedback_outputs",
]
