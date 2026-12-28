"""DeepSeek / 通用 OpenAI 兼容客户端：httpx 直调（不引 SDK），含可选视觉模型。

测试通过注入 httpx.MockTransport 的 Client 完成，绝不依赖真实网络。
"""

from __future__ import annotations

import json
import logging
import random
import re
import time

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    """LLM 调用失败（网络/HTTP 状态/响应解析）。"""


def _post_with_retry(
    http: httpx.Client,
    url: str,
    *,
    json_body: dict,
    headers: dict,
    max_retries: int = 1,
    backoff_seconds: float = 0.3,
) -> httpx.Response:
    """对网络抖动/429/5xx 做有限次 jitter 退避重试；4xx 鉴权/参数错误立即失败。"""
    attempts = max(0, int(max_retries)) + 1
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            response = http.post(url, json=json_body, headers=headers)
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt >= attempts - 1:
                raise
            time.sleep(backoff_seconds * (0.5 + random.random() * 0.5) * (2**attempt))
            continue
        if response.status_code in _RETRYABLE_STATUS and attempt < attempts - 1:
            last_exc = LLMError(f"HTTP {response.status_code}")
            time.sleep(backoff_seconds * (0.5 + random.random() * 0.5) * (2**attempt))
            continue
        response.raise_for_status()
        return response
    raise last_exc or LLMError("LLM 调用重试失败")


class DeepSeekClient:
    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self._settings = settings
        self._api_key = api_key if api_key is not None else settings.deepseek_api_key
        self._base_url = (base_url or settings.deepseek_base_url).rstrip("/")
        self._model = model or settings.deepseek_model
        self._timeout = timeout if timeout is not None else settings.deepseek_timeout_seconds
        self._http = http or httpx.Client(timeout=self._timeout)

    @property
    def model(self) -> str:
        return self._model

    def chat_json(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.1) -> dict:
        """调用兼容 chat/completions（JSON mode）并解析为 dict。"""
        url = f"{self._base_url}/chat/completions"
        headers = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": temperature,
        }
        try:
            response = _post_with_retry(
                self._http,
                url,
                json_body=payload,
                headers=headers,
                max_retries=int(getattr(self._settings, "deepseek_max_retries", 1) or 0),
                backoff_seconds=float(getattr(self._settings, "deepseek_backoff_seconds", 0.3) or 0.0),
            )
            content = response.json()["choices"][0]["message"]["content"]
            return json.loads(content)
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError, LLMError) as exc:
            raise LLMError(f"LLM 调用失败: {exc}") from exc

    def parse_json(self, system_prompt: str, user_prompt: str) -> dict:
        """向后兼容旧调用：同 chat_json。"""
        return self.chat_json(system_prompt, user_prompt)

    def chat_with_tools(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.1,
    ) -> dict:
        """OpenAI 兼容 function calling：支持多轮 tool 消息，返回内容与工具调用。

        返回 ``{"content": str, "tool_calls": [{"id", "name", "arguments": dict}], "finish_reason": str}``。
        测试通过注入 ``httpx.MockTransport`` 客户端，绝不发起真实网络请求。
        """
        url = f"{self._base_url}/chat/completions"
        headers = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload: dict = {
            "model": self._model,
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        try:
            response = _post_with_retry(
                self._http,
                url,
                json_body=payload,
                headers=headers,
                max_retries=int(getattr(self._settings, "deepseek_max_retries", 1) or 0),
                backoff_seconds=float(getattr(self._settings, "deepseek_backoff_seconds", 0.3) or 0.0),
            )
            data = response.json()
            choice = data["choices"][0]
            message = choice["message"]
            content = message.get("content") or ""
            if isinstance(content, list):
                content = "".join(
                    str(item.get("text", "")) for item in content if isinstance(item, dict)
                )
            tool_calls: list[dict] = []
            for index, call in enumerate(message.get("tool_calls") or []):
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                name = str(function.get("name") or "").strip()
                if not name:
                    continue
                raw_args = function.get("arguments")
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                    except ValueError:
                        parsed_args = {}
                    if not isinstance(parsed_args, dict):
                        parsed_args = {}
                elif isinstance(raw_args, dict):
                    parsed_args = raw_args
                else:
                    parsed_args = {}
                tool_calls.append(
                    {
                        "id": str(call.get("id") or f"call_{index}"),
                        "name": name,
                        "arguments": parsed_args,
                    }
                )
            return {
                "content": str(content),
                "tool_calls": tool_calls,
                "finish_reason": str(choice.get("finish_reason") or ""),
            }
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError, LLMError) as exc:
            raise LLMError(f"LLM 工具调用失败: {exc}") from exc


class VisionClient:
    """可选多模态客户端（OpenAI 兼容 chat/completions，image_url data URI）。"""

    def __init__(self, settings: Settings, http: httpx.Client | None = None) -> None:
        self._settings = settings
        self._api_key = settings.ai_vision_api_key
        self._base_url = settings.ai_vision_base_url.rstrip("/")
        if not self._api_key and "deepseek" in self._base_url.lower():
            # DeepSeek 的 deepseek-flash 同时支持多模态，默认复用 DEEPSEEK_API_KEY
            self._api_key = settings.deepseek_api_key
        self._model = settings.ai_vision_model
        self._http = http or httpx.Client(timeout=settings.ai_vision_timeout_seconds)

    @property
    def model(self) -> str:
        return self._model

    @property
    def configured(self) -> bool:
        return bool(self._api_key)

    @staticmethod
    def _parse_json_content(content) -> dict:
        """容忍纯 JSON、Markdown ```json 代码块与前后说明文字。"""
        if isinstance(content, list):
            content = "".join(
                item.get("text", "") for item in content if isinstance(item, dict)
            )
        text = str(content or "").strip()
        if not text:
            raise LLMError("多模态模型返回空内容")
        # 去掉 ```json ... ``` 包裹
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
            text = re.sub(r"\s*```$", "", text).strip()
        try:
            return json.loads(text)
        except ValueError:
            # 兜底：截取首个 { 到最后一个 } 之间
            start, end = text.find("{"), text.rfind("}")
            if start >= 0 and end > start:
                try:
                    return json.loads(text[start : end + 1])
                except ValueError as exc:
                    raise LLMError(f"多模态模型输出不是合法 JSON: {exc}") from exc
            raise LLMError("多模态模型输出不是合法 JSON") from None

    def extract_json(
        self, system_prompt: str, user_prompt: str, image_b64: str, media_type: str = "image/png"
    ) -> dict:
        if not self._api_key:
            raise LLMError("未配置多模态模型密钥")
        data_uri = f"data:{media_type};base64,{image_b64}"
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                },
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.1,
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            response = _post_with_retry(
                self._http,
                f"{self._base_url}/chat/completions",
                json_body=payload,
                headers=headers,
                max_retries=int(getattr(self._settings, "deepseek_max_retries", 1) or 0),
                backoff_seconds=float(getattr(self._settings, "deepseek_backoff_seconds", 0.3) or 0.0),
            )
            content = response.json()["choices"][0]["message"]["content"]
            return self._parse_json_content(content)
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError, LLMError) as exc:
            raise LLMError(f"多模态模型调用失败: {exc}") from exc


__all__ = ["DeepSeekClient", "VisionClient", "LLMError"]
