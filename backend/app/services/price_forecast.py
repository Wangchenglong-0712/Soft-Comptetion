"""AI 价格预测 / 最佳蹲守时机评分（P1-5）。

纯本地统计学习（线性趋势回归 + 历史分位 + 波动率），零外部依赖、零网络：
- 只读取同航线/同日期集合/同价格口径（默认含税估算 final）的历史巡检快照；
- 输出可解释因子（当前分位、趋势斜率、样本置信度）与 0-100 时机评分；
- 明确声明「基于历史估算，不构成保证」，绝不自动下单或改单。
"""

from __future__ import annotations

import logging
import statistics
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models import DelegationOrder, FlightPriceSnapshot
from app.services.clock import now_utc, utc_to_local
from app.services.flight_fees import PRICE_BASIS_FINAL
from app.services.local_ai import LocalAIEngine
from app.services.price_history import load_preferred_offers
from app.services.price_trend import _main_dates
from app.services.trip_legs import leg_definitions, leg_remaining

logger = logging.getLogger(__name__)

DISCLAIMER = "基于历史报价统计估算，不构成价格保证；实际价格与余票以飞猪官方页面为准"


class PriceForecastError(ValueError):
    """委托单不支持价格预测（如非机票）。"""


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _sigmoid(value: float) -> float:
    if value >= 0:
        z = 2.718281828459045 ** (-value)
        return 1.0 / (1.0 + z)
    z = 2.718281828459045 ** value
    return z / (1.0 + z)


def _calibration_bins(pairs: list[tuple[float, float]]) -> list[dict]:
    """把（预测上涨概率, 实际上涨 0/1）分箱，输出可解释的校准曲线数据。"""
    bins = []
    for idx in range(5):
        low, high = idx * 0.2, (idx + 1) * 0.2
        bucket = [pair for pair in pairs if low <= pair[0] < high or (idx == 4 and pair[0] >= high)]
        if not bucket:
            continue
        predicted = sum(p for p, _ in bucket) / len(bucket)
        actual = sum(y for _, y in bucket) / len(bucket)
        bins.append(
            {
                "bin": f"{int(low * 100)}-{int(high * 100)}%",
                "count": len(bucket),
                "predicted_up_rate": round(predicted, 3),
                "actual_up_rate": round(actual, 3),
            }
        )
    return bins


def _linear_fit(points: list[tuple[float, float]]) -> tuple[float, float]:
    """最小二乘拟合 y = intercept + slope * x；样本不足返回 (最后值, 0)。"""
    if not points:
        return 0.0, 0.0
    if len(points) == 1:
        return points[0][1], 0.0
    n = len(points)
    mean_x = sum(x for x, _ in points) / n
    mean_y = sum(y for _, y in points) / n
    denom = sum((x - mean_x) ** 2 for x, _ in points)
    if denom == 0:
        return mean_y, 0.0
    slope = sum((x - mean_x) * (y - mean_y) for x, y in points) / denom
    intercept = mean_y - slope * mean_x
    return intercept, slope


