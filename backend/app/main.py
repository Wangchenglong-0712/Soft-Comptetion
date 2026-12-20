"""FastAPI 应用入口。

本地演示（backend/ 目录）：
    conda activate dasai
    uvicorn app.main:app --reload --port 8000

生产装配使用文件库（data/wait4you.db）+ DeepSeek 真实解析；
测试通过 create_app(runtime=...) 注入内存库运行时。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import cards, demo, orders, receipts, ws
from app.db import build_engine, init_db, make_session_factory
from app.runtime import Runtime, build_runtime
from app.services.ws_notifier import WSNotifier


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
        yield
        sweep_task.cancel()

    app = FastAPI(
        title="wait4you · 替你等",
        version="0.2.0",
        lifespan=lifespan,
    )

    app.include_router(orders.router, prefix="/api")
    app.include_router(cards.router, prefix="/api")
    app.include_router(receipts.router, prefix="/api")
    app.include_router(demo.router, prefix="/api")
    app.include_router(ws.router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "wait4you"}

    return app


def _build_demo_runtime() -> Runtime:
    from app.config import get_settings

    settings = get_settings()
    engine = build_engine(settings.database_url)
    init_db(engine)  # 演示库不存在时自动建表
    return build_runtime(
        make_session_factory(engine), settings=settings, with_llm=True
    )


app = create_app()
