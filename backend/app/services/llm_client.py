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
_USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens")


class LLMError(RuntimeError):
    """LLM 调用失败（网络/HTTP 状态/响应解析）。"""


def normalize_usage(raw: object) -> dict:
    """把 OpenAI 兼容响应的 usage 归一为 prompt/completion/total 三个非负整数。

    缺失或非法字段一律按 0 处理（不编造用量）；兼容 input_tokens/output_tokens 别名。
    """
    data = raw if isinstance(raw, dict) else {}

    def _as_int(value: object) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    prompt = _as_int(data.get("prompt_tokens", data.get("input_tokens")))
    completion = _as_int(data.get("completion_tokens", data.get("output_tokens")))
    total = _as_int(data.get("total_tokens")) or (prompt + completion)
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


def merge_usage(current: object, extra: object) -> dict:
    """累加多轮调用的 token 用量（例如智能体多步工具循环）。"""
    left = normalize_usage(current)
    right = normalize_usage(extra)
    return {key: left[key] + right[key] for key in _USAGE_KEYS}


def empty_usage() -> dict:
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def chat_json_with_usage(
    llm, system_prompt: str, user_prompt: str, *, temperature: float | None = None
) -> tuple[dict, dict]:
    """调用 chat_json 并尽量取回 token 用量，兼容只实现 chat_json/parse_json 的测试桩。"""
    fn = getattr(llm, "chat_json_with_usage", None)
    if callable(fn):
        usage: object = None
        if temperature is None:
            data, usage = fn(system_prompt, user_prompt)
        else:
            data, usage = fn(system_prompt, user_prompt, temperature=temperature)
        return data, normalize_usage(usage)
    call_kwargs = {} if temperature is None else {"temperature": temperature}
    try:
        data = llm.chat_json(system_prompt, user_prompt, **call_kwargs)
    except AttributeError:
        data = llm.parse_json(system_prompt, user_prompt)
    return data, empty_usage()


def extract_json_with_usage(
    vision,
    system_prompt: str,
    user_prompt: str,
    image_b64: str,
    media_type: str = "image/png",
) -> tuple[dict, dict]:
    """调用多模态 extract_json 并尽量取回 token 用量（测试桩无 usage 时返回 0）。"""
    fn = getattr(vision, "extract_json_with_usage", None)
    if callable(fn):
        data, usage = fn(system_prompt, user_prompt, image_b64, media_type)
        return data, normalize_usage(usage)
    data = vision.extract_json(system_prompt, user_prompt, image_b64, media_type)
    return data, empty_usage()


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


def _send_stream_with_retry(
    http: httpx.Client,
    url: str,
    *,
    json_body: dict,
    headers: dict,
    max_retries: int = 1,
    backoff_seconds: float = 0.3,
) -> httpx.Response:
    """流式请求的建连/状态码重试；返回已打开、需调用方 close() 的响应。"""
    attempts = max(0, int(max_retries)) + 1
    last_exc: Exception | None = None
    for attempt in range(attempts):
        request = http.build_request("POST", url, json=json_body, headers=headers)
        try:
            response = http.send(request, stream=True)
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt >= attempts - 1:
                raise
            time.sleep(backoff_seconds * (0.5 + random.random() * 0.5) * (2**attempt))
            continue
        if response.status_code in _RETRYABLE_STATUS and attempt < attempts - 1:
            response.close()
            last_exc = LLMError(f"HTTP {response.status_code}")
            time.sleep(backoff_seconds * (0.5 + random.random() * 0.5) * (2**attempt))
            continue
        if response.status_code >= 400:
            try:
                response.read()
                response.raise_for_status()
            finally:
                response.close()
        return response
    raise last_exc or LLMError("LLM 流式调用重试失败")


