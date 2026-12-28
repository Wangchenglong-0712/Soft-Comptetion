"""数字事实护栏：校验 AI 叙述中出现的数字是否全部能追溯到事实载荷。

与 ``daily_brief`` 同口径：支持千分位/小数/全角数字归一，放行时刻与通用时长/容量
（如 09:00、提前 2 小时、100ml），但金额/张数/百分比/评分/天数等数字必须来自事实。
"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation

_NUMBER_RE = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_FULLWIDTH_TRANS = str.maketrans("０１２３４５６７８９，．", "0123456789,.")


def canonical_number(raw: str) -> str:
    cleaned = raw.replace(",", "")
    try:
        value = Decimal(cleaned).normalize()
    except InvalidOperation:
        return cleaned
    if value == value.to_integral_value():
        return str(int(value))
    return format(value, "f")


def numbers_in(text: str) -> set[str]:
    translated = str(text or "").translate(_FULLWIDTH_TRANS)
    return {canonical_number(match) for match in _NUMBER_RE.findall(translated)}


def strip_generic(text: str) -> str:
    cleaned = re.sub(r"\d{1,2}:\d{2}", " ", str(text or ""))
    cleaned = re.sub(
        r"\d+(?:,\d{3})*(?:\.\d+)?\s*(?:小时|分钟|天|ml|mL|ML|Wh|wh|cm|kg|公里|km)",
        " ",
        cleaned,
    )
    return cleaned


def unexpected_numbers(output: object, allowed_text: str) -> list[str]:
    allowed = numbers_in(allowed_text)
    output_text = strip_generic(json.dumps(output, ensure_ascii=False, default=str))
    extra = numbers_in(output_text) - allowed
    return sorted(extra, key=lambda item: Decimal(item))


def grounded(output: object, allowed_text: str) -> bool:
    return not unexpected_numbers(output, allowed_text)


__all__ = [
    "canonical_number",
    "numbers_in",
    "strip_generic",
    "unexpected_numbers",
    "grounded",
]
