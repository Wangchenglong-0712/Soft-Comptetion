"""委托单 REST 路由：解析 / 创建 / 列表 / 生效 / 终止 / 回执 / 日历。

权限：管理员口令可跨用户操作；普通用户须凭 X-User-Id + X-User-Secret 访问自己的委托单。
"""

from __future__ import annotations

import base64 as _b64
import binascii as _binascii
import logging
import re
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select

from app.api.deps import (
    AuthContext,
    enforce_ai_quota,
    enforce_rate_limit,
    get_auth,
    get_runtime,
    load_owned_order,
    require_admin_or_scoped,
    trigger_trip_reminder,
)
from app.api.serialize import order_out, receipt_out
from app.engines.executor import ExecutionError
from app.engines.order_parser import ParsedOrderSpec
from app.enums import OrderCategory, OrderStatus, ReceiptAction
from app.models import AIInvocation, DelegationOrder, Receipt, ReceiptAuditChain
from app.runtime import Runtime
from app.services.calendar import build_order_ics
from app.services.itinerary import collect_bookings, order_has_booked_trip
from app.services.clock import now_utc, shanghai_now
from app.services.fare_probe_agent import FareProbeError
from app.services.explain_service import DecisionExplainError
from app.services.payment_proof_ai import PaymentProofError
from app.services.live_mode import is_demo_user_id
from app.services.order_diagnostics import build_order_diagnostics
from app.services.order_service import DuplicateActiveOrderError, OrderEditError
from app.services.order_validation import validate_flight_conditions
from app.services.trip_alternatives import AlternativesError
from app.services.trip_legs import passenger_seats_from_conditions
from app.services.price_forecast import PriceForecastError
from app.services.price_trend import build_price_trend
from app.services.trip_planning import TripPlanningError
from app.services.wait_insight import WaitInsightError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/orders", tags=["orders"])

_MAX_TEXT_LENGTH = 500


class ParseRequest(BaseModel):
    text: str = Field(min_length=1, max_length=_MAX_TEXT_LENGTH)


_ALLOWED_UPDATE_PATCH_KEYS = {
    "budget_max", "quantity", "valid_until", "date", "date_start", "date_end",
    "time_pref", "direct_only", "cabin", "airline", "flight_no", "route",
    "back_date", "back_route", "round_trip", "arrive_before", "max_duration_hours",
    "quiet_start", "quiet_end", "notify_external",
    "back_date_start", "back_date_end", "legs", "min_checked_baggage_kg",
    "refundable", "changeable", "adults", "children", "infants", "budget_scope",
    "priority", "fare_tier",
}


class UpdateRequest(BaseModel):
    """改单入参：一句话 text（经解析器）或等待洞察建议的结构化 patch（二选一/可同传）。"""

    text: str | None = Field(default=None, max_length=300)
    patch: dict | None = None

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("text 不能为空")
        return value

    @field_validator("patch")
    @classmethod
    def _patch_bounds(cls, value: dict | None) -> dict | None:
        if value is None:
            return None
        if not value or len(value) > 15:
            raise ValueError("patch 不能为空且字段数不超过 15")
        unknown = set(value) - _ALLOWED_UPDATE_PATCH_KEYS
        if unknown:
            raise ValueError(f"patch 含不支持的字段: {', '.join(sorted(unknown))}")
        for key, item in value.items():
            if isinstance(item, str) and len(item) > 200:
                raise ValueError(f"patch 字段过长: {key}")
        return value

    @model_validator(mode="after")
    def _need_text_or_patch(self) -> "UpdateRequest":
        if not self.text and self.patch is None:
            raise ValueError("需要提供 text 或 patch")
        return self


