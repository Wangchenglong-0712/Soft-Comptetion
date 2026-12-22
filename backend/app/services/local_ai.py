"""本地轻量 AI 引擎（端侧降级推理，零网络、零新依赖）。

包含三块可离线运行的能力：
1. 小模型意图分类：字符 unigram/bigram 哈希特征 + 多项逻辑回归（权重 JSON 随仓库提供，
   由 scripts/train_local_model.py 纯 Python 训练导出）；
2. 结构化委托草稿：复用订单规则解析 + 补充槽位抽取，在云端 LLM 不可用时仍可「AI 帮填」；
3. 本地行程规划与解释：按订单事实、天气、城市球面距离生成可解释的行程时间线与建议。
"""

from __future__ import annotations

import json
import math
import re
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.services.city_adcode import CITY_ADCODE, city_adcode, route_destination_adcode
from app.services.clock import shanghai_now
from app.services.flight_fees import city_coordinates, segment_distance_km

INTENTS: tuple[str, ...] = ("create", "query", "cancel", "update", "other")
_MODEL_PATH = Path(__file__).resolve().parents[1] / "ai_assets" / "local_intent_model.json"
_FEATURE_SPACE = 512

_NUM_CN = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _hash_feature(token: str, space: int = _FEATURE_SPACE) -> int:
    return zlib.crc32(token.encode("utf-8")) % space


def extract_feature_indices(text: str, space: int = _FEATURE_SPACE) -> list[int]:
    """字符 unigram + bigram 哈希特征（训练脚本与推理共用，保证一致）。"""
    clean = re.sub(r"\s+", "", str(text or "").lower())
    indices: list[int] = []
    for ch in clean:
        indices.append(_hash_feature(f"u:{ch}", space))
    for i in range(len(clean) - 1):
        indices.append(_hash_feature(f"b:{clean[i:i + 2]}", space))
    for kw in ("帮我", "蹲", "盯", "机票", "航班", "预算", "改成", "取消", "我的", "委托", "往返", "回收", "多少"):
        if kw in clean:
            indices.append(_hash_feature(f"k:{kw}", space))
    # 特征去重计数，控制向量长度
    counts: dict[int, int] = {}
    for idx in indices:
        counts[idx] = counts.get(idx, 0) + 1
    return sorted(counts.keys())


def softmax(scores: dict[str, float]) -> dict[str, float]:
    if not scores:
        return {}
    max_score = max(scores.values())
    exps = {k: math.exp(v - max_score) for k, v in scores.items()}
    total = sum(exps.values()) or 1.0
    return {k: v / total for k, v in exps.items()}


