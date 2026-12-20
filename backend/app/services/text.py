"""文本归一与匹配：监视引擎目标匹配、一人一单约束共用同一套语义。

性能：归一化是纯函数，加 LRU 缓存——同一订单目标/事件目标在大量事件匹配中
只计算一次（事件量增大时避免重复正则替换）。
"""

from __future__ import annotations

import re
from functools import lru_cache

_STRIP = re.compile(r"[\W_]+")


@lru_cache(maxsize=4096)
def normalize(text: str | None) -> str:
    """移除全部非字母数字字符并小写（中文属于 \\w，保留）。"""
    return _STRIP.sub("", text or "").casefold()


def normalized_match(a: str | None, b: str | None) -> bool:
    """双向包含匹配（含相等）。空目标一律不匹配，防止空串误命中。"""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return False
    return na in nb or nb in na