class CreateOrderRequest(ParsedOrderSpec):
    """创建委托单入参：在解析产物基础上做边界校验（数量/预算/文本长度/有效期）。"""

    user_id: str = Field(default="u_demo", min_length=1, max_length=64)
    target: str = Field(min_length=1, max_length=200)
    conditions: dict[str, Any] = Field(default_factory=dict, max_length=30)
    quantity: int | None = Field(default=None, ge=1, le=99)
    budget_max: int | None = Field(default=None, ge=1, le=10_000_000)
    alternatives: list[str] = Field(default_factory=list, max_length=10)
    raw_text: str = Field(default="", max_length=_MAX_TEXT_LENGTH)
    valid_until: datetime | None = None
    # AI 分级授权：advise=只提醒/建议（默认）；assist=允许 AI 自动完成可逆小事
    ai_autonomy: str = Field(default="advise", pattern="^(advise|assist)$")

    @field_validator("target")
    @classmethod
    def _target_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("目标不能为空")
        return value

    @field_validator("conditions")
    @classmethod
    def _condition_bounds(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key, item in value.items():
            if len(str(key)) > 40 or len(str(item)) > 2000:
                raise ValueError("conditions 的键或值过长")
        return value

    @model_validator(mode="after")
    def _flight_conditions(self) -> "CreateOrderRequest":
        if self.category is OrderCategory.FLIGHT:
            self.conditions = validate_flight_conditions(
                self.conditions or {}, today=shanghai_now().date()
            )
            seats = passenger_seats_from_conditions(self.conditions)
            if seats is not None:
                self.quantity = seats  # 占座数 = 成人 + 儿童（婴儿不占座）
        return self

    @field_validator("valid_until")
    @classmethod
    def _normalize_valid_until(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        if value <= now_utc():
            raise ValueError("有效期必须晚于当前时间")
        return value


@router.post("/parse")
def parse_order(
    body: ParseRequest,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """一句话 → 结构化委托单（含缺信息追问），预览用，不落库。

    普通用户必须携带用户凭证并遵守每日云端 AI 配额与“仅本地 AI”策略；
    管理员口令视为受信调试入口（不占用某个用户配额）。
    """
    if auth.is_admin:
        user_id: str | None = None
        allow_cloud = True
    else:
        if not auth.authenticated or not auth.user_id:
            raise HTTPException(
                status_code=401,
                detail="需要用户凭证（X-User-Id / X-User-Secret）或管理员口令",
            )
        user_id = auth.user_id
        enforce_ai_quota(rt, user_id, request)
        allow_cloud = rt.ai_policy.cloud_allowed(user_id)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    spec = rt.parser.parse(body.text, allow_cloud=allow_cloud)
    return {"spec": spec.model_dump(mode="json")}


@router.post("")
def create_order(
    body: CreateOrderRequest,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """委托单落库（草稿状态）；普通用户只能为自己创建。"""
    if not auth.is_admin:
        if not auth.authenticated:
            raise HTTPException(
                status_code=401,
                detail="需要用户凭证（X-User-Id / X-User-Secret）或管理员口令",
            )
        if auth.user_id != body.user_id:
            raise HTTPException(status_code=403, detail="只能为自己创建委托")
    # 服务端强制真实模式隔离（T-01）：普通用户创建的机票委托只接受真实数据源事件，
    # 不依赖前端自觉写入 live_only；管理员/演示沙箱身份（demo_*）保持原语义。
    if (
        not auth.is_admin
        and body.category is OrderCategory.FLIGHT
        and not is_demo_user_id(auth.user_id)
    ):
        body.conditions = {**(body.conditions or {}), "live_only": "true"}
    try:
        order = rt.order_service.create_from_spec(
            body, user_id=body.user_id, ai_autonomy=body.ai_autonomy
        )
    except DuplicateActiveOrderError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"order": order_out(order)}


class AutonomyRequest(BaseModel):
    ai_autonomy: str = Field(pattern="^(advise|assist)$")


@router.patch("/{order_id}/autonomy")
def update_order_autonomy(
    order_id: int,
    body: AutonomyRequest,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """调整委托的 AI 分级授权（只提醒 / 助手代办可逆小事）；不改变委托状态。"""
    load_owned_order(rt, order_id, auth)
    with rt.session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        if order is None:
            raise HTTPException(status_code=404, detail=f"委托单不存在: #{order_id}")
        order.ai_autonomy = body.ai_autonomy
        session.flush()
        session.refresh(order)
        session.expunge(order)
    rt.ws_notifier.push_order_update(order)
    return {"order": order_out(order)}


@router.get("")
def list_orders(
    user_id: str | None = None,
    status: str | None = Query(default=None),
    category: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """列表按角色：带 user_id + 用户凭证 = 只看自己的委托；管理员 = 看全部。

    管理员端支持 status / category 过滤与 limit / offset 分页；不传 limit 时保持旧契约返回全部。
    """
    require_admin_or_scoped(rt, user_id, auth)
    filters = []
    if user_id:
        filters.append(DelegationOrder.user_id == user_id)
    if status:
        try:
            filters.append(DelegationOrder.status == OrderStatus(status))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"不支持的委托状态: {status}") from exc
    if category:
        try:
            filters.append(DelegationOrder.category == OrderCategory(category))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"不支持的委托类别: {category}") from exc
    with rt.session_factory() as session:
        total = int(
            session.scalar(
                select(func.count()).select_from(DelegationOrder).where(*filters)
            )
            or 0
        )
        stmt = (
            select(DelegationOrder)
            .where(*filters)
            .order_by(DelegationOrder.id.desc())
            .offset(offset)
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        orders = session.scalars(stmt).all()
        return {
            "orders": [order_out(order) for order in orders],
            "total": total,
            "limit": limit,
            "offset": offset,
        }


@router.get("/{order_id}")
def get_order(
    order_id: int, auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    order = load_owned_order(rt, order_id, auth)
    return {"order": order_out(order)}


@router.post("/{order_id}/activate")
def activate_order(
    order_id: int, auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    load_owned_order(rt, order_id, auth)
    try:
        order = rt.order_service.activate(order_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # 新激活的真实机票委托立即触发一次定向查价（后台执行，结果通过 WS refresh_result 推送）
    refresh_info = None
    if order.category is OrderCategory.FLIGHT and rt.real_flight_poller is not None:
        refresh_fn = getattr(rt.real_flight_poller, "refresh_order", None)
        if callable(refresh_fn):
            try:
                refresh_info = refresh_fn(order.id, wait_timeout=0.0)
            except Exception:  # noqa: BLE001  # 首次查价触发失败不影响激活本身
                logger.warning("激活后触发首次查价失败: order=%s", order.id, exc_info=True)
    return {"order": order_out(order), "refresh": refresh_info}


@router.post("/{order_id}/cancel")
def cancel_order(
    order_id: int, auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    load_owned_order(rt, order_id, auth)
    try:
        order = rt.order_service.cancel(order_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:  # 状态机非法迁移（如已成交）
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"order": order_out(order)}


@router.post("/{order_id}/update")
def update_order(
    order_id: int,
    body: UpdateRequest,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """一句话改委托：“预算改成 700 / 改到后天出发 / 只要直飞”（原地更新，不取消重建）。

    也支持等待洞察建议的结构化 patch（用户在前端确认后调用；仍走 OrderService.update_order）。
    """
    order = load_owned_order(rt, order_id, auth)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    if body.patch is not None:
        patch = rt.parser._normalize_patch(body.patch)
        if not patch:
            raise HTTPException(status_code=422, detail="patch 没有可应用的修改")
        if body.text:
            # 等待洞察建议：带建议文案 + 结构化 patch（用户已在前端确认）
            text = body.text
            reply = "已按等待洞察建议更新委托"
            parse_mode = "insight"
        else:
            # 用户端结构化改单：直接提交前端表单改动项，不经大模型
            text = "结构化改单"
            reply = "已按所选条件更新委托"
            parse_mode = "structured"
    else:
        enforce_ai_quota(rt, order.user_id, request)
        ctx = {
            "target": order.target,
            "category": order.category.value,
            "conditions": order.conditions or {},
            "quantity": order.quantity,
            "budget_max": order.budget_max,
        }
        parsed = rt.parser.parse_update(
            body.text or "",
            ctx,
            allow_cloud=rt.ai_policy.cloud_allowed(order.user_id),
        )
        if not parsed.patch:
            raise HTTPException(status_code=422, detail=parsed.reply or "没听出要改什么，换个说法试试")
        patch = parsed.patch
        text = body.text or ""
        reply = parsed.reply
        parse_mode = parsed.parse_mode
    try:
        order, changes = rt.order_service.update_order(
            order_id, patch, text=text, parse_mode=parse_mode
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OrderEditError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    rt.ws_notifier.push_order_update(order)
    return {"order": order_out(order), "changes": changes, "reply": reply}


class PaymentConfirmRequest(BaseModel):
    """真实机票：用户到飞猪官方页面付款后回填订单号与实付金额（均可选，写入可核验支付回执）。"""

    order_no: str | None = Field(default=None, max_length=64)
    paid_amount: int | None = Field(default=None, ge=1, le=10_000_000)
    # 可选：付款截图 AI 核验 invocation id（由 /payment/proof-analyze 返回；服务端校验归属）
    proof_invocation_id: int | None = Field(default=None, ge=1)

    @field_validator("order_no")
    @classmethod
    def _clean_order_no(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if cleaned and not re.match(r"^[A-Za-z0-9-]{6,32}$", cleaned):
            raise ValueError("订单号需为 6–32 位字母/数字/短横线（以飞猪官方页面为准）")
        return cleaned or None


_PROOF_IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"}


class PaymentProofAnalyzeRequest(BaseModel):
    """付款截图 AI 核验：上传截图 → 只提取字段并核对，不改变委托状态、不自动确认付款。"""

    image_base64: str = Field(min_length=1, max_length=6_000_000)
    image_media_type: str = Field(default="image/png", max_length=40)


@router.post("/{order_id}/payment/proof-analyze")
def analyze_payment_proof(
    order_id: int,
    body: PaymentProofAnalyzeRequest,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """多模态 AI 付款凭证核验（预览）：从截图提取订单号/金额并与锁价核对，用户确认后才写回执。"""
    order = load_owned_order(rt, order_id, auth)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    image_b64 = body.image_base64.strip()
    media_type = body.image_media_type.strip().lower()
    if media_type not in _PROOF_IMAGE_TYPES:
        raise HTTPException(status_code=422, detail="仅支持 PNG/JPEG/WEBP/GIF 图片")
    if image_b64.startswith("data:") and "," in image_b64:
        header, image_b64 = image_b64.split(",", 1)
        if "image/" in header:
            media_type = header.split(";", 1)[0].replace("data:", "").strip().lower()
        if media_type not in _PROOF_IMAGE_TYPES:
            raise HTTPException(status_code=422, detail="仅支持 PNG/JPEG/WEBP/GIF 图片")
    try:
        decoded = _b64.b64decode(image_b64, validate=True)
    except (_binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=422, detail="图片 base64 格式不正确") from exc
    if len(decoded) > rt.settings.ai_max_image_bytes:
        raise HTTPException(status_code=413, detail="图片过大，请压缩后再试")
    enforce_ai_quota(rt, order.user_id, request)
    try:
        result = rt.payment_proof.analyze(
            order_id=order.id,
            image_b64=image_b64,
            media_type=media_type,
            user_id=order.user_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PaymentProofError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return result


@router.post("/{order_id}/refresh")
def refresh_order_price(
    order_id: int,
    request: Request,
    response: Response,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """用户主动触发一次定向真实查价（只查本单，去抖/合并/等待上限，超时后台继续并 WS 推送）。"""
    order = load_owned_order(rt, order_id, auth)
    if order.category is not OrderCategory.FLIGHT:
        raise HTTPException(status_code=409, detail="仅机票委托支持查询真实价格")
    if rt.real_flight_poller is None:
        raise HTTPException(
            status_code=409,
            detail="真实巡检未启用：请在 backend/.env 设置 REAL_FLIGHT_ENABLED=true 并重启服务",
        )
    enforce_rate_limit(
        request, rt, "real_poll", limit=rt.settings.real_poll_rate_limit_per_minute
    )
    refresh_order = getattr(rt.real_flight_poller, "refresh_order", None)
    targeted = refresh_order is not None
    if targeted:
        stats = refresh_order(
            order.id,
            wait_timeout=rt.settings.refresh_wait_seconds,
            debounce_seconds=rt.settings.refresh_debounce_seconds,
        )
    else:
        force_poll = getattr(rt.real_flight_poller, "force_poll", None)
        stats = force_poll() if force_poll is not None else rt.real_flight_poller.poll_once()
    pending = bool(stats.get("pending"))
    if pending:
        response.status_code = 202
    return {
        "stats": stats,
        "source_health": rt.source_health.status(),
        "targeted": targeted,
        "pending": pending,
    }


@router.post("/{order_id}/payment/confirm")
def payment_confirm(
    order_id: int,
    body: PaymentConfirmRequest | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """用户点「我已付款」：待付款 → 已订好（部分锁价则继续蹲剩余）；可回填订单号/实付金额。

    返回结构化 `payment_receipt`（含格式与金额一致性校验结果、回执 id 与链哈希），供用户核验。
    """
    order = load_owned_order(rt, order_id, auth)
    ai_verification = None
    proof_invocation_id = body.proof_invocation_id if body is not None else None
    if proof_invocation_id is not None:
        with rt.session_factory() as session:
            inv = session.get(AIInvocation, proof_invocation_id)
            if (
                inv is None
                or inv.purpose != "payment_proof_verify"
                or inv.order_id != order_id
                or inv.user_id != order.user_id
            ):
                raise HTTPException(
                    status_code=422,
                    detail="付款凭证 AI 核验记录不存在或不属于该委托，请重新上传截图核验",
                )
            inv_detail = dict(inv.detail or {})
            stored_fields = dict(inv_detail.get("fields") or {})
            external_order_no = body.order_no if body is not None else None
            paid_amount = body.paid_amount if body is not None else None
            matched = True
            stored_no = stored_fields.get("order_no")
            if external_order_no and stored_no and str(stored_no).upper() != str(external_order_no).upper():
                matched = False
            stored_amount = stored_fields.get("paid_amount")
            if paid_amount is not None and stored_amount is not None and int(stored_amount) != int(paid_amount):
                matched = False
            ai_verification = {
                "invocation_id": inv.id,
                "provider": inv.provider,
                "model": inv.model,
                "mode": inv.mode,
                "verified": bool(inv_detail.get("verified")),
                "checks": inv_detail.get("checks") or {},
                "fields": stored_fields,
                "matched_submission": matched,
                "note": "AI 仅从截图提取并核对字段，最终以飞猪官方订单页为准；AI 不代付",
            }
    try:
        order, done = rt.executor.confirm_payment(
            order_id,
            external_order_no=body.order_no if body is not None else None,
            paid_amount=body.paid_amount if body is not None else None,
            ai_verification=ai_verification,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ExecutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if proof_invocation_id is not None:
        rt.ai_audit.mark_adopted(proof_invocation_id)
    rt.ws_notifier.push_order_update(order)
    trigger_trip_reminder(rt, order)
    try:
        rt.ai_watch.on_payment_confirmed(order.id)
    except Exception:  # noqa: BLE001  # AI 可逆小代办失败不影响付款确认主链路
        logger.exception("付款确认后的 AI 可逆小代办异常（忽略）: order=%s", order.id)
    payment_receipt = None
    with rt.session_factory() as session:
        receipt = session.scalars(
            select(Receipt)
            .where(
                Receipt.order_id == order_id,
                Receipt.action == ReceiptAction.PAYMENT_CONFIRMED,
            )
            .order_by(Receipt.id.desc())
            .limit(1)
        ).first()
        if receipt is not None:
            chain_row = session.scalars(
                select(ReceiptAuditChain)
                .where(ReceiptAuditChain.receipt_id == receipt.id)
                .limit(1)
            ).first()
            payment_receipt = {
                "receipt_id": receipt.id,
                "action": receipt.action.value,
                "detail": receipt.detail or {},
                "proof": (receipt.detail or {}).get("payment_proof"),
                "chain_hash": chain_row.hash if chain_row is not None else None,
                "chain_signature": chain_row.signature if chain_row is not None else None,
            }
    return {"order": order_out(order), "done": done, "payment_receipt": payment_receipt}


@router.post("/{order_id}/payment/abandon")
def payment_abandon(
    order_id: int, auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    """用户点「没付，继续盯」：待付款 → 回蹲守继续盯。"""
    load_owned_order(rt, order_id, auth)
    try:
        order = rt.executor.abandon_payment(order_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ExecutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    rt.ws_notifier.push_order_update(order)
    return {"order": order_out(order)}


@router.get("/{order_id}/receipts")
def order_receipts(
    order_id: int, auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    load_owned_order(rt, order_id, auth)
    with rt.session_factory() as session:
        if session.get(DelegationOrder, order_id) is None:
            raise HTTPException(status_code=404, detail=f"委托单不存在: #{order_id}")
        receipts = session.scalars(
            select(Receipt)
            .where(Receipt.order_id == order_id)
            .order_by(Receipt.id.asc())
        ).all()
        return {"receipts": [receipt_out(r) for r in receipts]}


@router.get("/{order_id}/receipts/verify")
def verify_order_receipts(
    order_id: int, auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    """核验单张委托单的回执审计链：返回 valid / broken_at / checked_count。"""
    load_owned_order(rt, order_id, auth)
    try:
        return rt.audit_chain.verify_order(order_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{order_id}/insights")
def order_insights(
    order_id: int,
    days: int | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """等待体检 / What-if：本地历史估算（只读建议，不自动改单）。"""
    load_owned_order(rt, order_id, auth)
    try:
        return rt.wait_insight.build_report(order_id, trigger="manual", days=days, persist=True)
    except WaitInsightError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{order_id}/diagnostics")
def order_diagnostics(
    order_id: int,
    limit: int = Query(default=20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """未命中诊断：最近巡检轮次看到的报价数、偏好过滤原因与预算漏斗（只读）。"""
    load_owned_order(rt, order_id, auth)
    return build_order_diagnostics(rt.session_factory, order_id, limit=limit)


@router.get("/{order_id}/alternatives")
def order_alternatives(
    order_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """往返/日期组合 Pareto 备选与邻近日期价差（基于本地历史报价估算，不自动下单）。"""
    load_owned_order(rt, order_id, auth)
    try:
        return {"alternatives": rt.alternatives.build(order_id)}
    except AlternativesError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{order_id}/price-trend")
def order_price_trend(
    order_id: int,
    days: int = 7,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """机票委托单近 N 天巡检价格走势（同航线、同日期集合；无记录返回空序列）。"""
    order = load_owned_order(rt, order_id, auth)
    days = max(1, min(days, 30))
    with rt.session_factory() as session:
        basis = "final" if rt.settings.flight_fare_include_fees else "ticket"
        trend = build_price_trend(session, order, days=days, price_basis=basis)
    return {"trend": trend}


@router.get("/{order_id}/calendar.ics")
def order_calendar(
    order_id: int, auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> Response:
    """已成交委托单一键导出日历（.ics）。"""
    load_owned_order(rt, order_id, auth)
    with rt.session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        if order is None:
            raise HTTPException(status_code=404, detail=f"委托单不存在: #{order_id}")
        bookings = collect_bookings(session, order)
        if not (order.status is OrderStatus.EXECUTED or bookings):
            raise HTTPException(status_code=409, detail="仅已成交（或往返已付款程）委托单提供日历导出")
        # 真实链接单在官方付款后可能只留 PAYMENT_CONFIRMED（含用户回填的飞猪订单号）；
        # 一并传给日历生成器，让真实订单号也能进入 .ics。
        receipts = session.scalars(
            select(Receipt).where(Receipt.order_id == order_id).order_by(Receipt.id.asc())
        ).all()
        ics_text = build_order_ics(order, receipts, bookings=bookings)

    return Response(
        content=ics_text,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="wingwatch-order-{order_id}.ics"'
        },
    )


@router.get("/{order_id}/forecast")
def order_price_forecast(
    order_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """AI 价格预测 / 最佳蹲守时机评分（本地统计学习，只读建议）。"""
    load_owned_order(rt, order_id, auth)
    try:
        report = rt.forecast.build_forecast(order_id)
    except PriceForecastError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    order = load_owned_order(rt, order_id, auth)
    user_id = order.user_id if auth.is_admin else (auth.user_id or order.user_id)
    rt.ai_audit.record(
        purpose="price_forecast",
        provider="local",
        model=report.get("model") or "local-linear-v1",
        mode="local",
        status="ok",
        user_id=user_id,
        order_id=order_id,
        input_summary=f"订单 #{order_id} {report.get('route')}",
        output_summary=f"{report.get('recommendation_label')} · 评分 {report.get('buy_score')}",
        checks_passed=bool(report.get("sufficient_data")),
        detail={
            "recommendation": report.get("recommendation"),
            "buy_score": report.get("buy_score"),
            "sample_count": report.get("sample_count"),
        },
    )
    return {"forecast": report}


@router.get("/{order_id}/explain")
def order_decision_explain(
    order_id: int,
    request: Request,
    card_id: int | None = Query(default=None, ge=1),
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """AI 决策解释：结合预测校准、等待体检、决策卡与偏好事实，给出买/等/确认依据与风险。"""
    order = load_owned_order(rt, order_id, auth)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    enforce_ai_quota(rt, order.user_id, request)
    try:
        result = rt.explain.explain(order_id, card_id=card_id, user_id=order.user_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DecisionExplainError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"explain": result}


@router.post("/{order_id}/fare-probe")
def probe_order_fare(
    order_id: int,
    request: Request,
    refresh: bool = False,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """AI 模拟下单核价（只读）：打开官方下单页观察费用，登录/验证码不绕过。"""
    order = load_owned_order(rt, order_id, auth)
    enforce_rate_limit(
        request, rt, "fare_probe", limit=rt.settings.fare_probe_rate_limit_per_minute
    )
    enforce_ai_quota(rt, order.user_id, request)
    try:
        probe = rt.fare_probe.probe_order(
            order_id,
            user_id=order.user_id,
            use_cache=not refresh,
            force_refresh=refresh,
        )
    except FareProbeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"probe": probe}


class TripPlanRequest(BaseModel):
    """AI 行程规划入参：可选文字备注与截图（base64，≤2MB 解码后）。"""

    notes: str = Field(default="", max_length=500)
    image_base64: str | None = Field(default=None, max_length=6_000_000)
    image_media_type: str = Field(default="image/png", max_length=40)


@router.post("/{order_id}/trip-plan")
def create_trip_plan(
    order_id: int,
    request: Request,
    body: TripPlanRequest | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """多模态 AI 行程规划：订单事实 + 天气 + 地图距离 + 可选截图/备注。"""
    order = load_owned_order(rt, order_id, auth)
    enforce_ai_quota(rt, order.user_id, request)
    body = body or TripPlanRequest()
    image_b64 = body.image_base64.strip() if body.image_base64 else None
    media_type = body.image_media_type.strip().lower()
    if image_b64:
        if media_type not in ("image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"):
            raise HTTPException(status_code=422, detail="仅支持 PNG/JPEG/WEBP/GIF 图片")
        if image_b64.startswith("data:") and "," in image_b64:
            header, image_b64 = image_b64.split(",", 1)
            if "image/" in header:
                media_type = header.split(";", 1)[0].replace("data:", "").strip().lower()
        try:
            decoded = _b64.b64decode(image_b64, validate=True)
        except (_binascii.Error, ValueError) as exc:
            raise HTTPException(status_code=422, detail="图片 base64 格式不正确") from exc
        if len(decoded) > rt.settings.ai_max_image_bytes:
            raise HTTPException(status_code=413, detail="图片过大，请压缩后再试")
    try:
        plan = rt.trip_planning.build_plan(
            order_id, notes=body.notes, image_b64=image_b64, image_media_type=media_type
        )
    except TripPlanningError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"trip_plan": plan}


@router.get("/{order_id}/trip-plan")
def get_trip_plan(
    order_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    load_owned_order(rt, order_id, auth)
    return {"trip_plan": rt.trip_planning.latest_plan(order_id)}