def _walk_forward_backtest(points: list[tuple[float, float]]) -> dict:
    """滚动一步预测回测：用第 i 天前的数据拟合线性趋势，预测第 i 天并与实际比较。

    只用于给前端/评委一个可验证的误差参考，不参与评分计算，也不构成价格保证。
    """
    if len(points) < 4:
        return {
            "method": "walk_forward_linear",
            "evaluated_days": 0,
            "mae": None,
            "mape_pct": None,
            "naive_mae": None,
            "naive_mape_pct": None,
            "mae_skill_vs_naive": None,
            "direction_accuracy": None,
            "brier_score": None,
            "calibration_bins": [],
            "note": "历史日级样本不足（至少 4 天）暂未回测",
        }
    abs_errors: list[float] = []
    pct_errors: list[float] = []
    naive_abs_errors: list[float] = []
    naive_pct_errors: list[float] = []
    direction_hits = 0
    direction_total = 0
    probability_pairs: list[tuple[float, float]] = []
    for idx in range(3, len(points)):
        history = points[:idx]
        x_actual, y_actual = points[idx]
        intercept, slope = _linear_fit(history)
        predicted = max(0.0, intercept + slope * x_actual)
        abs_errors.append(abs(predicted - y_actual))
        if y_actual:
            pct_errors.append(abs(predicted - y_actual) / abs(y_actual) * 100.0)
        # 基线：永远预测“与前一天持平”（naive persistence），用于判断线性模型是否有增益
        naive_pred = history[-1][1]
        naive_abs_errors.append(abs(naive_pred - y_actual))
        if y_actual:
            naive_pct_errors.append(abs(naive_pred - y_actual) / abs(y_actual) * 100.0)
        prev_actual = history[-1][1]
        actual_delta = y_actual - prev_actual
        pred_delta = predicted - prev_actual
        if abs(actual_delta) > 1e-9:
            direction_total += 1
            if (actual_delta > 0 and pred_delta > 0) or (actual_delta < 0 and pred_delta < 0):
                direction_hits += 1
            # 方向概率：把预测涨跌幅相对前一日价格映射到 0-1，再用实际涨跌算 Brier 分数
            scale = max(abs(prev_actual) * 0.02, 1.0) if prev_actual else 1.0
            probability_pairs.append((_sigmoid(pred_delta / scale), 1.0 if actual_delta > 0 else 0.0))
    evaluated = len(abs_errors)
    brier = (
        round(
            sum((predicted - actual) ** 2 for predicted, actual in probability_pairs)
            / len(probability_pairs),
            4,
        )
        if probability_pairs
        else None
    )
    mae = round(sum(abs_errors) / evaluated, 2)
    naive_mae = round(sum(naive_abs_errors) / evaluated, 2)
    return {
        "method": "walk_forward_linear",
        "evaluated_days": evaluated,
        "mae": mae,
        "mape_pct": round(sum(pct_errors) / len(pct_errors), 2) if pct_errors else None,
        "naive_mae": naive_mae,
        "naive_mape_pct": round(sum(naive_pct_errors) / len(naive_pct_errors), 2)
        if naive_pct_errors
        else None,
        "mae_skill_vs_naive": round(1.0 - mae / naive_mae, 4) if naive_mae > 0 else None,
        "direction_accuracy": round(direction_hits / direction_total, 4) if direction_total else None,
        "brier_score": brier,
        "calibration_bins": _calibration_bins(probability_pairs),
        "note": "历史日最低价滚动一步预测回测，附“与前一天持平”naive 基线对比；仅作误差与校准参考，不构成保证",
    }


