# syntax=docker/dockerfile:1

FROM node:22-slim AS web-builder
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS python-builder
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1 \
    UV_PYTHON_DOWNLOADS=0
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project

FROM python:3.12-slim-bookworm
RUN groupadd --system --gid 999 nonroot \
    && useradd --system --gid 999 --uid 999 --create-home nonroot
WORKDIR /app
COPY --from=python-builder --chown=nonroot:nonroot /app/.venv /app/.venv
COPY --chown=nonroot:nonroot twiggy_genie /app/twiggy_genie
COPY --from=web-builder --chown=nonroot:nonroot /web/dist /app/web/dist
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    TWIGGY_INTERNAL_MCP_URL="http://127.0.0.1:8000/mcp"
USER nonroot
EXPOSE 8000
CMD ["uvicorn", "twiggy_genie.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers"]
