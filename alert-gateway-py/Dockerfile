# syntax=docker/dockerfile:1.7
# 构建阶段用 uv 官方镜像：依赖解析快，且不把 uv 带进运行镜像
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1

WORKDIR /app
COPY requirements.txt .
RUN uv venv /opt/venv && \
    VIRTUAL_ENV=/opt/venv uv pip install -r requirements.txt

FROM python:3.12-slim

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY app.py .

RUN useradd --system --uid 10001 --shell /usr/sbin/nologin appuser
USER 10001
EXPOSE 8080
# 单 worker + 多线程：去重和计数器是进程内状态，多 worker 会各算各的
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", "app:app"]