class PriceForecastService:
    def __init__(
        self,
        session_factory: sessionmaker,
        *,
        enabled: bool = True,
        history_days: int = 30,
        price_basis: str = PRICE_BASIS_FINAL,
        local_engine: LocalAIEngine | None = None,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._enabled = enabled
        self._history_days = max(7, int(history_days))
        self._price_basis = price_basis
        self._local = local_engine or LocalAIEngine()
        self._now_fn = now_fn or now_utc

    def _empty_report(self, order: DelegationOrder, reason: str = "暂无足够历史报价") -> dict:
        return {
            "order_id": order.id,
            "route": (order.conditions or {}).get("route"),
            "price_basis": self._price_basis,
            "enabled": self._enabled,
            "sufficient_data": False,
            "sample_count": 0,
            "current_price": None,
            "history_low": None,
            "history_high": None,
            "history_median": None,
            "deal_score": None,
            "buy_score": None,
            "probability_buy": None,
            "probability_percent": None,
            "probability_label": "样本不足",
            "calibration": {
                "method": "score_sigmoid_backtest_shrink",
                "direction_accuracy": None,
                "brier_score": None,
                "bins": [],
                "note": "暂无历史数据，无法做概率校准",
            },
            "recommendation": "insufficient_data",
            "recommendation_label": "样本不足",
            "confidence": "low",
            "trend": {"direction": "flat", "slope_per_day": 0.0, "change_pct": 0.0},
            "forecast_next_days": [],
            "backtest": {
                "method": "walk_forward_linear",
                "evaluated_days": 0,
                "mae": None,
                "mape_pct": None,
                "direction_accuracy": None,
                "brier_score": None,
                "calibration_bins": [],
                "note": "暂无历史数据，无法回测",
            },
            "factors": [],
            "narrative": reason,
            "disclaimer": DISCLAIMER,
            "model": "local-linear-v1",
            "source": "local_model",
        }

    def build_forecast(self, order_id: int) -> dict:
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            if order.category.value != "flight":
                raise PriceForecastError("仅机票委托支持 AI 价格预测")
            cond = order.conditions or {}
            # 往返回程 / 多程：预测对象切到仍在蹲守的下一程航线与日期（支持灵活日期窗口）
            selected_cond = cond
            defs = leg_definitions(order)
            if defs:
                next_leg = next(
                    (d for d in defs if leg_remaining(order, d["id"]) > 0), defs[-1]
                )
                selected_cond = {**cond, "route": next_leg["route"]}
                if next_leg.get("date"):
                    selected_cond["date"] = next_leg["date"]
                    selected_cond.pop("date_start", None)
                    selected_cond.pop("date_end", None)
                else:
                    selected_cond.pop("date", None)
                    selected_cond["date_start"] = next_leg.get("date_start") or ""
                    selected_cond["date_end"] = next_leg.get("date_end") or ""
                if next_leg.get("dates"):
                    selected_cond["_forecast_dates"] = list(next_leg["dates"])
            route = selected_cond.get("route")
            if not route:
                return self._empty_report(order, "委托单缺少航线信息，无法做价格预测")
            cutoff = self._now_fn() - timedelta(days=self._history_days)
            wanted_dates = selected_cond.get("_forecast_dates") or sorted(
                _main_dates(selected_cond)
            )
            # 优先使用报价明细：按委托偏好（直飞/舱等/航司/时段）过滤，避免拿经济舱/中转价预测商务舱
            offers = load_preferred_offers(
                session,
                route=route,
                dates=sorted(wanted_dates),
                since=cutoff,
                conditions=cond,
                price_basis=self._price_basis,
            )
            rows = []
            if offers is None:
                stmt = (
                    select(FlightPriceSnapshot)
                    .where(
                        FlightPriceSnapshot.route == route,
                        FlightPriceSnapshot.checked_at >= cutoff,
                        FlightPriceSnapshot.price_basis == self._price_basis,
                    )
                    .order_by(FlightPriceSnapshot.checked_at.asc(), FlightPriceSnapshot.id.asc())
                )
                wanted_dates_fallback = selected_cond.get("_forecast_dates") or sorted(
                    _main_dates(selected_cond)
                )
                if wanted_dates_fallback:
                    stmt = stmt.where(FlightPriceSnapshot.date.in_(wanted_dates_fallback))
                rows = list(session.scalars(stmt).all())

        sample_count = len(offers) if offers is not None else len(rows)
        if (offers is not None and not offers) or (offers is None and not rows):
            return self._empty_report(order)

        # 按本地自然日聚合当日最低价，得到日级价格序列（更稳健、可解释）
        daily: dict[str, int] = {}
        if offers is not None:
            ordered_offers = sorted(offers, key=lambda r: (r.observed_at, r.id))
            latest_at = ordered_offers[-1].observed_at
            latest_checked_at = latest_at
            current = min(
                int(o.price) for o in ordered_offers if o.observed_at == latest_at
            )
            for offer in ordered_offers:
                day_key = utc_to_local(offer.observed_at).date().isoformat()
                price = int(offer.price)
                if day_key not in daily or price < daily[day_key]:
                    daily[day_key] = price
        else:
            latest_row = rows[-1]
            latest_checked_at = latest_row.checked_at
            current = int(latest_row.min_price)
            for row in rows:
                day_key = utc_to_local(row.checked_at).date().isoformat()
                price = int(row.min_price)
                if day_key not in daily or price < daily[day_key]:
                    daily[day_key] = price
        days_sorted = sorted(daily.items())
        prices = [price for _, price in days_sorted]
        history_low = min(min(prices), current)
        history_high = max(max(prices), current)
        history_median = int(round(statistics.median(prices + [current])))

        first_date = days_sorted[0][0]
        from datetime import date as date_cls

        first_day = date_cls.fromisoformat(first_date)
        points: list[tuple[float, float]] = [
            (float((date_cls.fromisoformat(day) - first_day).days), float(price))
            for day, price in days_sorted
        ]
        intercept, slope = _linear_fit(points)
        last_x = points[-1][0]
        slope_pct = (slope / history_median * 100.0) if history_median else 0.0
        if slope_pct <= -1.0:
            direction = "down"
        elif slope_pct >= 1.0:
            direction = "up"
        else:
            direction = "flat"

        # 价格分位分（越低越好）
        if history_high > history_low:
            price_score = _clamp(
                (history_high - current) / (history_high - history_low) * 100.0, 0.0, 100.0
            )
        else:
            price_score = 60.0
        # 趋势紧迫度：上涨表示现在买更有利；下跌可再等
        if direction == "up":
            trend_score = 82.0
        elif direction == "down":
            trend_score = 28.0
        else:
            trend_score = 50.0
        # 创新低动量加分
        momentum_score = 100.0 if current <= history_low else 0.0
        buy_score = int(round(_clamp(0.65 * price_score + 0.2 * trend_score + 0.15 * momentum_score, 0, 100)))
        buy_score = int(_clamp(buy_score, 1, 99))  # 避免极端 0/100 的过度确定感
        if buy_score >= 70:
            recommendation, label = "buy_now", "可考虑尽早锁定"
        elif buy_score >= 45:
            recommendation, label = "watch", "继续观察，保持预算提醒"
        else:
            recommendation, label = "wait", "可再等降价或放宽日期/时段"

        span_days = len(days_sorted)
        if sample_count >= 10 and span_days >= 3:
            confidence = "high"
        elif sample_count >= 4 and span_days >= 2:
            confidence = "medium"
        else:
            confidence = "low"
        # 样本充分性按自然日跨度判定（至少 3 个不同自然日），避免同一天多条报价被当成趋势样本
        sufficient = span_days >= 3

        # 未来 5 天线性外推（封顶在历史区间合理范围内，仅作趋势参考）
        forecast_days: list[dict] = []
        last_day = date_cls.fromisoformat(days_sorted[-1][0])
        for offset in range(1, 6):
            predicted = intercept + slope * (last_x + offset)
            if history_high > history_low:
                predicted = _clamp(predicted, history_low * 0.9, history_high * 1.1)
            predicted = max(0.0, predicted)
            forecast_days.append(
                {
                    "date": (last_day + timedelta(days=offset)).isoformat(),
                    "predicted_price": int(round(predicted)),
                }
            )

        # 滚动一步回测：给用户/评委可验证的历史误差参考
        backtest = _walk_forward_backtest(points)

        # 概率校准：逻辑映射 + 用回测方向准确率向 0.5 收缩，避免样本少时过度自信
        raw_probability = _sigmoid((buy_score - 50.0) / 12.0)
        accuracy = backtest.get("direction_accuracy")
        shrink = float(accuracy) if accuracy is not None else 0.5
        probability_buy = round(_clamp(0.5 + (raw_probability - 0.5) * shrink, 0.05, 0.95), 3)
        if probability_buy >= 0.65:
            probability_label = "偏高"
        elif probability_buy >= 0.45:
            probability_label = "中等"
        else:
            probability_label = "偏低"
        calibration = {
            "method": "score_sigmoid_backtest_shrink",
            "probability_buy": probability_buy,
            "probability_percent": int(round(probability_buy * 100)),
            "probability_label": probability_label,
            "direction_accuracy": accuracy,
            "brier_score": backtest.get("brier_score"),
            "bins": backtest.get("calibration_bins") or [],
            "note": "概率为基于买入评分 sigmoid 映射并按历史回测方向准确率收缩的启发式参考值，不是标准 Platt 校准或价格保证；样本越少越向中性收缩",
        }

        vs_low = current - history_low
        factors = [
            {
                "key": "price_position",
                "label": "历史价格位置",
                "value": f"¥{current} / 区间 ¥{history_low}–¥{history_high}",
                "impact": round(price_score, 1),
                "detail": "越接近历史低位，价格分位分越高",
            },
            {
                "key": "trend",
                "label": "近期趋势",
                "value": {"up": "上行", "down": "下行", "flat": "平稳"}[direction]
                + f"（约 {slope_pct:+.1f}%/日）",
                "impact": round(trend_score, 1),
                "detail": "上行趋势提升现在锁定的紧迫度；下行趋势可继续等待",
            },
            {
                "key": "momentum",
                "label": "是否创新低",
                "value": "已追平/低于历史最低" if vs_low <= 0 else f"高于历史最低 ¥{vs_low}",
                "impact": momentum_score,
                "detail": "创新低时给出动量加分",
            },
            {
                "key": "sample",
                "label": "样本置信度",
                "value": f"{sample_count} 条报价 / {span_days} 天",
                "impact": {"high": 100, "medium": 60, "low": 30}[confidence],
                "detail": "样本越多、跨度越长，参考价值越高",
            },
        ]
        facts = {
            "current_price": current,
            "history_low": history_low,
            "history_high": history_high,
            "history_median": history_median,
            "buy_score": buy_score,
            "recommendation": recommendation,
            "direction": direction,
        }
        narrative = self._local.narrate_forecast(facts)
        if not sufficient:
            narrative = "历史报价样本较少，" + narrative
        return {
            "order_id": order.id,
            "route": route,
            "price_basis": self._price_basis,
            "enabled": self._enabled,
            "sufficient_data": sufficient,
            "sample_count": sample_count,
            "days_span": span_days,
            "history_days": self._history_days,
            "current_price": current,
            "latest_checked_at_local": utc_to_local(latest_checked_at).strftime("%m-%d %H:%M"),
            "history_low": history_low,
            "history_high": history_high,
            "history_median": history_median,
            "deal_score": int(round(price_score)),
            "buy_score": buy_score,
            "probability_buy": probability_buy,
            "probability_percent": calibration["probability_percent"],
            "probability_label": probability_label,
            "calibration": calibration,
            "recommendation": recommendation,
            "recommendation_label": label,
            "confidence": confidence,
            "trend": {
                "direction": direction,
                "slope_per_day": round(slope, 2),
                "change_pct": round(slope_pct, 2),
            },
            "forecast_next_days": forecast_days,
            "backtest": backtest,
            "factors": factors,
            "narrative": narrative,
            "disclaimer": DISCLAIMER,
            "model": "local-linear-calibrated-v2",
            "source": "local_model",
        }


__all__ = ["PriceForecastService", "PriceForecastError", "DISCLAIMER"]
