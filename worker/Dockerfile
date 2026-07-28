# uv는 builder에서만 사용하고 최종 Worker 이미지에는 포함하지 않는다.
FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /build
COPY pyproject.toml uv.lock ./

ENV UV_PROJECT_ENVIRONMENT=/opt/venv
RUN uv sync --frozen --no-install-project --only-group ai

FROM python:3.13-slim

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY worker ./worker
COPY shared ./shared

ENV PATH="/opt/venv/bin:$PATH"
CMD ["python", "-u", "-m", "worker.main"]
