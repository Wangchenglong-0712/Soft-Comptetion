"""FastAPI 应用入口。

本地运行（backend/ 目录）：
    conda activate dasai
    uvicorn app.main:app --reload --port 8000

生产装配使用文件库（历史库文件名 data/wait4you.db，保证已有数据兼容）+ DeepSeek 真实解析；
前端构建产物（frontend/dist）存在时自动挂载为单端口静态站点。
两端入口：用户端 /u（手机）、管理员端 /admin（PC，需口令）。
测试通过 create_app(runtime=...) 注入内存库运行时。
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from app import __version__
from app.api import (
    adapters,
    admin_auth,
    agent,
    ai,
    bots,
    calendar_feed,
    cards,
    demo,
    flight,
    health,
    intel,
    me,
    ops,
    orders,
    receipts,
    reminders,
    sandbox,
    shares,
    status,
    users,
    voice,
    watch,
    ws,
)
from app.api.deps import require_admin
from app.db import build_engine, init_db, make_session_factory
from app.diagnostics import (
    collect_config_warnings,
    enforce_single_worker,
    sanitize_database_url,
)
from app.metrics import MetricsRegistry
from app.observability import (
    RequestContextMiddleware,
    configure_logging,
    register_error_handlers,
)
from app.runtime import Runtime, build_runtime
from app.services.client_ip import request_is_https

logger = logging.getLogger(__name__)

# frontend/dist 由 vite build 生成；不存在则纯 API 模式（测试环境）
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def create_app(runtime: Runtime | None = None) -> FastAPI:
    """应用工厂；runtime 为空时按配置构建真实运行时（文件库 + LLM）。"""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        env_settings = runtime.settings if runtime is not None else None
        if env_settings is None:
            from app.config import get_settings

            env_settings = get_settings()
        # 单进程约束：WS/事件总线/后台任务为进程内状态，多 worker 默认直接拒绝启动
        enforce_single_worker(env_settings)
        rt = runtime or _build_runtime()
        app.state.runtime = rt
        configure_logging(rt.settings)
        logger.info(
            "startup version=%s env=%s database=%s",
            __version__,
            rt.settings.env,
            sanitize_database_url(rt.settings.database_url),
        )
        for warning in collect_config_warnings(rt.settings):
            logger.warning("config_warning: %s", warning)
        # 引擎同步层 -> WS 异步广播的桥：绑定事件循环
        rt.ws_notifier.bind_loop(asyncio.get_running_loop())
        # 清扫器后台任务：卡片超时释放 / 有效期放弃 / 临近截止提醒
        # （测试可关闭，避免内存 SQLite 单连接与后台线程并发导致的不确定性）
        sweep_task = None
        if rt.settings.background_sweeper_enabled:
            sweep_task = asyncio.create_task(rt.sweeper.run_forever(interval_seconds=30.0))
        # 真实盯票后台任务（开关启用时）：飞猪现价轮询
        poll_task = None
        if rt.real_flight_poller is not None:
            poll_task = asyncio.create_task(
                rt.real_flight_poller.run_forever(
                    interval_seconds=rt.settings.real_flight_interval_seconds
                )
            )
        yield
        if sweep_task is not None:
            sweep_task.cancel()
        if poll_task is not None:
            poll_task.cancel()

    app = FastAPI(
        title="望航 WingWatch",
        description="实时机票盯守与官方链接购买辅助（先问后买、AI 不代付、全链路可审计）",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.metrics = MetricsRegistry()
    # 传输层优化：响应压缩（API JSON / 静态 JS CSS 均受益）
    app.add_middleware(GZipMiddleware, minimum_size=800)
    # 可观测性/错误信封：请求 ID 追踪 + 访问日志（不记录凭据/查询串）
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)

    @app.middleware("http")
    async def audit_admin_writes(request, call_next):
        """具名管理员写操作归属审计（仅记录认证通过的写请求；不记录请求体/查询串）。"""
        response = await call_next(request)
        actor = getattr(request.state, "admin_actor", None)
        if actor and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            rt_now = getattr(app.state, "runtime", None)
            if rt_now is not None:
                try:
                    rt_now.admin_audit.log(
                        actor=actor,
                        method=request.method,
                        path=request.url.path,
                        status_code=response.status_code,
                    )
                except Exception:  # noqa: BLE001  # 审计写失败不影响响应
                    logger.exception("admin action audit log failed")
        return response

    @app.middleware("http")
    async def release_ai_quota_slots(request, call_next):
        """请求结束释放本次 AI 配额预留（成功/失败/异常都释放）。"""
        try:
            return await call_next(request)
        finally:
            rt_now = getattr(app.state, "runtime", None)
            tokens = getattr(request.state, "ai_quota_tokens", None) or []
            if rt_now is not None:
                for token in tokens:
                    rt_now.ai_quota.release(token)

    @app.middleware("http")
    async def enforce_https(request, call_next):
        """REQUIRE_HTTPS=true 时拒绝明文 HTTP 请求（可信代理的 X-Forwarded-Proto=https 放行）。"""
        rt_now = getattr(app.state, "runtime", None)
        settings_now = getattr(rt_now, "settings", None)
        if settings_now is not None and bool(getattr(settings_now, "require_https", False)):
            peer = request.client.host if request.client else "unknown"
            if not request_is_https(
                request.url.scheme,
                peer,
                request.headers.get("X-Forwarded-Proto"),
                settings_now.trusted_proxies,
            ):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "服务已启用强制 HTTPS（REQUIRE_HTTPS=true），请通过 HTTPS 访问"},
                )
        return await call_next(request)

    app.include_router(health.router)
    app.include_router(admin_auth.router, prefix="/api")
    app.include_router(users.router, prefix="/api")
    app.include_router(orders.router, prefix="/api")
    app.include_router(reminders.router, prefix="/api")
    app.include_router(cards.router, prefix="/api")
    app.include_router(receipts.router, prefix="/api")
    app.include_router(me.router, prefix="/api")
    app.include_router(ai.router, prefix="/api")
    app.include_router(watch.router, prefix="/api")
    app.include_router(agent.router, prefix="/api")
    app.include_router(voice.router, prefix="/api")
    app.include_router(intel.router, prefix="/api")
    app.include_router(calendar_feed.router, prefix="/api")
    app.include_router(shares.router, prefix="/api")
    app.include_router(bots.router, prefix="/api")
    app.include_router(adapters.router, prefix="/api")
    app.include_router(status.router, prefix="/api")
    # 测试运行时专用：演示沙箱/Mock 注入路由仅注入测试夹具，生产入口不挂载
    if runtime is not None:
        app.include_router(sandbox.router, prefix="/api")
        app.include_router(demo.router, prefix="/api", dependencies=[Depends(require_admin)])
    # 管理员端专用：真实巡检查询（需 X-Admin-Token）
    app.include_router(flight.router, prefix="/api", dependencies=[Depends(require_admin)])
    app.include_router(ops.router, prefix="/api", dependencies=[Depends(require_admin)])
    app.include_router(ws.router)

    _mount_spa(app)
    return app


def _mount_spa(app: FastAPI) -> None:
    """前端构建产物存在时挂载单端口静态站点（SPA history 路由回退）。"""
    index_html = FRONTEND_DIST / "index.html"
    if not index_html.exists():
        return

    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    # PWA 根文件（Vite 从 frontend/public 拷贝到 dist 根目录）：manifest、图标、Service Worker 等。
    # 统一挂载 dist 根目录下的所有静态文件，避免新增 PNG 图标/隐私文件时遗漏而落入 SPA fallback。
    pwa_media_types = {
        ".webmanifest": "application/manifest+json",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".ico": "image/x-icon",
        ".js": "application/javascript; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".xml": "application/xml; charset=utf-8",
        ".json": "application/json; charset=utf-8",
    }
    for file_path in sorted(FRONTEND_DIST.iterdir()):
        if not file_path.is_file() or file_path.name == "index.html":
            continue
        media_type = pwa_media_types.get(file_path.suffix.lower())
        if media_type is None:
            media_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"

        def _make_route(path: Path = file_path, mt: str = media_type) -> None:
            @app.get(f"/{path.name}", include_in_schema=False)
            def _pwa_file() -> FileResponse:
                return FileResponse(path, media_type=mt)

        _make_route()

    @app.middleware("http")
    async def asset_cache_headers(request, call_next):
        """带内容哈希的 /assets/* 强缓存一年；index.html 不缓存（发版即生效）。"""
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/assets/") and response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str) -> FileResponse:
        # API 与静态资源各自已有处理器；这里只服务前端路由（/u 用户端、/admin 管理员端）。
        # 带扩展名的资源缺失时必须 404，不能返回 index.html 伪装成功。
        if (
            full_path.startswith(("api/", "assets/", "health", "ready"))
            or Path(full_path).suffix
        ):
            raise HTTPException(status_code=404)
        return FileResponse(index_html)


def _build_runtime() -> Runtime:
    from app.config import get_settings

    settings = get_settings()
    engine = build_engine(settings.database_url)
    init_db(engine)  # 数据库不存在时自动建表
    return build_runtime(
        make_session_factory(engine), settings=settings, with_llm=True
    )


app = create_app()

