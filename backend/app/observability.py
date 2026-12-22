"""工程化可观测性：结构化日志、请求 ID 追踪与统一 JSON 错误信封。

设计要点：
- 每个 HTTP 请求生成/透传 ``X-Request-ID``（仅接受 [A-Za-z0-9._-]{1,64}，否则重新生成），
  响应头回写；错误响应体附带同一 ``request_id`` 便于日志/前端/审计对齐；
- 访问日志不记录请求头/查询串/请求体，避免泄露管理口令、用户凭证或密钥；
- 不改变既有错误响应的 ``detail`` 语义，只追加 ``error`` / ``request_id`` 字段；
- JSON 日志模式由 ``LOG_JSON=true`` 开启，便于后续接入日志采集系统。
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from app.metrics import normalize_path

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SKIP_LOG_PREFIXES = ("/assets/",)
_SKIP_LOG_PATHS = {"/favicon.ico"}
_EXTRA_LOG_FIELDS = ("request_id", "method", "path", "status", "duration_ms", "client")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=(self)",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self'; connect-src 'self' ws: wss:; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ),
}

access_logger = logging.getLogger("wingwatch.access")
error_logger = logging.getLogger("app.observability")


def resolve_request_id(incoming: str | None) -> str:
    candidate = (incoming or "").strip()
    if candidate and _REQUEST_ID_RE.match(candidate):
        return candidate
    return uuid.uuid4().hex[:12]


class JsonLogFormatter(logging.Formatter):
    """单行 JSON 日志：ts / level / logger / message + 请求上下文字段。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in _EXTRA_LOG_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class TextLogFormatter(logging.Formatter):
    """人类可读日志（默认）：时间 级别 logger [request_id] 消息。"""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        request_id = getattr(record, "request_id", None)
        suffix = f" [req={request_id}]" if request_id else ""
        base = f"{ts} {record.levelname:<8} {record.name}{suffix} {record.getMessage()}"
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


def configure_logging(settings) -> None:
    """按配置初始化根日志处理器（幂等：重复调用只替换 wingwatch 自有处理器）。"""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_wingwatch_handler", False):
            root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    handler._wingwatch_handler = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonLogFormatter() if settings.log_json else TextLogFormatter())
    root.addHandler(handler)
    level = getattr(logging, str(settings.log_level).upper(), logging.INFO)
    root.setLevel(level)
    access_logger.setLevel(level)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """请求 ID + 访问日志（仅记录方法/路径/状态/耗时/客户端，不记录凭据与查询串）。"""

    async def dispatch(self, request: Request, call_next) -> Response:
        request_id = resolve_request_id(request.headers.get(REQUEST_ID_HEADER))
        request.state.request_id = request_id
        started = time.perf_counter()
        metrics = getattr(request.app.state, "metrics", None)
        normalized = normalize_path(request.url.path)
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
            if metrics is not None:
                metrics.inc(
                    "wingwatch_http_requests_total",
                    method=request.method,
                    path=normalized,
                    status="500",
                )
                metrics.observe_duration(
                    "wingwatch_http_request_duration_ms",
                    duration_ms,
                    method=request.method,
                    path=normalized,
                )
            error_logger.exception(
                "request_failed",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status": 500,
                    "duration_ms": duration_ms,
                },
            )
            raise
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        response.headers[REQUEST_ID_HEADER] = request_id
        for header, value in SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        path = request.url.path
        if metrics is not None:
            metrics.inc(
                "wingwatch_http_requests_total",
                method=request.method,
                path=normalized,
                status=str(response.status_code),
            )
            metrics.observe_duration(
                "wingwatch_http_request_duration_ms",
                duration_ms,
                method=request.method,
                path=normalized,
            )
        if not path.startswith(_SKIP_LOG_PREFIXES) and path not in _SKIP_LOG_PATHS:
            client = request.client.host if request.client else "-"
            access_logger.info(
                f"{request.method} {path} -> {response.status_code} ({duration_ms}ms)",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": path,
                    "status": response.status_code,
                    "duration_ms": duration_ms,
                    "client": client,
                },
            )
        return response


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def register_error_handlers(app: FastAPI) -> None:
    """统一 JSON 错误信封：保留 detail，追加 error 类型与 request_id。"""

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(request: Request, exc: StarletteHTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.detail,
                "error": "http_error",
                "request_id": _request_id(request),
            },
            headers=getattr(exc, "headers", None) or None,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "detail": jsonable_encoder(exc.errors()),
                "error": "validation_error",
                "request_id": _request_id(request),
            },
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception):
        request_id = _request_id(request)
        error_logger.exception(
            "unhandled_exception",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": 500,
            },
        )
        return JSONResponse(
            status_code=500,
            content={
                "detail": "服务器内部错误，请稍后重试",
                "error": "internal_error",
                "request_id": request_id,
            },
        )
