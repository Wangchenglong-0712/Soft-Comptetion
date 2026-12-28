"""跨应用入口：飞书应用机器人入站回调 + 一次性绑定码 + 对话式委托（P1-7）。

- 绑定：用户在望航用户端生成 6 位一次性绑定码，在飞书机器人发送「绑定 CODE」；
- 对话命令（绑定后）：我的委托 / 帮我蹲 <一句话> / 确认 <单号> / 取消 <单号> / 帮助；
- 回复：配置 FEISHU_APP_ID/FEISHU_APP_SECRET 时调用飞书开放平台回复消息；
  未配置时返回 reply 字段（便于本地联调与零网络测试），不阻塞业务；
- 安全：校验 verification token；绑定码 10 分钟过期、一次性使用；只能操作绑定用户自己的委托。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
from collections import OrderedDict
from datetime import timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.engines.order_parser import ParsedOrderSpec
from app.models import ChannelBindCode, ChannelBinding, DecisionCard, DelegationOrder
from app.services.ai_audit import AIAuditService
from app.services.ai_assistant import AIAssistantService
from app.services.clock import now_utc, shanghai_now
from app.services.order_service import DuplicateActiveOrderError, OrderService
from app.services.order_validation import validate_flight_conditions

logger = logging.getLogger(__name__)

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_RE_BIND = re.compile(r"^(?:绑定|bind)\s*([A-Za-z0-9]{4,12})\s*$", re.IGNORECASE)
_RE_CONFIRM = re.compile(r"^确认\s*#?(\d+)\s*$")
_RE_CANCEL = re.compile(r"^取消\s*#?(\d+)\s*$")


class FeishuError(RuntimeError):
    """飞书开放平台调用失败。"""


def verify_feishu_signature(
    encrypt_key: str, timestamp: str, nonce: str, body: str, signature: str
) -> bool:
    """校验飞书事件回调签名：sha256(timestamp + nonce + encrypt_key + body)。"""
    if not encrypt_key or not timestamp or not nonce or not signature:
        return False
    material = f"{timestamp}{nonce}{encrypt_key}{body}"
    expected = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return hmac.compare_digest(expected, str(signature))


def verify_feishu_timestamp(
    timestamp: str, max_age_seconds: int = 300, *, now: float | None = None
) -> bool:
    """限制事件时间戳窗口，降低重放风险；允许少量时钟偏差。"""
    try:
        ts = float(timestamp)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else float(now)
    return abs(current - ts) <= max(30, int(max_age_seconds))


def decrypt_feishu_event(encrypt_key: str, encrypted_b64: str) -> dict:
    """解密飞书 Encrypt Key 加密事件（AES-256-CBC，key=sha256(encrypt_key)，前 16 字节为 IV）。"""
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives import padding
    except ImportError as exc:  # pragma: no cover - 环境缺少可选加密库时明确报错
        raise ValueError("当前环境缺少 cryptography，无法解密飞书加密事件") from exc
    try:
        encrypted = base64.b64decode(encrypted_b64)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("飞书加密事件不是合法 base64") from exc
    if len(encrypted) < 32:
        raise ValueError("飞书加密事件长度不合法")
    key = hashlib.sha256(encrypt_key.encode("utf-8")).digest()
    iv, ciphertext = encrypted[:16], encrypted[16:]
    try:
        decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        plain = unpadder.update(padded) + unpadder.finalize()
        data = json.loads(plain.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("飞书加密事件解密失败") from exc
    if not isinstance(data, dict):
        raise ValueError("飞书加密事件内容格式不正确")
    return data


class FeishuClient:
    def __init__(self, settings: Settings, http: httpx.Client | None = None) -> None:
        self._settings = settings
        self._http = http or httpx.Client(timeout=settings.feishu_timeout_seconds)
        self._token: str | None = None
        self._token_expires_at = 0.0

    @property
    def configured(self) -> bool:
        return bool(self._settings.feishu_app_id and self._settings.feishu_app_secret)

    def _tenant_token(self) -> str:
        if not self.configured:
            raise FeishuError("未配置 FEISHU_APP_ID / FEISHU_APP_SECRET")
        now = time.monotonic()
        if self._token and now < self._token_expires_at:
            return self._token
        base = self._settings.feishu_api_base_url.rstrip("/")
        try:
            resp = self._http.post(
                f"{base}/open-apis/auth/v3/tenant_access_token/internal",
                json={
                    "app_id": self._settings.feishu_app_id,
                    "app_secret": self._settings.feishu_app_secret,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            if int(data.get("code", -1)) != 0 or not data.get("tenant_access_token"):
                raise FeishuError(f"获取 tenant_access_token 失败: {data.get('msg')}")
        except (httpx.HTTPError, ValueError) as exc:
            raise FeishuError(f"飞书鉴权请求失败: {exc}") from exc
        self._token = str(data["tenant_access_token"])
        self._token_expires_at = now + max(60, int(data.get("expire", 7200)) - 60)
        return self._token

    def reply_text(self, message_id: str, text: str) -> dict:
        """回复用户消息；未配置应用凭证时返回 not_configured（不报错）。"""
        if not self.configured:
            return {"sent": False, "reason": "not_configured"}
        base = self._settings.feishu_api_base_url.rstrip("/")
        try:
            token = self._tenant_token()
            resp = self._http.post(
                f"{base}/open-apis/im/v1/messages/{message_id}/reply",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "msg_type": "text",
                    "content": json.dumps({"text": text}, ensure_ascii=False),
                },
            )
            resp.raise_for_status()
            data = resp.json()
            if int(data.get("code", -1)) != 0:
                raise FeishuError(f"飞书回复失败: {data.get('msg')}")
            return {"sent": True}
        except (httpx.HTTPError, ValueError, FeishuError) as exc:
            logger.warning("飞书回复失败（忽略，返回文本兜底）: %s", exc)
            return {"sent": False, "reason": str(exc)[:160]}

    def send_text(self, open_id: str, text: str) -> dict:
        """主动向已绑定的飞书用户发文本消息（用于决策卡/出行提醒私聊推送）。"""
        return self._send_message(open_id, "text", {"text": text})

    def send_card(self, open_id: str, card: dict) -> dict:
        """主动发送飞书交互卡片（带确认/拒绝等按钮）。"""
        return self._send_message(open_id, "interactive", card)

    def _send_message(self, open_id: str, msg_type: str, content: dict) -> dict:
        if not self.configured:
            return {"sent": False, "reason": "not_configured"}
        base = self._settings.feishu_api_base_url.rstrip("/")
        try:
            token = self._tenant_token()
            resp = self._http.post(
                f"{base}/open-apis/im/v1/messages",
                params={"receive_id_type": "open_id"},
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "receive_id": open_id,
                    "msg_type": msg_type,
                    "content": json.dumps(content, ensure_ascii=False),
                },
            )
            resp.raise_for_status()
            data = resp.json()
            if int(data.get("code", -1)) != 0:
                raise FeishuError(f"飞书发送失败: {data.get('msg')}")
            return {"sent": True, "message_id": (data.get("data") or {}).get("message_id")}
        except (httpx.HTTPError, ValueError, FeishuError) as exc:
            logger.warning("飞书主动发送失败（忽略，返回失败状态）: %s", exc)
            return {"sent": False, "reason": str(exc)[:160]}


class ChannelBotService:
    def __init__(
        self,
        session_factory: sessionmaker,
        settings: Settings,
        *,
        order_service: OrderService | None = None,
        assistant: AIAssistantService | None = None,
        audit: AIAuditService | None = None,
        feishu: FeishuClient | None = None,
        agent=None,
        executor=None,
        ws_notifier=None,
        flight_poller=None,
        ai_quota=None,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._order_service = order_service or OrderService(session_factory)
        self._assistant = assistant
        self._audit = audit
        self._agent = agent
        self._feishu = feishu or FeishuClient(settings)
        self._executor = executor
        self._ws_notifier = ws_notifier
        self._flight_poller = flight_poller
        self._ai_quota = ai_quota
        self._now_fn = now_fn or now_utc
        # 飞书事件重试去重：同一 event_id 只处理一次（内存有界，重启后由飞书重试兜底）
        self._seen_events: OrderedDict[str, float] = OrderedDict()
        self._seen_lock = threading.Lock()
        self._seen_event_ttl = 600.0
        self._seen_event_max = 500

    # ---------- 绑定码 ----------

    def create_bind_code(self, user_id: str, channel: str = "feishu", ttl_seconds: int = 600) -> dict:
        ttl = max(60, min(int(ttl_seconds), 3600))
        with self._session_factory.begin() as session:
            for _ in range(10):
                code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(6))
                if session.get(ChannelBindCode, code) is None:
                    break
            else:  # pragma: no cover
                raise RuntimeError("生成绑定码失败")
            row = ChannelBindCode(
                code=code,
                channel=channel,
                user_id=user_id,
                expires_at=self._now_fn() + timedelta(seconds=ttl),
                used=False,
            )
            session.add(row)
        return {
            "code": code,
            "channel": channel,
            "expires_in_seconds": ttl,
            "instructions": f"在飞书机器人对话中发送：绑定 {code}（{ttl // 60} 分钟内有效，仅可使用一次）",
        }

    def list_bindings(self, user_id: str) -> dict:
        with self._session_factory() as session:
            rows = list(
                session.scalars(
                    select(ChannelBinding)
                    .where(ChannelBinding.user_id == user_id)
                    .order_by(ChannelBinding.id.desc())
                ).all()
            )
        return {
            "bindings": [
                {
                    "id": row.id,
                    "channel": row.channel,
                    "external_id_masked": self._mask(row.external_id),
                    "created_at_local": row.created_at.strftime("%m-%d %H:%M"),
                }
                for row in rows
            ]
        }

    @staticmethod
    def _mask(value: str) -> str:
        text = str(value or "")
        if len(text) <= 6:
            return text[:2] + "***"
        return text[:4] + "***" + text[-3:]

    def delete_binding(self, user_id: str, binding_id: int) -> dict:
        with self._session_factory.begin() as session:
            row = session.get(ChannelBinding, binding_id)
            if row is None or row.user_id != user_id:
                raise LookupError("绑定不存在")
            session.delete(row)
        return {"status": "unbound", "id": binding_id}

    # ---------- 飞书事件处理 ----------

    @staticmethod
    def _extract_text(message: dict) -> str:
        raw = message.get("content")
        if isinstance(raw, str):
            try:
                data = json.loads(raw)
            except ValueError:
                return raw.strip()
        elif isinstance(raw, dict):
            data = raw
        else:
            return ""
        text = str(data.get("text") or data.get("content") or "").strip()
        # 去掉飞书 @ 机器人占位符
        text = re.sub(r"@_user_\d+", "", text).strip()
        return text

    def _reply(self, message_id: str | None, text: str) -> dict:
        if not message_id:
            return {"sent": False, "reason": "no_message_id"}
        return self._feishu.reply_text(message_id, text)

    def _mark_event_seen(self, event_id: str) -> bool:
        """返回 True 表示重复事件（应跳过）；同时清理过期条目。"""
        now = time.monotonic()
        with self._seen_lock:
            expired = [
                key
                for key, seen_at in self._seen_events.items()
                if now - seen_at > self._seen_event_ttl
            ]
            for key in expired:
                self._seen_events.pop(key, None)
            if event_id in self._seen_events:
                return True
            self._seen_events[event_id] = now
            while len(self._seen_events) > self._seen_event_max:
                self._seen_events.popitem(last=False)
            return False

    def handle_feishu_event(self, payload: dict) -> dict:
        token = payload.get("token") or (payload.get("header") or {}).get("token")
        expected = self._settings.feishu_verification_token
        if expected and str(token or "") != expected:
            raise PermissionError("飞书 verification token 校验失败")
        if payload.get("type") == "url_verification":
            return {"challenge": payload.get("challenge")}
        event = payload.get("event") or {}
        header = payload.get("header") or {}
        event_type = header.get("event_type") or payload.get("type") or ""
        event_id = str(header.get("event_id") or payload.get("uuid") or "").strip()
        if event_type in ("card.action.trigger", "card.action"):
            if event_id and self._mark_event_seen(event_id):
                return {
                    "handled": True,
                    "duplicate": True,
                    "reply": "",
                    "reply_sent": False,
                    "reply_result": {"sent": False, "reason": "duplicate_event"},
                }
            return self._handle_card_action_event(event)
        message = event.get("message") or {}
        if event_type not in ("im.message.receive_v1", "message"):
            return {"handled": False, "reason": "unsupported_event"}
        if event_id and self._mark_event_seen(event_id):
            return {
                "handled": True,
                "duplicate": True,
                "reply": "",
                "reply_sent": False,
                "reply_result": {"sent": False, "reason": "duplicate_event"},
            }
        if message.get("message_type") not in (None, "text", "post"):
            return {"handled": False, "reason": "unsupported_message_type"}
        sender = event.get("sender") or {}
        open_id = (sender.get("sender_id") or {}).get("open_id") or event.get("open_id")
        message_id = message.get("message_id") or event.get("message_id")
        text = self._extract_text(message)
        if not open_id or not text:
            return {"handled": False, "reason": "empty"}
        reply_text = self._handle_command(str(open_id), text)
        reply_result = self._reply(message_id, reply_text)
        return {
            "handled": True,
            "reply": reply_text,
            "reply_sent": bool(reply_result.get("sent")),
            "reply_result": reply_result,
        }

    # ---------- 飞书交互卡片按钮回调（确认/不要了/已付款/没付继续盯） ----------

    def _handle_card_action_event(self, event: dict) -> dict:
        operator = event.get("operator") or {}
        open_id = operator.get("open_id") or event.get("open_id") or ""
        if isinstance(open_id, dict):
            open_id = open_id.get("open_id") or open_id.get("user_id") or ""
        action = event.get("action") or {}
        value = action.get("value") if isinstance(action, dict) else {}
        if not isinstance(value, dict):
            value = {"value": value}
        user_id = self._binding_user(str(open_id)) if open_id else None
        if not user_id:
            message = "请先绑定望航账号后再操作"
            return {
                "handled": True,
                "card_action": {"ok": False, "message": message},
                "toast": {"type": "warning", "content": message},
                "reply": message,
                "reply_sent": False,
            }
        result = self._execute_card_action(user_id, value)
        return {
            "handled": True,
            "card_action": result,
            "toast": {
                "type": "success" if result.get("ok") else "warning",
                "content": result.get("message") or "",
            },
            "reply": result.get("message") or "",
            "reply_sent": False,
        }

    def _execute_card_action(self, user_id: str, value: dict) -> dict:
        action = str(value.get("action") or "")
        if self._executor is None:
            return {"ok": False, "message": "执行器不可用"}
        try:
            if action in ("card_confirm", "card_reject"):
                card_id = int(value.get("card_id") or 0)
                with self._session_factory() as session:
                    card = session.get(DecisionCard, card_id)
                    order = session.get(DelegationOrder, card.order_id) if card else None
                    if card is None or order is None or order.user_id != user_id:
                        return {"ok": False, "message": "决策卡不存在或不属于你"}
                if action == "card_confirm":
                    card, order, booking = self._executor.confirm_card(card_id)
                    if order.status.value == "awaiting_payment":
                        message = "已确认，请到飞猪官方页面完成付款（AI 不代付）"
                    elif booking:
                        message = f"已确认成交：{booking.get('order_no') or ''}".strip()
                    else:
                        message = "已确认"
                else:
                    card, order = self._executor.reject_card(card_id)
                    message = "已忽略该提醒，继续蹲守"
                if self._ws_notifier is not None:
                    self._ws_notifier.push_card_update(card, order)
                return {"ok": True, "message": message, "action": action}
            if action in ("payment_confirm", "payment_abandon"):
                order_id = int(value.get("order_id") or 0)
                with self._session_factory() as session:
                    order = session.get(DelegationOrder, order_id)
                    if order is None or order.user_id != user_id:
                        return {"ok": False, "message": "委托不存在或不属于你"}
                if action == "payment_confirm":
                    order, _done = self._executor.confirm_payment(order_id)
                    message = "已记录付款，感谢确认"
                else:
                    order = self._executor.abandon_payment(order_id)
                    message = "已放弃付款，继续帮你蹲守"
                if self._ws_notifier is not None:
                    self._ws_notifier.push_order_update(order)
                return {"ok": True, "message": message, "action": action}
        except (ExecutionError, LookupError, ValueError) as exc:
            return {"ok": False, "message": f"操作失败：{str(exc)[:120]}"}
        except Exception as exc:  # noqa: BLE001
            logger.warning("飞书卡片按钮动作执行异常: %s", exc)
            return {"ok": False, "message": "操作失败，请稍后重试"}
        return {"ok": False, "message": "不支持的操作"}

    def _binding_user(self, open_id: str) -> str | None:
        with self._session_factory() as session:
            row = session.scalars(
                select(ChannelBinding).where(
                    ChannelBinding.channel == "feishu",
                    ChannelBinding.external_id == open_id,
                )
            ).first()
            return row.user_id if row else None

    def _consume_bind_code(self, code: str, open_id: str) -> str | None:
        code = code.upper()
        with self._session_factory.begin() as session:
            row = session.get(ChannelBindCode, code)
            if row is None or row.channel != "feishu" or row.used:
                return None
            if row.expires_at <= self._now_fn():
                return None
            row.used = True
            binding = session.scalars(
                select(ChannelBinding).where(
                    ChannelBinding.channel == "feishu",
                    ChannelBinding.external_id == open_id,
                )
            ).first()
            if binding is None:
                binding = ChannelBinding(channel="feishu", external_id=open_id, user_id=row.user_id)
                session.add(binding)
            else:
                binding.user_id = row.user_id
            return row.user_id

    def _format_orders(self, user_id: str) -> str:
        with self._session_factory() as session:
            orders = list(
                session.scalars(
                    select(DelegationOrder)
                    .where(DelegationOrder.user_id == user_id)
                    .order_by(DelegationOrder.id.desc())
                    .limit(8)
                ).all()
            )
        if not orders:
            return "你还没有委托。发送「帮我蹲 明天福州飞成都 预算800 两张」试试。"
        lines = []
        for order in orders:
            cond = order.conditions or {}
            date = cond.get("date") or (
                f"{cond.get('date_start')}~{cond.get('date_end')}"
                if cond.get("date_start") and cond.get("date_end")
                else "日期待定"
            )
            budget = f"预算¥{order.budget_max}" if order.budget_max else "不限预算"
            lines.append(f"#{order.id} [{order.status.value}] {order.target} · {date} · {order.quantity}张 · {budget}")
        return "\n".join(lines)

    def _cloud_quota_available(self, user_id: str) -> bool:
        """飞书通道同样遵守每用户每日云端 AI 配额；超限时禁用云端、走本地降级。"""
        limit = int(getattr(self._settings, "ai_daily_cloud_call_limit", 0) or 0)
        if limit <= 0:
            return True
        try:
            if self._ai_quota is not None:
                return bool(self._ai_quota.has_capacity(user_id))
            if self._audit is None:
                return True
            return self._audit.count_cloud_today(user_id) < limit
        except Exception:  # noqa: BLE001  # 计数失败保守关闭云端
            return False

    def _trigger_first_refresh(self, order) -> None:
        if order.category.value != "flight" or self._flight_poller is None:
            return
        refresh_fn = getattr(self._flight_poller, "refresh_order", None)
        if callable(refresh_fn):
            try:
                refresh_fn(order.id, wait_timeout=0.0)
            except Exception:  # noqa: BLE001  # 首次查价失败不影响委托激活
                logger.warning("飞书确认后触发首次查价失败: order=%s", order.id, exc_info=True)

    def _handle_create(self, user_id: str, text: str) -> str:
        if self._assistant is None:
            return "AI 助手暂不可用，请到望航用户端创建委托。"
        result = self._assistant.draft(
            text=text,
            user_id=user_id,
            use_preferences=True,
            allow_cloud=self._cloud_quota_available(user_id),
        )
        draft = result["draft"]
        spec_data = draft.get("spec") or {}
        missing = draft.get("missing_fields") or []
        required_missing = [m for m in missing if m in ("route", "date", "category")]
        if required_missing or spec_data.get("category") != "flight":
            questions = "；".join(draft.get("follow_up_questions") or [])
            return f"{draft.get('reply')}\n{questions or '请补充航线和日期后再试。'}\n示例：帮我蹲 明天福州飞成都 预算800 两张 晚班直飞"
        spec_data = dict(spec_data)
        cond = dict(spec_data.get("conditions") or {})
        cond["live_only"] = "true"  # 用户端真实模式隔离：只接受真实飞猪事件
        try:
            cond = validate_flight_conditions(cond, today=shanghai_now().date())
        except Exception as exc:  # noqa: BLE001  # 机器人入口同样做服务端条件校验
            return f"条件不合法：{str(exc)[:120]}"
        spec_data["conditions"] = cond
        spec_data["raw_text"] = text
        if spec_data.get("quantity") is None:
            spec_data["quantity"] = 1
        try:
            spec = ParsedOrderSpec.model_validate({**spec_data, "parse_mode": "rules"})
            order = self._order_service.create_from_spec(spec, user_id=user_id)
        except DuplicateActiveOrderError as exc:
            return f"创建失败：{exc}"
        except Exception as exc:  # noqa: BLE001
            logger.warning("飞书对话创建委托失败: %s", exc)
            return f"创建失败：{str(exc)[:120]}"
        if self._audit is not None and result.get("invocation_id"):
            self._audit.record(
                purpose="bot_order_draft",
                provider="feishu_bot",
                model=draft.get("model") or "bot",
                mode="cloud" if draft.get("source") == "cloud_llm" else "local",
                status="ok",
                user_id=user_id,
                order_id=order.id,
                input_summary=text,
                output_summary=f"飞书创建草稿 #{order.id} {order.target}",
                checks_passed=True,
                detail={"draft_source": draft.get("source")},
            )
        return (
            f"已创建委托草稿 #{order.id}：{order.target}\n"
            f"回复「确认 {order.id}」开始盯守；回复「取消 {order.id}」放弃。\n"
            f"（AI 只做草稿与提醒，不会自动付款或下单）"
        )

    def _handle_confirm(self, user_id: str, order_id: int) -> str:
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None or order.user_id != user_id:
                return "委托不存在或不属于你。"
        try:
            order = self._order_service.activate(order_id)
        except Exception as exc:  # noqa: BLE001
            return f"确认失败：{str(exc)[:120]}"
        self._trigger_first_refresh(order)
        return f"已开始盯守 #{order.id}：{order.target}。蹲到符合条件会推送到这里与用户端。"

    def _handle_cancel(self, user_id: str, order_id: int) -> str:
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None or order.user_id != user_id:
                return "委托不存在或不属于你。"
        try:
            order = self._order_service.cancel(order_id)
        except Exception as exc:  # noqa: BLE001
            return f"取消失败：{str(exc)[:120]}"
        return f"已取消委托 #{order.id}。"

    def _handle_command(self, open_id: str, text: str) -> str:
        text = text.strip()
        m = _RE_BIND.match(text)
        if m:
            user_id = self._consume_bind_code(m.group(1), open_id)
            if user_id is None:
                return "绑定码无效、已过期或已使用，请在望航用户端重新生成绑定码。"
            return "绑定成功！现在可以发送：\n· 我的委托\n· 帮我蹲 明天福州飞成都 预算800 两张 晚班直飞\n· 确认 <单号> / 取消 <单号>"
        user_id = self._binding_user(open_id)
        if user_id is None:
            return "你的飞书还未绑定望航账号：请打开望航用户端 →「跨端连接」生成绑定码，然后发送「绑定 ABC123」。"
        m = _RE_CONFIRM.match(text)
        if m:
            return self._handle_confirm(user_id, int(m.group(1)))
        m = _RE_CANCEL.match(text)
        if m:
            return self._handle_cancel(user_id, int(m.group(1)))
        # 自然语言交给 AI 智能体（工作流/工具由智能体按目标自主选择）；
        # 智能体不可用或失败时再走下方规则命令兜底，保证离线也能用。
        if self._agent is not None and getattr(self._agent, "enabled", False):
            try:
                session_id = self._agent.channel_session_id(f"feishu:{open_id}", user_id)
                result = self._agent.run(
                    user_id=user_id,
                    text=text,
                    session_id=session_id,
                    workflow="bot",
                    channel="feishu",
                    allow_cloud=self._cloud_quota_available(user_id),
                )
                reply = str(result.get("reply") or "").strip()
                if reply:
                    return reply
            except Exception as exc:  # noqa: BLE001
                logger.warning("飞书智能体回复失败，降级为规则命令: %s", exc)
        if text in ("我的委托", "委托", "我的订单", "列表", "订单"):
            return self._format_orders(user_id)
        if text in ("帮助", "help", "?", "？"):
            return "可用命令：\n· 我的委托\n· 帮我蹲 <一句话条件>\n· 确认 <单号>\n· 取消 <单号>\n（AI 只创建草稿与提醒，不代付、不自动下单）"
        if any(k in text for k in ("帮我", "蹲", "盯", "机票", "航班", "飞")):
            return self._handle_create(user_id, text)
        return "没听懂。发送「帮助」查看可用命令，或直接说「帮我蹲 明天福州飞成都 预算800 两张」。"


__all__ = [
    "ChannelBotService",
    "FeishuClient",
    "FeishuError",
    "decrypt_feishu_event",
    "verify_feishu_signature",
    "verify_feishu_timestamp",
]