class LocalAIEngine:
    """本地端侧模型：无网络可用，作为云端 LLM 的降级与隐私优先选项。"""

    def __init__(
        self,
        *,
        asset_path: str | Path | None = None,
        now_fn=None,
        enabled: bool = True,
    ) -> None:
        self._asset_path = Path(asset_path) if asset_path else _MODEL_PATH
        self._now_fn = now_fn or shanghai_now
        self._enabled = bool(enabled)
        self._model: dict | None = None
        self._load_attempted = False

    @property
    def available(self) -> bool:
        return self._enabled and self._load() is not None

    def info(self) -> dict:
        model = self._load()
        if model is None:
            return {
                "available": False,
                "name": "local-intent",
                "version": None,
                "intents": list(INTENTS),
                "feature_space": _FEATURE_SPACE,
                "note": "本地模型权重缺失，AI 草稿将退化为基础规则解析",
            }
        return {
            "available": self._enabled,
            "name": model.get("name", "local-intent"),
            "version": model.get("version"),
            "intents": model.get("labels", list(INTENTS)),
            "feature_space": model.get("feature_space", _FEATURE_SPACE),
            "trained_samples": model.get("samples"),
            "train_accuracy": model.get("accuracy"),
            "eval_samples": (model.get("eval") or {}).get("samples"),
            "eval_accuracy": (model.get("eval") or {}).get("accuracy"),
            "eval_macro_f1": (model.get("eval") or {}).get("macro_f1"),
            "eval_per_label": (model.get("eval") or {}).get("per_label"),
            "note": "端侧/本地轻量意图模型（字符哈希 + 多项逻辑回归），零网络可运行；含独立留出评估集指标",
        }

    def _load(self) -> dict | None:
        if not self._enabled:
            return None
        if self._load_attempted:
            return self._model
        self._load_attempted = True
        try:
            self._model = json.loads(self._asset_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._model = None
        return self._model

    # ---- 意图分类小模型 ----

    def predict_intent(self, text: str) -> dict:
        model = self._load()
        if model is None:
            return {
                "intent": "other",
                "confidence": 0.0,
                "scores": {},
                "source": "rules_fallback",
                "model": "local-intent-unavailable",
            }
        labels: list[str] = model.get("labels") or list(INTENTS)
        space = int(model.get("feature_space") or _FEATURE_SPACE)
        weights: dict[str, list[float]] = model.get("weights") or {}
        bias: dict[str, float] = model.get("bias") or {}
        indices = extract_feature_indices(text, space)
        scores: dict[str, float] = {}
        for label in labels:
            w = weights.get(label) or []
            total = float(bias.get(label, 0.0))
            for idx in indices:
                if idx < len(w):
                    total += float(w[idx])
            scores[label] = total
        probs = softmax(scores)
        best = max(probs.items(), key=lambda item: item[1]) if probs else ("other", 0.0)
        return {
            "intent": best[0],
            "confidence": round(float(best[1]), 4),
            "scores": {k: round(v, 4) for k, v in probs.items()},
            "source": "local_model",
            "model": str(model.get("version") or "local-intent-v1"),
        }

    # ---- 结构化草稿（云端不可用/关闭时的本地路线） ----

    _BUDGET_EXTRA = re.compile(
        r"(?:(?:预算|最多|不超过|封顶|控制在)\s*[¥￥]?\s*(\d{2,7})|[¥￥]\s*(\d{2,7})|(\d{2,7})\s*(?:元|块|以内|以下))"
    )
    _QUANTITY = re.compile(r"(\d+|[一两二三四五六七八九十])\s*(?:张|人|位|个)")

    @staticmethod
    def _known_cities_in(text: str) -> list[str]:
        """按出现位置识别文本中的已知城市（支持任意方向航线，避免长名/顺序误判）。"""
        matches: list[tuple[int, str]] = []
        for city in CITY_ADCODE:
            start = 0
            while True:
                idx = text.find(city, start)
                if idx < 0:
                    break
                matches.append((idx, city))
                start = idx + len(city)
        matches.sort(key=lambda item: (item[0], -len(item[1])))
        found: list[str] = []
        last_end = -1
        for idx, city in matches:
            if idx < last_end:
                continue
            found.append(city)
            last_end = idx + len(city)
        return found

    def _extract_route_loose(self, text: str) -> str | None:
        cities = self._known_cities_in(text)
        if len(cities) >= 2:
            return f"{cities[0]}-{cities[1]}"
        m = re.search(
            r"([\u4e00-\u9fa5]{2,6}?)(?:到|至|飞往?|→|->|-)([\u4e00-\u9fa5]{2,6}?)(?:的|特价|直飞|往返|机票|航班|$)",
            text,
        )
        if not m:
            return None
        origin = re.sub(r"^(帮我|想|从|由|蹲|盯)", "", m.group(1))
        dest = re.sub(r"(机票|航班|特价).*$", "", m.group(2))
        if not origin or not dest or origin == dest:
            return None
        if any(k in origin for k in ("帮我", "明天", "后天", "下周", "周")):
            return None
        return f"{origin}-{dest}"

    def extract_slots(self, text: str) -> dict:
        """从自然语言抽取机票槽位（不依赖云端模型）。"""
        from app.engines.order_parser import OrderParser

        now = self._now_fn()
        parser = OrderParser(None, now_fn=lambda: now)
        parsed = parser._parse_via_rules(text)

        # 规则解析可能把修饰词吞进城市名（如“成都的晚班”）：有已知城市对时以城市对为准
        cities = self._known_cities_in(text)
        route = f"{cities[0]}-{cities[1]}" if len(cities) >= 2 else None
        if not route and parsed.category.value == "flight":
            # 航线补抽（规则解析要求带"机票/航班"结尾，口语可能省略）
            route = self._extract_route_loose(text)
        if route and parsed.category.value == "flight":
            parsed.conditions["route"] = route
            flight_nos = list(dict.fromkeys(OrderParser._RE_FLIGHT_NO.findall(text)))
            parsed.target = f"{flight_nos[0]} {route}" if flight_nos else route
        elif route and parsed.category.value != "flight" and any(
            k in text for k in ("机票", "航班", "飞", "往返", "直飞", "经济舱", "商务舱", "舱")
        ):
            parsed.category = parsed.category.__class__("flight")
            parsed.conditions["route"] = route
            parsed.target = route

        # 预算补抽：支持“800以内/不超过800/¥800/800块”
        if parsed.budget_max is None:
            for match in self._BUDGET_EXTRA.finditer(text):
                token = next((g for g in match.groups() if g), None)
                if token is None:
                    continue
                value = int(token)
                if 50 <= value <= 10_000_000:
                    parsed.budget_max = value
                    break
        if parsed.quantity is None:
            m = self._QUANTITY.search(text)
            if m:
                token = m.group(1)
                parsed.quantity = int(token) if token.isdigit() else _NUM_CN.get(token)

        if any(k in text for k in ("往返", "双程", "来回", "返程")):
            parsed.conditions.setdefault("round_trip", "1")

        # 目的地 adcode / 城市信息（供后续天气、行程使用）
        route = parsed.conditions.get("route")
        dest = route.split("-", 1)[1] if route and "-" in route else None
        return {
            "route": route,
            "origin": route.split("-", 1)[0] if route and "-" in route else None,
            "destination": dest,
            "destination_adcode": city_adcode(dest) if dest else None,
            "date": parsed.conditions.get("date"),
            "date_start": parsed.conditions.get("date_start"),
            "date_end": parsed.conditions.get("date_end"),
            "time_pref": parsed.conditions.get("time_pref"),
            "direct_only": parsed.conditions.get("direct_only") == "true",
            "cabin": parsed.conditions.get("cabin"),
            "airline": parsed.conditions.get("airline"),
            "flight_no": parsed.conditions.get("flight_no"),
            "budget_max": parsed.budget_max,
            "quantity": parsed.quantity,
            "valid_until": parsed.valid_until.isoformat() if parsed.valid_until else None,
        }

    def draft_flight_spec(self, text: str) -> dict:
        """本地端侧草稿：意图小模型 + 槽位抽取 → 与云端一致的委托单草稿。"""
        from app.engines.order_parser import OrderParser

        now = self._now_fn()
        parser = OrderParser(None, now_fn=lambda: now)
        spec_obj = parser._parse_via_rules(text)
        intent = self.predict_intent(text)
        # 空调补充：文本明显在描述机票但规则判为其他类别时纠正
        if spec_obj.category.value != "flight" and (
            self._extract_route_loose(text)
            or any(k in text for k in ("机票", "航班", "往返", "直飞", "经济舱", "商务舱", "头等舱"))
        ):
            spec_obj.category = spec_obj.category.__class__("flight")
        if spec_obj.category.value == "flight":
            cities = self._known_cities_in(text)
            route = f"{cities[0]}-{cities[1]}" if len(cities) >= 2 else None
            if route:
                spec_obj.conditions["route"] = route
                flight_nos = list(dict.fromkeys(OrderParser._RE_FLIGHT_NO.findall(text)))
                spec_obj.target = f"{flight_nos[0]} {route}" if flight_nos else route
            elif "route" not in spec_obj.conditions:
                route = self._extract_route_loose(text)
                if route:
                    spec_obj.conditions["route"] = route
                    if not spec_obj.target or spec_obj.target.startswith("帮我"):
                        spec_obj.target = route
            if spec_obj.budget_max is None:
                for match in self._BUDGET_EXTRA.finditer(text):
                    token = next((g for g in match.groups() if g), None)
                    if token is None:
                        continue
                    value = int(token)
                    if 50 <= value <= 10_000_000:
                        spec_obj.budget_max = value
                        break
            if spec_obj.quantity is None:
                m = self._QUANTITY.search(text)
                if m:
                    token = m.group(1)
                    spec_obj.quantity = int(token) if token.isdigit() else _NUM_CN.get(token)
            if spec_obj.target and "-" not in spec_obj.target and spec_obj.conditions.get("route"):
                spec_obj.target = spec_obj.conditions["route"]
        spec_dict = spec_obj.model_dump(mode="json")
        missing = []
        if spec_obj.category.value != "flight":
            missing.append("category")
        if "route" not in spec_obj.conditions and not spec_obj.conditions.get("flight_no"):
            missing.append("route")
        if not spec_obj.conditions.get("date") and not (
            spec_obj.conditions.get("date_start") and spec_obj.conditions.get("date_end")
        ):
            missing.append("date")
        if spec_obj.quantity is None:
            missing.append("quantity")
        return {
            "spec": spec_dict,
            "reply": "已由本地端侧模型生成草稿，请确认后提交" if spec_obj.category.value == "flight" else "本地模型只识别出部分条件，请手动补全",
            "source": "local_model",
            "model": str(self._load().get("version") if self._load() else "local-rules"),
            "intent": intent,
            "confidence": intent.get("confidence", 0.0),
            "missing_fields": missing,
            "follow_up_questions": spec_obj.follow_up_questions,
        }

    # ---- 本地行程规划（无云端 LLM 时仍可给出结构化方案） ----

    def plan_trip(self, facts: dict) -> dict:
        """按事实生成可解释行程时间线；只使用传入事实，不编造价格/链接。"""
        route = facts.get("route") or facts.get("target") or "行程"
        trip_date = facts.get("date") or ""
        depart_time = facts.get("depart_time") or ""
        flight_no = facts.get("flight_no") or ""
        weather = facts.get("weather") or ""
        distance_km = facts.get("distance_km")
        notes = (facts.get("notes") or "").strip()
        image_facts = facts.get("image_facts") or []

        timeline: list[dict] = []
        if trip_date:
            try:
                dep_date = datetime.fromisoformat(str(trip_date)).date()
                timeline.append(
                    {
                        "time": f"{dep_date.isoformat()} 前一天 20:00",
                        "title": "在线值机 / 检查证件",
                        "detail": "核对身份证/护照有效期，确认行李额并尝试在线选座（以航司官方渠道为准）。",
                    }
                )
            except ValueError:
                pass
        depart_label = depart_time or "起飞前"
        timeline.extend(
            [
                {
                    "time": f"{trip_date} {depart_label}".strip(),
                    "title": f"航班 {flight_no} 出发" if flight_no else f"{route} 出发",
                    "detail": (
                        "国内航班建议提前 2 小时到达机场；国际/港澳台航班建议提前 3 小时。"
                        if not facts.get("international")
                        else "国际/港澳台航班建议提前 3 小时到达机场，预留安检与边检时间。"
                    ),
                },
                {
                    "time": "出发前 1 小时",
                    "title": "安检与登机口",
                    "detail": "随身液体单瓶≤100ml，充电宝随身携带且≤100Wh（不托运），证件与登机牌放随手处。",
                },
            ]
        )
        if distance_km:
            timeline.insert(
                0,
                {
                    "time": "出发前",
                    "title": "市区 → 机场接驳",
                    "detail": f"出发地与目的地直线距离约 {round(float(distance_km))} km；请按当地路况预留地面交通时间。",
                },
            )
        if weather:
            timeline.append(
                {
                    "time": "落地后",
                    "title": "目的地天气与装备",
                    "detail": f"目的地天气预报：{weather}。请按天气准备雨具/外套/防晒。",
                }
            )
        if notes:
            timeline.append(
                {
                    "time": "你的补充",
                    "title": "行程备注",
                    "detail": notes[:300],
                }
            )
        for item in image_facts:
            timeline.append(
                {
                    "time": "图片信息",
                    "title": str(item.get("title") or "图片识别内容"),
                    "detail": str(item.get("detail") or item)[:300],
                }
            )

        tips: list[str] = ["价格与余票以飞猪官方页面为准；出行前请再次核对航班动态。"]
        if "雨" in weather or "雷" in weather:
            tips.append("目的地有降雨：随身带折叠伞，电子设备做好防水。")
        if "雪" in weather:
            tips.append("目的地有降雪：航班可能延误，关注官方航班动态并穿防滑鞋。")
        temp_range = re.findall(r"(-?\d+)\s*~\s*(-?\d+)", weather)
        if temp_range:
            low, high = int(temp_range[0][0]), int(temp_range[0][1])
            if low <= 8:
                tips.append("目的地早晚偏冷：带一件保暖外套。")
            if high >= 30:
                tips.append("目的地白天气温较高：注意防晒与补水。")
        if not facts.get("weather"):
            tips.append("暂未获取到目的地天气：出发前请自行查看官方预报。")
        if not facts.get("date"):
            tips.append("委托尚未指定具体出发日期，请确认行程后再生成精确时间线。")
        additions = ["两地交通/接送机确认单"]
        if "雨" in weather:
            additions.append("折叠伞")
        if "海" in route or "三亚" in route or "厦门" in route or "海口" in route:
            additions.append("泳衣/防晒")
        summary = (
            f"{route} · {trip_date or '日期待定'}"
            f"{(' · ' + depart_time) if depart_time else ''}"
            f"{(' · ' + weather) if weather else ''}"
        )
        return {
            "summary": summary,
            "timeline": timeline,
            "tips": tips,
            "checklist_additions": additions,
            "weather": weather or None,
            "distance_km": round(float(distance_km)) if distance_km else None,
            "source": "local_model",
            "model": "local-trip-planner-v1",
        }

    # ---- 本地等待洞察/决策解释自然语言化 ----

    def narrate_forecast(self, facts: dict) -> str:
        recommendation = facts.get("recommendation")
        current = facts.get("current_price")
        low = facts.get("history_low")
        score = facts.get("buy_score")
        parts: list[str] = []
        if current is not None and low is not None:
            if current <= low:
                parts.append(f"当前价 ¥{current} 已追平近阶段最低价")
            else:
                parts.append(f"当前价 ¥{current} 比近阶段最低 ¥{low} 高 ¥{current - low}")
        if recommendation == "buy_now":
            parts.append("时机评分偏高，若行程已确定可优先考虑锁定")
        elif recommendation == "watch":
            parts.append("时机评分中性，建议保持预算提醒并继续观察趋势")
        elif recommendation == "wait":
            parts.append("时机评分偏低，可再等降价或放宽日期/时段")
        if score is not None:
            parts.append(f"综合时机评分 {score}/100（基于本地历史报价统计，不构成保证）")
        return "；".join(parts) if parts else "历史样本不足，暂无法给出时机判断。"

    def share_advice(self, members: list[dict], consensus: dict) -> str:
        """共享委托共识建议（本地解释，零网络）。"""
        if not members:
            return "还没有成员：把邀请码发给同伴，大家各自填写预算与偏好后自动生成共识。"
        notes: list[str] = []
        budgets = [(m.get("display_name"), m.get("budget_max")) for m in members if m.get("budget_max") is not None]
        if len(budgets) >= 2:
            low_member, low_budget = min(budgets, key=lambda item: item[1])
            notes.append(f"预算最紧的是「{low_member}」¥{low_budget}，共识预算按最严格成员取 ¥{consensus.get('budget_max')}")
        if consensus.get("conflicts"):
            notes.append("存在偏好冲突：" + "；".join(consensus["conflicts"]))
        else:
            notes.append("成员偏好暂无冲突，可直接按共识条件更新委托")
        return "。".join(notes) + "。建议由委托发起人确认后再应用。"


__all__ = ["LocalAIEngine", "extract_feature_indices", "softmax", "INTENTS", "route_destination_adcode", "segment_distance_km", "city_coordinates"]
