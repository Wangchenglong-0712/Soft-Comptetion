"""本地长期记忆检索（零新依赖、零网络、按用户隔离）：检索本人历史委托/回执/决策/行程/会话。

设计：
- 不新增数据库表：按需从本人已有数据动态构建文档，避免索引与源数据不一致；
- 使用纯 Python 的分词 + IDF 加权 + 短语命中加权（字符 unigram/bigram + 英文数字词），
  适合中文短查询（如「上次福州飞成都多少钱」「哪次最便宜」）；
- 所有查询强制按 user_id 过滤，绝不跨用户；不调用云端模型，符合数据主权要求；
- 用户删除数据后，检索结果随之清空（因为只读已有表）。
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import sessionmaker

from app.models import (
    AgentRun,
    AgentSession,
    DecisionCard,
    DelegationOrder,
    Receipt,
    TripPlan,
)
from app.services.clock import utc_to_local

logger = logging.getLogger(__name__)

_ACTION_LABELS = {
    "created": "创建委托",
    "activated": "开始盯守",
    "matched": "命中条件",
    "notified": "推送决策卡",
    "confirmed": "确认购买",
    "price_locked": "锁定意向价",
    "payment_confirmed": "确认付款",
    "payment_abandoned": "没付款继续蹲",
    "executed": "官方渠道成交",
    "updated": "条件更新",
    "rejected": "不要了",
    "expired": "到期结束",
    "blocked": "规则拦截",
    "cancelled": "取消委托",
    "execution_failed": "下单失败",
    "card_expired": "决策卡超时",
    "payment_change_notice": "待付款变化",
    "payment_expiring": "待付款催办",
    "trip_reminder": "出行提醒",
    "data_deleted": "数据删除",
}

_STATUS_LABELS = {
    "draft": "草稿",
    "watching": "蹲守中",
    "triggered": "待确认",
    "executing": "执行中",
    "awaiting_payment": "待付款",
    "executed": "已成交",
    "cancelled": "已取消",
    "expired": "已过期",
}

_PUNCT_RE = re.compile(r"[\s，。！？、；：,.!?;:()（）【】\[\]\"'“”‘’]+")


def tokenize(text: str) -> list[str]:
    """中文友好的零依赖分词：英文/数字整词 + 中文字符 unigram 与 bigram。"""
    clean = _PUNCT_RE.sub(" ", str(text or "").lower()).strip()
    if not clean:
        return []
    tokens: list[str] = []
    for chunk in clean.split(" "):
        if not chunk:
            continue
        # 连续英文/数字作为整词，同时保留单字符便于模糊匹配（如 FLIGGY20261222 / 1920）
        for word in re.findall(r"[a-z0-9]+", chunk):
            tokens.append(word)
            if len(word) > 3:
                tokens.append(word[:3])
        cjk = re.sub(r"[a-z0-9]+", " ", chunk)
        cjk_chars = [ch for ch in cjk if not ch.isspace()]
        tokens.extend(cjk_chars)
        for idx in range(len(cjk_chars) - 1):
            tokens.append(cjk_chars[idx] + cjk_chars[idx + 1])
    return [t for t in tokens if t]


def _compact_text(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _quote(value) -> str:
    return " ".join(str(value or "").split())


class HistoryMemoryService:
    def __init__(self, session_factory: sessionmaker, *, max_docs: int = 400) -> None:
        self._session_factory = session_factory
        self._max_docs = max(50, int(max_docs))

    def _load_docs(self, session, user_id: str) -> list[dict]:
        docs: list[dict] = []
        orders = list(
            session.scalars(
                select(DelegationOrder)
                .where(DelegationOrder.user_id == user_id)
                .order_by(DelegationOrder.id.desc())
                .limit(80)
            ).all()
        )
        order_ids = [order.id for order in orders]
        order_by_id = {order.id: order for order in orders}
        for order in orders:
            cond = order.conditions or {}
            cond_text = _compact_text(
                {
                    key: value
                    for key, value in cond.items()
                    if key
                    in (
                        "route",
                        "date",
                        "date_start",
                        "date_end",
                        "back_date",
                        "time_pref",
                        "direct_only",
                        "cabin",
                        "airline",
                        "flight_no",
                        "round_trip",
                        "live_only",
                    )
                }
            )
            created = utc_to_local(order.created_at).strftime("%Y-%m-%d %H:%M") if order.created_at else ""
            text = _quote(
                f"委托 #{order.id} {order.target} 状态 {_STATUS_LABELS.get(order.status.value, order.status.value)} "
                f"类别 {order.category.value} 条件 {cond_text} 预算 {order.budget_max if order.budget_max is not None else '不限'} "
                f"数量 {order.quantity} 创建 {created}"
            )
            docs.append(
                {
                    "type": "order",
                    "id": order.id,
                    "order_id": order.id,
                    "title": f"委托 #{order.id} {order.target}",
                    "text": text,
                    "status": order.status.value,
                    "created_at_local": created,
                }
            )
        if order_ids:
            receipts = list(
                session.scalars(
                    select(Receipt)
                    .where(Receipt.order_id.in_(order_ids))
                    .order_by(Receipt.id.desc())
                    .limit(200)
                ).all()
            )
            for receipt in receipts:
                action = receipt.action.value
                label = _ACTION_LABELS.get(action, action)
                detail = receipt.detail or {}
                detail_text = _quote(_compact_text(detail))[:320]
                ts = utc_to_local(receipt.created_at).strftime("%Y-%m-%d %H:%M") if receipt.created_at else ""
                order = order_by_id.get(receipt.order_id)
                target = order.target if order is not None else ""
                docs.append(
                    {
                        "type": "receipt",
                        "id": receipt.id,
                        "order_id": receipt.order_id,
                        "title": f"委托 #{receipt.order_id} 回执：{label}",
                        "text": _quote(f"回执 {label} 委托 #{receipt.order_id} {target} 时间 {ts} 详情 {detail_text}"),
                        "created_at_local": ts,
                    }
                )
            cards = list(
                session.scalars(
                    select(DecisionCard)
                    .where(DecisionCard.order_id.in_(order_ids))
                    .order_by(DecisionCard.id.desc())
                    .limit(120)
                ).all()
            )
            for card in cards:
                ts = utc_to_local(card.created_at).strftime("%Y-%m-%d %H:%M") if card.created_at else ""
                reasons = "；".join(str(x) for x in (card.reasons or [])[:5])
                text = _quote(
                    f"决策卡 #{card.id} 委托 #{card.order_id} {order_by_id.get(card.order_id).target if order_by_id.get(card.order_id) else ''} "
                    f"{card.title} 价格 {card.price} 数量 {card.quantity} 状态 {card.status.value} "
                    f"理由 {reasons} 来源 {card.source_note or ''} 天气 {card.weather or ''} 时间 {ts}"
                )
                docs.append(
                    {
                        "type": "card",
                        "id": card.id,
                        "order_id": card.order_id,
                        "title": f"决策卡 #{card.id} {card.title}",
                        "text": text,
                        "created_at_local": ts,
                    }
                )
            plans = list(
                session.scalars(
                    select(TripPlan)
                    .where(or_(TripPlan.user_id == user_id, TripPlan.order_id.in_(order_ids)))
                    .order_by(TripPlan.id.desc())
                    .limit(20)
                ).all()
            )
            for plan in plans:
                payload = plan.payload or {}
                inner = payload.get("plan") or {}
                timeline = "；".join(
                    f"{item.get('time', '')} {item.get('title', '')}"
                    for item in (inner.get("timeline") or [])[:8]
                    if isinstance(item, dict)
                )
                tips = "；".join(str(t) for t in (inner.get("tips") or [])[:5])
                payload_facts = payload.get("facts") or {}
                ts = utc_to_local(plan.created_at).strftime("%Y-%m-%d %H:%M") if plan.created_at else ""
                text = _quote(
                    f"行程规划 委托 #{plan.order_id} {payload_facts.get('route') or ''} "
                    f"{payload_facts.get('date') or ''} 摘要 {inner.get('summary') or ''} "
                    f"时间线 {timeline} 建议 {tips} 备注 {payload_facts.get('notes') or ''} 时间 {ts}"
                )
                docs.append(
                    {
                        "type": "trip_plan",
                        "id": plan.id,
                        "order_id": plan.order_id,
                        "title": f"行程规划：{payload_facts.get('route') or payload.get('order_target') or '行程'}",
                        "text": text,
                        "created_at_local": ts,
                    }
                )
        sessions = list(
            session.scalars(
                select(AgentSession)
                .where(AgentSession.user_id == user_id)
                .order_by(AgentSession.updated_at.desc(), AgentSession.id.desc())
                .limit(10)
            ).all()
        )
        for sess in sessions:
            runs = list(
                session.scalars(
                    select(AgentRun)
                    .where(AgentRun.session_id == sess.session_id)
                    .order_by(AgentRun.id.desc())
                    .limit(8)
                ).all()
            )
            if not runs:
                continue
            lines = []
            for run in reversed(runs):
                lines.append(f"用户：{str(run.input_text or '')[:120]} 助手：{str(run.reply or '')[:200]}")
            ts = utc_to_local(sess.updated_at).strftime("%Y-%m-%d %H:%M") if sess.updated_at else ""
            text = _quote(
                f"AI 会话 {sess.title or ''} 工作流 {sess.workflow} 轮次 {sess.turn_count} 时间 {ts} "
                + " || ".join(lines)
            )
            docs.append(
                {
                    "type": "agent_session",
                    "id": sess.session_id,
                    "order_id": None,
                    "title": f"AI 会话：{sess.title or sess.session_id}",
                    "text": text[:1200],
                    "created_at_local": ts,
                }
            )
        return docs[: self._max_docs]

    def search(self, user_id: str, query: str, *, limit: int = 5) -> dict:
        clean = _quote(query)[:200]
        limit = max(1, min(int(limit or 5), 10))
        if not user_id:
            raise ValueError("user_id 不能为空")
        with self._session_factory() as session:
            docs = self._load_docs(session, user_id)
        if not clean or not docs:
            return {
                "query": clean,
                "results": [],
                "count": 0,
                "searched_docs": len(docs),
                "note": "仅在本地检索你自己的历史数据，不调用云端、不跨用户",
            }
        tokenized_docs = [(doc, tokenize(doc["text"] + " " + doc["title"])) for doc in docs]
        df: dict[str, int] = {}
        for _doc, tokens in tokenized_docs:
            for token in set(tokens):
                df[token] = df.get(token, 0) + 1
        query_tokens = list(dict.fromkeys(tokenize(clean)))
        strong_query = [
            token for token in query_tokens if len(token) >= 2 or token.isascii()
        ]
        active_tokens = strong_query or query_tokens
        query_lower = clean.lower()
        phrase = query_lower if len(query_lower) >= 2 else ""
        scored: list[tuple[float, dict]] = []
        for doc, tokens in tokenized_docs:
            if not tokens:
                continue
            tf: dict[str, int] = {}
            for token in tokens:
                tf[token] = tf.get(token, 0) + 1
            score = 0.0
            for token in active_tokens:
                count = tf.get(token)
                if not count:
                    continue
                idf = math.log((len(docs) + 1) / (df.get(token, 0) + 1)) + 1.0
                score += idf * (min(count, 4) / (1.0 + math.log(1.0 + len(tokens))))
            if phrase and phrase in doc["text"].lower():
                score += 1.5
            # 查询里出现委托编号/#id 时，对应订单及相关记录加权，便于「#3 上次怎么回事」
            if re.search(rf"(?:#|委托\s*#?|订单\s*#?)\s*{re.escape(str(doc.get('order_id') or ''))}(?!\d)", query_lower) and doc.get("order_id"):
                score += 0.8
            if score <= 0:
                continue
            scored.append((score, doc))
        scored.sort(key=lambda item: (-item[0], -int(item[1].get("id") if str(item[1].get("id")).isdigit() else 0)))
        results = []
        for score, doc in scored[:limit]:
            text = doc["text"]
            snippet = text[:180] + ("…" if len(text) > 180 else "")
            lowered = text.lower()
            if phrase and phrase in lowered:
                pos = lowered.find(phrase)
                start = max(0, pos - 60)
                end = min(len(text), pos + len(phrase) + 120)
                snippet = ("…" if start > 0 else "") + text[start:end] + ("…" if end < len(text) else "")
            results.append(
                {
                    "type": doc["type"],
                    "id": doc["id"],
                    "order_id": doc.get("order_id"),
                    "title": doc["title"],
                    "snippet": snippet,
                    "score": round(float(score), 4),
                    "created_at_local": doc.get("created_at_local"),
                }
            )
        return {
            "query": clean,
            "results": results,
            "count": len(results),
            "searched_docs": len(docs),
            "note": "仅在本地检索你自己的历史数据，不调用云端、不跨用户",
        }

    def summary(self, user_id: str) -> dict:
        with self._session_factory() as session:
            docs = self._load_docs(session, user_id)
        counts: dict[str, int] = {}
        for doc in docs:
            counts[doc["type"]] = counts.get(doc["type"], 0) + 1
        return {"user_id": user_id, "doc_count": len(docs), "by_type": counts}

    def status(self) -> dict:
        return {
            "enabled": True,
            "storage": "on_the_fly_local_sqlite",
            "cloud_calls": False,
            "note": "本地长期记忆检索：从本人委托/回执/决策卡/行程/会话动态构建，按关键词与 IDF 加权检索",
        }


__all__ = ["HistoryMemoryService", "tokenize"]
