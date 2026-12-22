"""统一交互适配器契约（P-04）：入站归一化 / 出站格式化 / 身份绑定 / 验签幂等 / 深链 / 注册启停。

- 参考适配器：WebhookAdapter（群机器人出站）、FeishuBotAdapter（飞书入站+出站）、
  GenericWebhookAdapter（通用签名入站适配器，新增参考实现：核心引擎零改动）。
- AdapterRegistry 负责注册/启停、验签、事件去重（防重放）与归一化消息输出。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from app.models import ChannelBinding
from app.services.channel_bot import (
    decrypt_feishu_event,
    verify_feishu_signature,
    verify_feishu_timestamp,
)
from app.services.webhook import build_feishu_text_message, is_feishu_webhook


@dataclass
class NormalizedInbound:
    adapter: str
    kind: str  # text / card_action / verification / unknown
    external_user_id: str = ""
    text: str = ""
    message_id: str | None = None
    event_id: str | None = None
    action: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "adapter": self.adapter,
            "kind": self.kind,
            "external_user_id": self.external_user_id,
            "text": self.text,
            "message_id": self.message_id,
            "event_id": self.event_id,
            "action": self.action,
        }


class InteractionAdapter:
    """交互适配器基类：子类按能力覆盖入站/出站/验签方法。"""

    name = "base"
    direction = "both"  # inbound / outbound / both
    capabilities: tuple[str, ...] = ()

    def __init__(self, settings) -> None:
        self._settings = settings
        self.enabled = True

    def metadata(self) -> dict:
        return {
            "name": self.name,
            "direction": self.direction,
            "enabled": bool(self.enabled),
            "capabilities": list(self.capabilities),
            "deep_link_template": self.deep_link_template(),
        }

    def deep_link_template(self) -> str:
        return "/u"

    def deep_link(self, order_id: int | None = None) -> str:
        suffix = f"?order={order_id}" if order_id else ""
        return f"{self.deep_link_template()}{suffix}"

    def event_id(self, payload: dict) -> str | None:
        header = (payload or {}).get("header") or {}
        return str(header.get("event_id") or (payload or {}).get("uuid") or (payload or {}).get("event_id") or "").strip() or None

    def verify_request(self, headers: dict, raw_body: str) -> bool:  # noqa: ARG002
        return True

    def decode_request(self, headers: dict, raw_body: str) -> dict:  # noqa: ARG002
        data = json.loads(raw_body or "{}")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def parse_inbound(self, payload: dict) -> NormalizedInbound | None:  # noqa: ARG002
        return None

    def format_outbound(self, event: str, payload: dict) -> dict:  # noqa: ARG002
        return dict(payload)

    def resolve_identity(self, session_factory, external_id: str) -> str | None:
        with session_factory() as session:
            row = session.scalars(
                select(ChannelBinding).where(
                    ChannelBinding.channel == self.name,
                    ChannelBinding.external_id == external_id,
                )
            ).first()
            return row.user_id if row else None

    def bind_identity(self, session_factory, user_id: str, external_id: str) -> None:
        with session_factory.begin() as session:
            row = session.scalars(
                select(ChannelBinding).where(
                    ChannelBinding.channel == self.name,
                    ChannelBinding.external_id == external_id,
                )
            ).first()
            if row is None:
                session.add(
                    ChannelBinding(channel=self.name, external_id=external_id, user_id=user_id)
                )
            else:
                row.user_id = user_id


class WebhookAdapter(InteractionAdapter):
    """群机器人出站参考适配器（企业微信/钉钉通用格式，飞书群机器人自动转换）。"""

    name = "webhook"
    direction = "outbound"
    capabilities = ("outbound_text", "group_robot_format")

    def __init__(self, settings) -> None:
        super().__init__(settings)
        self._url = str(getattr(settings, "notify_webhook_url", "") or "")
        self.enabled = bool(self._url)

    def format_outbound(self, event: str, payload: dict) -> dict:  # noqa: ARG002
        content = str(payload.get("content") or payload.get("text") or "")
        if is_feishu_webhook(self._url):
            return build_feishu_text_message(content)
        return {
            "msgtype": "text",
            "text": {"content": content},
            "wingwatch": dict(payload.get("wingwatch") or {}),
        }


class FeishuBotAdapter(InteractionAdapter):
    """飞书应用机器人参考适配器：验签/解密、事件归一化、出站文本/卡片格式、深链。"""

    name = "feishu"
    direction = "both"
    capabilities = (
        "inbound_text",
        "inbound_card_action",
        "outbound_text",
        "outbound_interactive_card",
        "signature",
        "encrypted_event",
    )

    def __init__(self, settings) -> None:
        super().__init__(settings)
        self._verify_token = getattr(settings, "feishu_verification_token", None)
        self._encrypt_key = getattr(settings, "feishu_encrypt_key", None)
        # 开发模式允许未配置凭证联调；生产环境由 API 路由强制 fail-closed（必须配置验签/加密）
        self.enabled = True

    def deep_link_template(self) -> str:
        return "/u"

    def verify_request(self, headers: dict, raw_body: str) -> bool:
        if not self._encrypt_key:
            return True
        lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        timestamp = lowered.get("x-lark-request-timestamp", "")
        nonce = lowered.get("x-lark-request-nonce", "")
        signature = lowered.get("x-lark-signature", "")
        if not verify_feishu_timestamp(
            timestamp, int(getattr(self._settings, "feishu_event_max_age_seconds", 300))
        ):
            return False
        return verify_feishu_signature(self._encrypt_key, timestamp, nonce, raw_body, signature)

    def decode_request(self, headers: dict, raw_body: str) -> dict:
        payload = super().decode_request(headers, raw_body)
        if not self._encrypt_key:
            if "encrypt" in payload:
                raise ValueError("收到飞书加密事件，请在 backend/.env 配置 FEISHU_ENCRYPT_KEY 后重启")
            return payload
        if "encrypt" in payload:
            return decrypt_feishu_event(self._encrypt_key, str(payload.get("encrypt") or ""))
        return payload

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
        import re

        return re.sub(r"@_user_\d+", "", text).strip()

    def parse_inbound(self, payload: dict) -> NormalizedInbound | None:
        event_id = self.event_id(payload)
        if payload.get("type") == "url_verification":
            return NormalizedInbound(
                adapter=self.name,
                kind="verification",
                event_id=event_id,
                raw=payload,
            )
        event = payload.get("event") or {}
        header = payload.get("header") or {}
        event_type = str(header.get("event_type") or payload.get("type") or "")
        if event_type in ("card.action.trigger", "card.action"):
            operator = event.get("operator") or {}
            open_id = operator.get("open_id") or event.get("open_id") or ""
            if isinstance(open_id, dict):
                open_id = open_id.get("open_id") or ""
            action = event.get("action") or {}
            value = action.get("value") if isinstance(action, dict) else {}
            return NormalizedInbound(
                adapter=self.name,
                kind="card_action",
                external_user_id=str(open_id or ""),
                event_id=event_id,
                action=dict(value) if isinstance(value, dict) else {"value": value},
                raw=payload,
            )
        if event_type not in ("im.message.receive_v1", "message"):
            return None
        message = event.get("message") or {}
        sender = event.get("sender") or {}
        open_id = (sender.get("sender_id") or {}).get("open_id") or event.get("open_id") or ""
        return NormalizedInbound(
            adapter=self.name,
            kind="text",
            external_user_id=str(open_id or ""),
            text=self._extract_text(message),
            message_id=message.get("message_id") or event.get("message_id"),
            event_id=event_id,
            raw=payload,
        )

    def format_outbound(self, event: str, payload: dict) -> dict:
        if event in ("text", "reminder", "payment_change"):
            return build_feishu_text_message(str(payload.get("text") or ""))
        return dict(payload)


class GenericWebhookAdapter(InteractionAdapter):
    """新增参考适配器：HMAC-SHA256 签名 + 时间戳窗口 + event_id 幂等的通用 JSON 入站。"""

    name = "generic"
    direction = "inbound"
    capabilities = ("inbound_text", "signature", "replay_guard", "identity_binding")

    def __init__(self, settings) -> None:
        super().__init__(settings)
        self._secret = str(getattr(settings, "generic_adapter_secret", "") or "")
        self.enabled = bool(getattr(settings, "generic_adapter_enabled", False) and self._secret)

    def verify_request(self, headers: dict, raw_body: str) -> bool:
        if not self.enabled:
            return False
        lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        timestamp = lowered.get("x-ww-timestamp", "")
        signature = lowered.get("x-ww-signature", "")
        try:
            ts = float(timestamp)
        except (TypeError, ValueError):
            return False
        if abs(time.time() - ts) > 300:
            return False
        material = f"{timestamp}.{raw_body}".encode("utf-8")
        expected = hmac.new(self._secret.encode("utf-8"), material, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)

    def parse_inbound(self, payload: dict) -> NormalizedInbound | None:
        external_id = str(payload.get("external_user_id") or payload.get("user_id") or "").strip()
        text = str(payload.get("text") or "").strip()
        if not external_id or not text:
            return None
        return NormalizedInbound(
            adapter=self.name,
            kind="text",
            external_user_id=external_id,
            text=text,
            message_id=str(payload.get("message_id") or "") or None,
            event_id=self.event_id(payload),
            raw=payload,
        )

    def format_outbound(self, event: str, payload: dict) -> dict:  # noqa: ARG002
        return {"text": str(payload.get("text") or "")}


class AdapterRegistry:
    """适配器注册表：启停、注册/注销、入站验签与事件去重（重放保护）。"""

    def __init__(self, adapters: list[InteractionAdapter] | None = None, *, dedupe_ttl: float = 600.0) -> None:
        self._adapters: dict[str, InteractionAdapter] = {}
        self._dedupe_ttl = max(1.0, float(dedupe_ttl))
        self._seen: dict[str, OrderedDict[str, float]] = {}
        self._lock = threading.Lock()
        for adapter in adapters or []:
            self.register(adapter)

    def register(self, adapter: InteractionAdapter) -> None:
        self._adapters[adapter.name] = adapter

    def unregister(self, name: str) -> bool:
        return self._adapters.pop(name, None) is not None

    def get(self, name: str) -> InteractionAdapter | None:
        return self._adapters.get(name)

    def set_enabled(self, name: str, enabled: bool) -> bool:
        adapter = self._adapters.get(name)
        if adapter is None:
            return False
        adapter.enabled = bool(enabled)
        return True

    def list_metadata(self) -> list[dict]:
        return [adapter.metadata() for adapter in self._adapters.values()]

    def mark_event_seen(self, adapter_name: str, event_id: str) -> bool:
        """返回 True 表示首次见到；重复事件返回 False（防重放/重试重复处理）。"""
        if not event_id:
            return True
        now = time.monotonic()
        with self._lock:
            bucket = self._seen.setdefault(adapter_name, OrderedDict())
            expired = [key for key, ts in bucket.items() if now - ts > self._dedupe_ttl]
            for key in expired:
                bucket.pop(key, None)
            if event_id in bucket:
                return False
            bucket[event_id] = now
            while len(bucket) > 1000:
                bucket.popitem(last=False)
            return True

    def process_inbound(self, name: str, headers: dict, raw_body: str) -> dict:
        adapter = self._adapters.get(name)
        if adapter is None:
            raise LookupError(f"适配器不存在: {name}")
        if not adapter.enabled:
            raise PermissionError(f"适配器未启用: {name}")
        if not adapter.verify_request(headers, raw_body):
            raise PermissionError(f"{name} 验签/时间戳校验失败")
        payload = adapter.decode_request(headers, raw_body)
        event_id = adapter.event_id(payload)
        if event_id and not self.mark_event_seen(name, event_id):
            return {"duplicate": True, "payload": payload, "inbound": None}
        return {
            "duplicate": False,
            "payload": payload,
            "inbound": adapter.parse_inbound(payload),
        }


__all__ = [
    "AdapterRegistry",
    "FeishuBotAdapter",
    "GenericWebhookAdapter",
    "InteractionAdapter",
    "NormalizedInbound",
    "WebhookAdapter",
]