def _normalize_tool_response(data: dict) -> dict:
    choice = data["choices"][0]
    message = choice["message"]
    content = message.get("content") or ""
    if isinstance(content, list):
        content = "".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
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
        "usage": normalize_usage(data.get("usage")),
    }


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

    def chat_json_with_usage(
        self, system_prompt: str, user_prompt: str, *, temperature: float = 0.1
    ) -> tuple[dict, dict]:
        """调用兼容 chat/completions（JSON mode），返回 (解析后的 dict, 归一化 token 用量)。"""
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
            body = response.json()
            content = body["choices"][0]["message"]["content"]
            return json.loads(content), normalize_usage(body.get("usage"))
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError, LLMError) as exc:
            raise LLMError(f"LLM 调用失败: {exc}") from exc

    def chat_json(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.1) -> dict:
        """调用兼容 chat/completions（JSON mode）并解析为 dict（向后兼容，不返回 usage）。"""
        data, _usage = self.chat_json_with_usage(
            system_prompt, user_prompt, temperature=temperature
        )
        return data

    def parse_json(self, system_prompt: str, user_prompt: str) -> dict:
        """向后兼容旧调用：同 chat_json。"""
        return self.chat_json(system_prompt, user_prompt)

    def _chat_with_tools_stream(
        self,
        *,
        url: str,
        payload: dict,
        headers: dict,
        on_delta,
    ) -> dict:
        """真正的流式 function calling：逐块解析 SSE，内容 token 立即回调 on_delta。"""
        # stream_options.include_usage 让 OpenAI 兼容服务在末尾额外返回一条 usage 块；
        # 不支持该选项的服务会忽略它（此时 usage 保持 0，不编造用量）。
        stream_payload = {**payload, "stream": True, "stream_options": {"include_usage": True}}
        response: httpx.Response | None = None
        content_parts: list[str] = []
        tool_parts: dict[int, dict] = {}
        finish_reason = ""
        usage = empty_usage()
        try:
            response = _send_stream_with_retry(
                self._http,
                url,
                json_body=stream_payload,
                headers=headers,
                max_retries=int(getattr(self._settings, "deepseek_max_retries", 1) or 0),
                backoff_seconds=float(getattr(self._settings, "deepseek_backoff_seconds", 0.3) or 0.0),
            )
            content_type = str(response.headers.get("content-type") or "").lower()
            if "text/event-stream" not in content_type:
                # 部分代理/测试桩忽略 stream=True 仍返回整包 JSON：兼容处理并一次性回调
                data = response.json()
                normalized = _normalize_tool_response(data)
                if normalized["content"]:
                    on_delta(normalized["content"])
                return normalized
            for raw_line in response.iter_lines():
                line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else str(raw_line)
                if not line.startswith("data:"):
                    continue
                data_text = line[5:].strip()
                if not data_text or data_text == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_text)
                except ValueError:
                    continue
                if isinstance(chunk, dict) and chunk.get("usage"):
                    usage = normalize_usage(chunk.get("usage"))
                choices = chunk.get("choices") or []
                if not choices or not isinstance(choices[0], dict):
                    continue
                choice = choices[0]
                if choice.get("finish_reason"):
                    finish_reason = str(choice.get("finish_reason") or "")
                delta = choice.get("delta") or {}
                if not isinstance(delta, dict):
                    delta = {}
                content_delta = delta.get("content")
                if isinstance(content_delta, list):
                    content_delta = "".join(
                        str(item.get("text", "")) for item in content_delta if isinstance(item, dict)
                    )
                if isinstance(content_delta, str) and content_delta:
                    content_parts.append(content_delta)
                    on_delta(content_delta)
                for call_delta in delta.get("tool_calls") or []:
                    if not isinstance(call_delta, dict):
                        continue
                    try:
                        index = int(call_delta.get("index", 0))
                    except (TypeError, ValueError):
                        index = 0
                    entry = tool_parts.setdefault(index, {"id": "", "name": "", "arguments": ""})
                    if call_delta.get("id"):
                        entry["id"] = str(call_delta["id"])
                    function = call_delta.get("function") or {}
                    if not isinstance(function, dict):
                        continue
                    name = str(function.get("name") or "").strip()
                    if name and not entry["name"]:
                        entry["name"] = name
                    args_delta = function.get("arguments")
                    if isinstance(args_delta, str):
                        entry["arguments"] += args_delta
                    elif isinstance(args_delta, dict):
                        entry["arguments"] += json.dumps(args_delta, ensure_ascii=False)
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError, LLMError) as exc:
            raise LLMError(f"LLM 流式工具调用失败: {exc}") from exc
        finally:
            if response is not None:
                response.close()
        tool_calls: list[dict] = []
        for index in sorted(tool_parts):
            entry = tool_parts[index]
            raw_args = str(entry.get("arguments") or "").strip()
            try:
                parsed_args = json.loads(raw_args) if raw_args else {}
            except ValueError:
                parsed_args = {}
            if not isinstance(parsed_args, dict):
                parsed_args = {}
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            tool_calls.append(
                {
                    "id": str(entry.get("id") or f"call_{index}"),
                    "name": name,
                    "arguments": parsed_args,
                }
            )
        return {
            "content": "".join(content_parts),
            "tool_calls": tool_calls,
            "finish_reason": finish_reason,
            "usage": usage,
        }

    def chat_with_tools(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.1,
        on_delta=None,
    ) -> dict:
        """OpenAI 兼容 function calling：支持多轮 tool 消息，返回内容与工具调用。

        返回 ``{"content": str, "tool_calls": [{"id", "name", "arguments": dict}], "finish_reason": str}``。
        传入 ``on_delta`` 时走真正的 SSE 流式解析，文本 token 通过回调实时推送。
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
        if callable(on_delta):
            return self._chat_with_tools_stream(
                url=url, payload=payload, headers=headers, on_delta=on_delta
            )
        try:
            response = _post_with_retry(
                self._http,
                url,
                json_body=payload,
                headers=headers,
                max_retries=int(getattr(self._settings, "deepseek_max_retries", 1) or 0),
                backoff_seconds=float(getattr(self._settings, "deepseek_backoff_seconds", 0.3) or 0.0),
            )
            return _normalize_tool_response(response.json())
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError, LLMError, AttributeError) as exc:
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

    def extract_json_with_usage(
        self, system_prompt: str, user_prompt: str, image_b64: str, media_type: str = "image/png"
    ) -> tuple[dict, dict]:
        """多模态提取 JSON，返回 (解析后的 dict, 归一化 token 用量)。"""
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
            body = response.json()
            content = body["choices"][0]["message"]["content"]
            return self._parse_json_content(content), normalize_usage(body.get("usage"))
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError, LLMError) as exc:
            raise LLMError(f"多模态模型调用失败: {exc}") from exc

    def extract_json(
        self, system_prompt: str, user_prompt: str, image_b64: str, media_type: str = "image/png"
    ) -> dict:
        """向后兼容旧调用：同 extract_json_with_usage，但不返回 usage。"""
        data, _usage = self.extract_json_with_usage(
            system_prompt, user_prompt, image_b64, media_type
        )
        return data


__all__ = [
    "DeepSeekClient",
    "VisionClient",
    "LLMError",
    "normalize_usage",
    "merge_usage",
    "empty_usage",
    "chat_json_with_usage",
    "extract_json_with_usage",
]
