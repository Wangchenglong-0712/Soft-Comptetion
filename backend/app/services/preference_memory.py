"""长期偏好记忆（P1-6）：从本人委托行为学习显式、可编辑、可清空的偏好画像。

原则：
- 只使用本人委托条件与改单行为，不推断敏感属性、不跨用户；
- 偏好全部显式展示（含证据数/置信度/来源），用户可手工覆盖或一键清空并暂停学习；
- AI 帮填/草稿只把它作为「默认建议」回填，最终仍由用户确认提交。
"""

from __future__ import annotations

import statistics
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import sessionmaker

from app.models import DelegationOrder, UserPreference
from app.services.clock import now_utc

ALLOWED_KEYS = (
    "time_pref", "direct_only", "cabin", "airline", "quantity", "budget_max", "route",
)
_LABELS = {
    "time_pref": "起飞时段",
    "direct_only": "只看直飞",
    "cabin": "舱等",
    "airline": "偏好航司",
    "quantity": "常用张数",
    "budget_max": "常见预算",
    "route": "常蹲航线",
}
_TIME_VALUES = {"早", "午", "晚", "红眼"}
_CABIN_VALUES = {"economy", "business", "first"}


class PreferenceError(ValueError):
    """偏好入参不合法。"""


def _entry_label(key: str, value) -> str:
    if key == "time_pref":
        return {"早": "早班", "午": "午间", "晚": "晚班", "红眼": "凌晨/红眼"}.get(str(value), str(value))
    if key == "direct_only":
        return "只看直飞" if value else "不限直飞"
    if key == "cabin":
        return {"economy": "经济舱", "business": "商务舱", "first": "头等舱"}.get(str(value), str(value))
    if key == "budget_max":
        return f"¥{value} 以内"
    if key == "quantity":
        return f"{value} 张"
    return str(value)


