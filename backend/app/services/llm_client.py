"""DeepSeek LLM 客户端：OpenAI 兼容协议，httpx 直调（不引 SDK）。

测试通过注入 httpx.MockTransport 的 Client 完成，绝不依赖真实网络。
"""

from __future__ import annotations

import json
import logging

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


class LLMError(RuntimeError):
    """LLM 调用失败（网络/HTTP 状态/响应解析）。"""


class DeepSeekClient:
    def __init__(self, settings: Settings, http: httpx.Client | None = None) -> None:
        self._settings = settings
        self._http = http or httpx.Client(timeout=settings.deepseek_timeout_seconds)

    def parse_json(self, system_prompt: str, user_prompt: str) -> dict:
        """调用 deepseek-chat（JSON mode）并把输出解析为 dict。"""
        url = f"{self._settings.deepseek_base_url.rstrip('/')}/chat/completions"
        headers = {}
        if self._settings.deepseek_api_key:
            headers["Authorization"] = f"Bearer {self._settings.deepseek_api_key}"
        payload = {
            "model": self._settings.deepseek_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.1,
        }
        try:
            response = self._http.post(url, json=payload, headers=headers)
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            return json.loads(content)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise LLMError(f"DeepSeek 调用失败: {exc}") from exc
