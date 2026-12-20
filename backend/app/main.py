"""FastAPI 应用入口。

本地演示（backend/ 目录）：
    conda activate dasai
    uvicorn app.main:app --reload --port 8000

生产装配使用文件库（data/wait4you.db）+ DeepSeek 真实解析；
前端构建产物（frontend/dist）存在时自动挂载为单端口静态站点，
局域网设备直接访问 http://<本机IP>:8000 即可（PC 看板 /board，手机 /m）。
测试通过 create_app(runtime=...) 注入内存库运行时。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import cards, demo, flight, orders, receipts, ws
from app.db import build_engine, init_db, make_session_factory
from app.runtime import Runtime, build_runtime

# frontend/dist 由 vite build 生成；不存在则纯 API 模式（测试环境）
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def create_app(runtime: Runtime | None = None) -> FastAPI:
    """应用工厂；runtime 为空时按配置构建演示运行时（文件库 + LLM）。"""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        rt = runtime or _build_demo_runtime()
        app.state.runtime = rt
        # 引擎同步层 -> WS 异步广播的桥：绑定事件循环
        rt.ws_notifier.bind_loop(asyncio.get_running_loop())
        # 清扫器后台任务：卡片超时释放 / 有效期放弃 / 临近截止提醒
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
        sweep_task.cancel()
        if poll_task is not None:
            poll_task.cancel()

    app = FastAPI(
        title="wait4you · 替你等",
        version="0.2.0",
        lifespan=lifespan,
    )

    app.include_router(orders.router, prefix="/api")
    app.include_router(cards.router, prefix="/api")
    app.include_router(receipts.router, prefix="/api")
    app.include_router(demo.router, prefix="/api")
    app.include_router(flight.router, prefix="/api")
    app.include_router(ws.router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "wait4you"}

    _mount_spa(app)
    return app


def _mount_spa(app: FastAPI) -> None:
    """前端构建产物存在时挂载单端口静态站点（SPA history 路由回退）。"""
    index_html = FRONTEND_DIST / "index.html"
    if not index_html.exists():
        return

    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str) -> FileResponse:
        # API 与静态资源各自已有处理器；这里只服务前端路由（/, /board, /m）
        if full_path.startswith(("api/", "assets/", "health")):
            raise HTTPException(status_code=404)
        return FileResponse(index_html)


def _build_demo_runtime() -> Runtime:
    from app.config import get_settings

    settings = get_settings()
    engine = build_engine(settings.database_url)
    init_db(engine)  # 演示库不存在时自动建表
    return build_runtime(
        make_session_factory(engine), settings=settings, with_llm=True
    )


app = create_app()
