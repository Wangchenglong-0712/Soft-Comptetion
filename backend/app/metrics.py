"""轻量指标注册表：零依赖，输出 Prometheus 文本格式（/metrics）。

只保留低基数标签（方法/归一化路径/状态码），避免把订单 id 等高基数值作为标签。
"""

from __future__ import annotations

import re
import threading
from collections import defaultdict

_DIGITS_RE = re.compile(r"/\d+(?=/|$)")
_HEX_RE = re.compile(r"/[0-9a-fA-F]{8,}(?=/|$)")


def normalize_path(path: str) -> str:
    """把 /api/orders/123/receipts 归一化为 /api/orders/{id}/receipts，控制标签基数。"""
    text = _DIGITS_RE.sub("/{id}", str(path or "/"))
    text = _HEX_RE.sub("/{id}", text)
    return text


def _escape_label(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, dict[tuple[tuple[str, str], ...], float]] = defaultdict(dict)
        self._gauges: dict[str, dict[tuple[tuple[str, str], ...], float]] = defaultdict(dict)

    @staticmethod
    def _key(labels: dict[str, str]) -> tuple[tuple[str, str], ...]:
        return tuple(sorted((str(k), str(v)) for k, v in (labels or {}).items()))

    def inc(self, name: str, value: float = 1.0, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            bucket = self._counters[name]
            bucket[key] = bucket.get(key, 0.0) + float(value)

    def observe_duration(self, name: str, duration_ms: float, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            self._counters[f"{name}_sum"][key] = (
                self._counters[f"{name}_sum"].get(key, 0.0) + float(duration_ms)
            )
            self._counters[f"{name}_count"][key] = (
                self._counters[f"{name}_count"].get(key, 0.0) + 1.0
            )

    def set_gauge(self, name: str, value: float, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            self._gauges[name][key] = float(value)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "counters": {k: dict(v) for k, v in self._counters.items()},
                "gauges": {k: dict(v) for k, v in self._gauges.items()},
            }

    def render_prometheus(self) -> str:
        with self._lock:
            counters = {k: dict(v) for k, v in self._counters.items()}
            gauges = {k: dict(v) for k, v in self._gauges.items()}
        lines: list[str] = []
        for name in sorted(counters):
            metric = name if name.endswith(("_total", "_sum", "_count")) else f"{name}_total"
            lines.append(f"# TYPE {metric} counter")
            for labels, value in sorted(counters[name].items()):
                label_text = ""
                if labels:
                    inner = ",".join(f'{k}="{_escape_label(v)}"' for k, v in labels)
                    label_text = "{" + inner + "}"
                lines.append(f"{metric}{label_text} {value}")
        for name in sorted(gauges):
            lines.append(f"# TYPE {name} gauge")
            for labels, value in sorted(gauges[name].items()):
                label_text = ""
                if labels:
                    inner = ",".join(f'{k}="{_escape_label(v)}"' for k, v in labels)
                    label_text = "{" + inner + "}"
                lines.append(f"{name}{label_text} {value}")
        return "\n".join(lines) + "\n"


__all__ = ["MetricsRegistry", "normalize_path"]
