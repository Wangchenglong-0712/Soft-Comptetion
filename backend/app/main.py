"""FastAPI 应用入口。

W1 仅提供 /health；委托单/事件/WebSocket 路由随后续周次接入。
本地开发：conda activate dasai 后于 backend/ 目录执行
    uvicorn app.main:app --reload
"""

from fastapi import FastAPI


def create_app() -> FastAPI:
    """应用工厂。"""
    app = FastAPI(title="wait4you · 替你等", version="0.1.0")

    @app.get("/health")
    def health() -> dict[str, str]:
        """存活探针。"""
        return {"status": "ok", "service": "wait4you"}

    return app


app = create_app()
