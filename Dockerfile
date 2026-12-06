# inbox0 hosted image (Cloud Run service `inbox0`, spec/architecture.md › Deployment).
# One container: Next.js standalone server on $PORT (8080) proxying /api/**, /auth/**, /mcp to FastAPI on
# 127.0.0.1:8001; deploy/start.sh runs `alembic upgrade head` first. WeasyPrint needs Pango/HarfBuzz/fontconfig.

# --- 1. dashboard: Next.js standalone build -----------------------------------------------------------
FROM node:22-bookworm-slim AS web
ENV NEXT_TELEMETRY_DISABLED=1 CI=1
RUN corepack enable && corepack prepare pnpm@10.9.0 --activate
WORKDIR /web
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
# Rewrites are resolved at build time for the standalone server: bake in the in-container backend origin.
ENV NEXT_OUTPUT=standalone API_ORIGIN=http://127.0.0.1:8001
RUN pnpm build && test -f .next/standalone/server.js

# --- 2. python dependencies (uv, frozen lock, no dev extras) --------------------------------------------
FROM python:3.12-slim-bookworm AS py
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# --- 3. runtime -----------------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libpango-1.0-0 libpangoft2-1.0-0 libpangocairo-1.0-0 libharfbuzz0b libharfbuzz-subset0 \
      libfontconfig1 libfreetype6 fonts-dejavu-core fonts-noto-core libstdc++6 ca-certificates \
 && rm -rf /var/lib/apt/lists/*
# Node runtime for the Next.js server (same Debian release as the build stage).
COPY --from=web /usr/local/bin/node /usr/local/bin/node
RUN useradd --system --uid 10001 --home-dir /app inbox0 && mkdir -p /tmp/inbox0-cache && chown inbox0 /tmp/inbox0-cache
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONFAULTHANDLER=1 \
    PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src \
    XDG_CACHE_HOME=/tmp/inbox0-cache \
    NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 \
    PORT=8080 BACKEND_PORT=8001 APP_DIR=/app WEB_DIR=/app/web
WORKDIR /app
COPY --from=py /app/.venv /app/.venv
COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
COPY deploy/start.sh ./deploy/start.sh
COPY --from=web /web/.next/standalone ./web
COPY --from=web /web/.next/static ./web/.next/static
RUN chmod 0755 /app/deploy/start.sh
USER inbox0
EXPOSE 8080
CMD ["/app/deploy/start.sh"]
