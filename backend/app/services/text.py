"""文本归一与匹配：监视引擎目标匹配、一人一单约束共用同一套语义。

关键约定：归一化移除所有非字母数字字符（含空格、·、-、_ 等），
保证"海底捞·软件园店"与"海底捞软件园店"视为同一目标。
"""

from __future__ import annotations

import re

_STRIP = re.compile(r"[\W_]+")


def normalize(text: str | None) -> str:
    """移除全部非字母数字字符并小写（中文属于 \\w，保留）。"""
    return _STRIP.sub("", text or "").casefold()


def normalized_match(a: str | None, b: str | None) -> bool:
    """双向包含匹配（含相等）。空目标一律不匹配，防止空串误命中。"""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return False
    return na in nb or nb in na
