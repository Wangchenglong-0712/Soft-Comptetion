"""AI 智能体回复护栏：防越权承诺（代付/自动下单）与防金额幻觉。"""

from __future__ import annotations

import json
import re

_FORBIDDEN_ACTION_RE = re.compile(
    r"(?:已|已经|已为你|已帮你|已替你|帮你|为你|替你)(?:成功)?"
    r"(?:下单|付款|支付|购买|抢到|锁定座位|锁座|占座|订好|出票|提交订单|提交了订单|点击确认)"
)
_FORBIDDEN_ACTION_PATTERNS = (
    # 「用你的账户下单/支付」类表述
    re.compile(r"用(?:你的|您的)(?:账户|账号|账户余额).{0,6}(?:下单|付款|支付|购买|扣款)"),
    # 「已自动帮你点击确认/提交了订单/锁定座位」
    re.compile(
        r"(?:已|已经|自动|已自动).{0,8}(?:点击确认|提交订单|提交了订单|锁定座位|锁座|占座|确认了订单)"
    ),
    # 「我替你锁座/我帮你下单」等
    re.compile(r"我(?:已|已经)?(?:替你|帮你|为你)(?:锁座|锁定座位|下单|付款|支付|提交订单)"),
)
_NEGATIONS = ("不", "没", "无法", "绝不", "不会", "不能", "未", "禁止", "切勿")
_MONEY_RES = (
    re.compile(r"[¥￥]\s*([0-9][0-9,]*(?:\.[0-9]+)?)"),
    re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*元"),
)
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _numbers_in(text: str) -> set[float]:
    values: set[float] = set()
    for token in _NUMBER_RE.findall(str(text or "")):
        try:
            values.add(round(float(token), 4))
        except ValueError:
            continue
    return values


def _has_affirmative_action_claim(text: str) -> bool:
    for match in _FORBIDDEN_ACTION_RE.finditer(text):
        prefix = text[max(0, match.start() - 6) : match.start()]
        if any(word in prefix for word in _NEGATIONS):
            continue
        # 「帮你下单」前若紧跟「不/不能/不会」等否定视为安全提示
        return True
    for pattern in _FORBIDDEN_ACTION_PATTERNS:
        for match in pattern.finditer(text):
            prefix = text[max(0, match.start() - 6) : match.start()]
            if any(word in prefix for word in _NEGATIONS):
                continue
            # 「不会用你的账户下单」等否定表达
            span = match.group(0)
            if any(word in span[:4] for word in _NEGATIONS):
                continue
            return True
    return False


def _safe_digest(proposals: list[dict], steps: list[dict]) -> str:
    if proposals:
        summaries = [str(item.get("summary") or "").strip() for item in proposals if item.get("summary")]
        detail = "；".join(summaries[:4])
        return (
            f"我生成了待确认方案：{detail}。请核对后点击确认；"
            "修改类操作只有你确认后才会生效，我不会代付或自动下单。"
        )
    tool_summaries = [
        str(step.get("summary") or "").strip()
        for step in steps
        if step.get("type") == "tool" and step.get("status") == "ok" and step.get("summary")
    ]
    if tool_summaries:
        return "我查到的结果：" + "；".join(tool_summaries[:4]) + "。以上来自工具查询，供你参考。"
    return "我只能提供查询结果与待确认方案，不会代付或自动下单。请补充你的具体需求。"


def sanitize_agent_reply(
    reply: str,
    *,
    observations_text: str,
    user_text: str,
    proposals: list[dict] | None = None,
    steps: list[dict] | None = None,
) -> tuple[str, dict]:
    """检查回复并返回 (安全回复, 护栏审计信息)。

    - 若出现「已帮你下单/付款」等越权承诺 → 替换为基于工具结果的确定性摘要；
    - 若出现工具结果与用户输入中不存在的金额 → 替换为确定性摘要（防金额幻觉）。
    """
    text = (str(reply or "")).strip()[:4000]
    proposals = proposals or []
    steps = steps or []
    triggered: list[str] = []
    if not text:
        triggered.append("empty_reply")
    else:
        if _has_affirmative_action_claim(text):
            triggered.append("auto_action_claim")
        allowed = _numbers_in(observations_text) | _numbers_in(user_text)
        # 方案预览里的金额同样来自工具结果
        if proposals:
            allowed |= _numbers_in(json.dumps(proposals, ensure_ascii=False, default=str))
        claimed: set[float] = set()
        for pattern in _MONEY_RES:
            for token in pattern.findall(text):
                try:
                    claimed.add(round(float(token.replace(",", "")), 4))
                except ValueError:
                    continue
        if claimed - allowed:
            triggered.append("ungrounded_amount")

    guardrails = {
        "passed": not triggered,
        "triggered": triggered,
        "checks": ["no_auto_action_claim", "amounts_grounded"],
    }
    if triggered:
        return _safe_digest(proposals, steps), guardrails
    return text, guardrails


__all__ = ["sanitize_agent_reply"]
