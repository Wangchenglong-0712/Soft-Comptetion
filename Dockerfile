# syntax=docker/dockerfile:1
# 望航 WingWatch 单镜像交付（多阶段：Node 构建前端 → Python 运行时 + dist）
# 本地演示：docker compose up -d --build（8000 端口；数据放命名卷 wingwatch-data）
# 服务器生产部署：docker compose -f docker-compose.prod.yml --env-file .env.production up -d --build（步骤见 README「服务器部署（最终形态，推荐）」与 deploy/ 目录）

FROM node:22-bookworm-slim AS frontend-build
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1
WORKDIR /app
COPY backend/requirements.lock /app/backend/requirements.lock
RUN pip install --no-cache-dir -r /app/backend/requirements.lock
COPY backend/ /app/backend/
COPY --from=frontend-build /app/frontend/dist /app/frontend/dist
RUN useradd --create-home --uid 10001 wingwatch \
    && mkdir -p /app/backend/data \
    && chown -R wingwatch:wingwatch /app/backend
USER wingwatch
WORKDIR /app/backend
EXPOSE 8000
VOLUME ["/app/backend/data"]
# 健康检查走容器内回环并携带可信代理头：生产 REQUIRE_HTTPS=true 时，TRUSTED_PROXIES 含 127.0.0.1 即可通过
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; req=urllib.request.Request('http://127.0.0.1:8000/health', headers={'X-Forwarded-Proto':'https'}); urllib.request.urlopen(req, timeout=3)"
# 单 worker 启动：运行时默认拒绝多 worker（T-06）
CMD ["python", "-X", "utf8", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
