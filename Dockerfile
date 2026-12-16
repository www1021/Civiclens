# Civiclens 多人在线镜像：前端构建 + 后端运行（API 与 worker 共用同一镜像）

# ---------- 阶段 1：前端构建 ----------
FROM node:22-slim AS frontend
WORKDIR /app/frontend
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

# ---------- 阶段 2：后端运行 ----------
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# libgomp1：onnxruntime（RapidOCR / 版面模型）依赖；libglib2.0-0：opencv-headless 依赖；curl：健康检查
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 libglib2.0-0 curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
# 网络抖动可能造成 wheel 下载内容损坏（pip 会对 PyPI 链接做 sha256 校验），失败时重下一次
RUN pip install --retries 10 --timeout 120 -r requirements.txt \
    || pip install --retries 10 --timeout 120 --no-cache-dir -r requirements.txt

COPY . .
COPY --from=frontend /app/frontend/dist ./frontend/dist

RUN mkdir -p /data/upload_jobs /app/outputs/upload_jobs

# 单容器默认单进程；多人在线由 compose 的 api-1/api-2 多实例 + nginx 负载均衡，
# worker-1/worker-2 通过 `python -m server.rq_worker` 消费 Redis/RQ 队列。
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["python", "-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8000"]