class PreferenceMemoryService:
    def __init__(self, session_factory: sessionmaker, *, enabled: bool = True) -> None:
        self._session_factory = session_factory
        self._enabled = enabled

    def _load_row(self, session, user_id: str) -> UserPreference | None:
        return session.get(UserPreference, user_id)

    def _learn(self, orders: list[DelegationOrder]) -> dict:
        """从委托历史统计偏好（至少 2 条证据且占比 >= 0.6）。"""
        entries: dict[str, dict] = {}
        total = len(orders)
        if total < 2:
            return entries
        conditions_list = [dict(order.conditions or {}) for order in orders]

        def categorical(key: str, getter, allowed: set[str] | None = None) -> None:
            counts: dict[str, int] = {}
            for order, cond in zip(orders, conditions_list):
                value = getter(order, cond)
                if value in (None, "", False):
                    continue
                value = str(value)
                if allowed and value not in allowed:
                    continue
                counts[value] = counts.get(value, 0) + 1
            if not counts:
                return
            top_value, top_count = max(counts.items(), key=lambda item: item[1])
            confidence = top_count / total
            if top_count >= 2 and confidence >= 0.6:
                entries[key] = {
                    "key": key,
                    "value": top_value,
                    "label": _entry_label(key, top_value),
                    "confidence": round(confidence, 2),
                    "evidence": top_count,
                    "total": total,
                    "source": "learned",
                }

        categorical("time_pref", lambda o, c: c.get("time_pref"), _TIME_VALUES)
        categorical("cabin", lambda o, c: c.get("cabin"), _CABIN_VALUES)
        categorical("airline", lambda o, c: c.get("airline"))
        categorical("route", lambda o, c: c.get("route"))

        direct_true = sum(1 for c in conditions_list if str(c.get("direct_only")) == "true")
        if direct_true >= 2 and direct_true / total >= 0.6:
            entries["direct_only"] = {
                "key": "direct_only",
                "value": True,
                "label": _entry_label("direct_only", True),
                "confidence": round(direct_true / total, 2),
                "evidence": direct_true,
                "total": total,
                "source": "learned",
            }

        quantities = [int(o.quantity) for o in orders if o.quantity]
        if len(quantities) >= 2:
            mode_q = max(set(quantities), key=quantities.count)
            count_q = quantities.count(mode_q)
            if count_q >= 2 and count_q / total >= 0.6:
                entries["quantity"] = {
                    "key": "quantity",
                    "value": mode_q,
                    "label": _entry_label("quantity", mode_q),
                    "confidence": round(count_q / total, 2),
                    "evidence": count_q,
                    "total": total,
                    "source": "learned",
                }

        budgets = [int(o.budget_max) for o in orders if o.budget_max]
        if len(budgets) >= 2:
            median_budget = int(round(statistics.median(budgets)))
            same_band = sum(1 for b in budgets if abs(b - median_budget) <= max(50, median_budget * 0.15))
            if same_band >= 2 and same_band / len(budgets) >= 0.6:
                entries["budget_max"] = {
                    "key": "budget_max",
                    "value": median_budget,
                    "label": _entry_label("budget_max", median_budget),
                    "confidence": round(same_band / len(budgets), 2),
                    "evidence": same_band,
                    "total": len(budgets),
                    "source": "learned",
                }
        return entries

    @staticmethod
    def _out(user_id: str, profile: dict) -> dict:
        entries = profile.get("entries") or {}
        rows = []
        for key in ALLOWED_KEYS:
            if key not in entries:
                continue
            entry = dict(entries[key])
            entry["key"] = key
            entry["label"] = _entry_label(key, entry.get("value"))
            rows.append(entry)
        return {
            "user_id": user_id,
            "enabled": True,
            "learning_enabled": bool(profile.get("learning_enabled", True)),
            "entries": {row["key"]: row for row in rows},
            "list": rows,
            "updated_at": profile.get("updated_at"),
        }

    def get_profile(self, user_id: str, *, refresh: bool = True) -> dict:
        with self._session_factory.begin() as session:
            row = self._load_row(session, user_id)
            profile = dict(row.profile or {}) if row else {}
            learning_enabled = bool(profile.get("learning_enabled", True))
            entries = dict(profile.get("entries") or {})
            if self._enabled and refresh and learning_enabled:
                orders = list(
                    session.scalars(
                        select(DelegationOrder)
                        .where(DelegationOrder.user_id == user_id)
                        .order_by(DelegationOrder.id.asc())
                    ).all()
                )
                learned = self._learn(orders)
                # 手工覆盖优先：保留 manual 条目，其余用最新学习结果
                merged = {**learned}
                for key, entry in entries.items():
                    if entry.get("source") == "manual":
                        merged[key] = entry
                entries = merged
                profile = {
                    **profile,
                    "entries": entries,
                    "learning_enabled": True,
                    "updated_at": now_utc().isoformat(),
                }
                if row is None:
                    row = UserPreference(user_id=user_id, profile=profile)
                    session.add(row)
                else:
                    row.profile = profile
            elif row is None:
                return self._out(
                    user_id,
                    {"entries": {}, "learning_enabled": True, "updated_at": None},
                )
        return self._out(user_id, profile)

    def _validate_entry(self, key: str, value) -> object:
        if key not in ALLOWED_KEYS:
            raise PreferenceError(f"不支持的偏好字段: {key}")
        if value is None or value == "":
            return None
        if key == "time_pref":
            if str(value) not in _TIME_VALUES:
                raise PreferenceError("time_pref 只能是 早/午/晚/红眼")
            return str(value)
        if key == "direct_only":
            if not isinstance(value, bool):
                raise PreferenceError("direct_only 必须是布尔值")
            return value
        if key == "cabin":
            if str(value) not in _CABIN_VALUES:
                raise PreferenceError("cabin 只能是 economy/business/first")
            return str(value)
        if key == "airline":
            text = str(value).strip()
            if not text or len(text) > 32:
                raise PreferenceError("airline 长度需在 1–32 之间")
            return text
        if key == "quantity":
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise PreferenceError("quantity 必须是 1–99 的整数") from exc
            if number < 1 or number > 99:
                raise PreferenceError("quantity 必须是 1–99 的整数")
            return number
        if key == "budget_max":
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise PreferenceError("budget_max 必须是正整数") from exc
            if number < 1 or number > 10_000_000:
                raise PreferenceError("budget_max 必须是 1–10,000,000 的整数")
            return number
        if key == "route":
            text = str(value).strip()
            if not text or "-" not in text or len(text) > 64:
                raise PreferenceError("route 格式示例：福州-成都")
            return text
        return value

    def update_manual(self, user_id: str, entries: dict) -> dict:
        if not isinstance(entries, dict):
            raise PreferenceError("entries 必须是对象")
        if len(entries) > len(ALLOWED_KEYS):
            raise PreferenceError("偏好字段过多")
        with self._session_factory.begin() as session:
            row = self._load_row(session, user_id)
            profile = dict(row.profile or {}) if row else {}
            current = dict(profile.get("entries") or {})
            for key, raw_value in entries.items():
                value = self._validate_entry(key, raw_value)
                if value is None:
                    current.pop(key, None)
                    continue
                current[key] = {
                    "key": key,
                    "value": value,
                    "label": _entry_label(key, value),
                    "confidence": 1.0,
                    "evidence": 0,
                    "total": 0,
                    "source": "manual",
                }
            profile = {
                **profile,
                "entries": current,
                "learning_enabled": False,  # 手工编辑后暂停自动学习覆盖，用户可点“重新学习”
                "updated_at": now_utc().isoformat(),
            }
            if row is None:
                session.add(UserPreference(user_id=user_id, profile=profile))
            else:
                row.profile = profile
                row.updated_at = now_utc()
        return self._out(user_id, profile)

    def clear(self, user_id: str, *, pause_learning: bool = True) -> dict:
        """清空全部偏好；默认暂停自动学习，避免下次打开又被旧委托学回来。"""
        with self._session_factory.begin() as session:
            row = self._load_row(session, user_id)
            profile = {
                "entries": {},
                "learning_enabled": not pause_learning,
                "updated_at": now_utc().isoformat(),
                "cleared_at": now_utc().isoformat(),
            }
            if row is None:
                session.add(UserPreference(user_id=user_id, profile=profile))
            else:
                row.profile = profile
                row.updated_at = now_utc()
        return self._out(user_id, profile)

    def refresh(self, user_id: str) -> dict:
        """重新开启自动学习并立即重算。"""
        with self._session_factory.begin() as session:
            row = self._load_row(session, user_id)
            profile = dict(row.profile or {}) if row else {}
            profile["learning_enabled"] = True
            if row is None:
                session.add(UserPreference(user_id=user_id, profile=profile))
            else:
                row.profile = profile
        return self.get_profile(user_id, refresh=True)

    def suggest_defaults(self, user_id: str) -> dict:
        profile = self.get_profile(user_id, refresh=True)
        entries = profile.get("entries") or {}
        values = {key: entry.get("value") for key, entry in entries.items()}
        return {
            "values": values,
            "sources": {
                key: {
                    "label": entry.get("label"),
                    "source": entry.get("source"),
                    "confidence": entry.get("confidence"),
                    "evidence": entry.get("evidence"),
                }
                for key, entry in entries.items()
            },
        }

    def apply_to_spec(self, user_id: str, spec: dict) -> tuple[dict, list[dict]]:
        """把偏好作为默认值填入缺失字段，返回 (新 spec, 应用列表)。不覆盖用户明确给出的值。"""
        if not self._enabled:
            return spec, []
        defaults = self.suggest_defaults(user_id)
        values = defaults.get("values") or {}
        sources = defaults.get("sources") or {}
        if not values:
            return spec, []
        spec = {**spec, "conditions": dict(spec.get("conditions") or {})}
        applied: list[dict] = []

        def record(key: str, value) -> None:
            meta = sources.get(key, {})
            applied.append(
                {
                    "key": key,
                    "value": value,
                    "label": _entry_label(key, value),
                    "source": meta.get("source", "learned"),
                    "confidence": meta.get("confidence"),
                }
            )

        cond = spec["conditions"]
        for key in ("time_pref", "direct_only", "cabin", "airline"):
            if key in values and not cond.get(key):
                value = values[key]
                if key == "direct_only":
                    if value is True:
                        cond[key] = "true"
                        record(key, True)
                else:
                    cond[key] = str(value)
                    record(key, value)
        if "route" in values and not cond.get("route") and not cond.get("flight_no"):
            route = str(values["route"])
            cond["route"] = route
            if not spec.get("target") or spec.get("target") in ("", "flight"):
                spec["target"] = route
            record("route", route)
        if values.get("quantity") is not None and spec.get("quantity") is None:
            spec["quantity"] = int(values["quantity"])
            record("quantity", spec["quantity"])
        if values.get("budget_max") is not None and spec.get("budget_max") is None:
            spec["budget_max"] = int(values["budget_max"])
            record("budget_max", spec["budget_max"])
        return spec, applied


__all__ = ["PreferenceMemoryService", "PreferenceError", "ALLOWED_KEYS"]
