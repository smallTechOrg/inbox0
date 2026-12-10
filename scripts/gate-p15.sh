#!/usr/bin/env bash
# Phase 5 (cross-repo P15) gate — spec/roadmap.md › Phase 5 › Gate.
#
#   ./scripts/gate-p15.sh                  (HOSTED_URL=https://inbox0.smalltech.in ./scripts/gate-p15.sh after deploy)
#
# 1. fresh local Postgres database inbox0_gate_<hex> (dropped at exit) → uv run alembic upgrade head
# 2. uv run pytest tests/unit tests/integration -q on Postgres (INBOX0_TEST_DATABASE_URL = the gate database's server;
#    the suite creates + drops its own inbox0_test_<hex> databases; real router0 key from .env)
# 3. boot the container's entrypoint (deploy/start.sh) locally on ALT ports — backend 127.0.0.1:8011, Next.js
#    standalone (built in a temp COPY of frontend/, never touching frontend/.next) on :3011 — and check /api/health
#    db=postgresql through the proxy, POST /mcp without bearer → 401, then SIGTERM → both processes exit
# 4. docker build . (or "SKIPPED: docker not installed")
# 5. scripts/smoke-hosted.sh "$HOSTED_URL" only when HOSTED_URL is set
#
# Never binds or stops 8001/3000 (the developer's running servers) and never touches the real `inbox0` database.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BACKEND_PORT=8011
UI_PORT=3011
PGHOST_="${PGHOST:-127.0.0.1}"
PGPORT_="${PGPORT:-5432}"
PGUSER_="${PGUSER:-$(id -un)}"
GATE_DB="inbox0_gate_$(openssl rand -hex 5)"
GATE_URL="postgresql+psycopg://$PGUSER_@$PGHOST_:$PGPORT_/$GATE_DB"

TMP_BASE="${TMPDIR:-/tmp}"
TMP="$(mktemp -d "${TMP_BASE%/}/gate-p15.XXXXXX")"
START_PID=""
START_LOG="$TMP/start.log"
DB_CREATED=0

step() { printf '\n==> [gate-p15] %s\n' "$*"; }
die() { printf '\n!! [gate-p15] %s\n' "$*" >&2; exit 1; }

cleanup() {
  local rc=$?
  set +e
  if [ -n "$START_PID" ] && kill -0 "$START_PID" 2>/dev/null; then
    kill -TERM "$START_PID" 2>/dev/null
    for _ in $(seq 1 60); do kill -0 "$START_PID" 2>/dev/null || break; sleep 0.5; done
    kill -KILL -- "-$START_PID" 2>/dev/null || kill -KILL "$START_PID" 2>/dev/null
  fi
  if [ "$rc" -ne 0 ] && [ -s "$START_LOG" ]; then
    printf '\n----- tail -n 60 start.log -----\n' >&2; tail -n 60 "$START_LOG" >&2
  fi
  if [ "$DB_CREATED" -eq 1 ]; then
    dropdb -h "$PGHOST_" -p "$PGPORT_" -U "$PGUSER_" --if-exists --force "$GATE_DB" \
      && echo "[gate-p15] dropped database $GATE_DB"
  fi
  rm -rf "$TMP"
  if [ "$rc" -ne 0 ]; then printf '\nGATE P15: FAIL (exit %s)\n' "$rc" >&2; fi
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

resolve_pnpm() {
  if pnpm --version >/dev/null 2>&1; then return 0; fi
  for v in 23.11.0 22.16.0; do
    if ASDF_NODEJS_VERSION="$v" pnpm --version >/dev/null 2>&1; then export ASDF_NODEJS_VERSION="$v"; return 0; fi
  done
  die "no working pnpm found (tried default, ASDF_NODEJS_VERSION=23.11.0 / 22.16.0)"
}

port_in_use() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }
for p in "$BACKEND_PORT" "$UI_PORT"; do
  port_in_use "$p" && die "alt port :$p is in use — free it (the gate never touches 8001/3000)"
done

# Explicit env beats .env: nothing below may reach the developer's database or live mailboxes.
unset INBOX0_DATABASE_URL INBOX0_GMAIL_FAKE_DIR DATABASE_URL

# ---------------------------------------------------------------------------
step "1/5 fresh Postgres database $GATE_DB → uv run alembic upgrade head"
createdb -h "$PGHOST_" -p "$PGPORT_" -U "$PGUSER_" "$GATE_DB"
DB_CREATED=1
INBOX0_DATABASE_URL="$GATE_URL" uv run alembic upgrade head
rev="$(INBOX0_DATABASE_URL="$GATE_URL" uv run alembic current 2>/dev/null | tail -1)"
echo "alembic current: $rev"
[[ "$rev" == *"0004_document_fetch_source (head)"* ]] || die "expected head 0004_document_fetch_source, got: $rev"

# ---------------------------------------------------------------------------
step "2/5 uv run pytest tests/unit tests/integration -q (Postgres via INBOX0_TEST_DATABASE_URL)"
INBOX0_TEST_DATABASE_URL="$GATE_URL" uv run pytest tests/unit tests/integration -q -p no:cacheprovider

# ---------------------------------------------------------------------------
step "3/5 boot deploy/start.sh on alt ports (backend :$BACKEND_PORT, UI :$UI_PORT) against $GATE_DB"
resolve_pnpm
echo "pnpm $(pnpm --version) on node $(node --version)"
FE="$TMP/frontend"
rsync -a --exclude .next --exclude test-results --exclude playwright-report frontend/ "$FE/"
[ -d "$FE/node_modules" ] || pnpm --dir "$FE" install --frozen-lockfile
( cd "$FE" && NEXT_OUTPUT=standalone API_ORIGIN="http://127.0.0.1:$BACKEND_PORT" pnpm build >"$TMP/next-build.log" 2>&1 ) \
  || { tail -n 40 "$TMP/next-build.log" >&2; die "standalone build failed"; }
[ -f "$FE/.next/standalone/server.js" ] || die "no .next/standalone/server.js (output: standalone not applied)"
mkdir -p "$FE/.next/standalone/.next"
cp -R "$FE/.next/static" "$FE/.next/standalone/.next/static"
echo "standalone server built: $FE/.next/standalone/server.js"

set -m
INBOX0_DATABASE_URL="$GATE_URL" INBOX0_PUBLIC_URL="http://localhost:$UI_PORT" INBOX0_ZER0_ISSUER="" \
INBOX0_TEST_ISOLATION=1 INBOX0_GMAIL_WRITE_DISABLED=1 \
APP_DIR="$ROOT" WEB_DIR="$FE/.next/standalone" BACKEND_PORT="$BACKEND_PORT" PORT="$UI_PORT" \
PYTHON="$ROOT/.venv/bin/python" NODE="$(command -v node)" \
  bash deploy/start.sh >"$START_LOG" 2>&1 &
START_PID=$!
set +m

ui_up=0
for _ in $(seq 1 240); do
  if curl -fsS -o /dev/null "http://127.0.0.1:$UI_PORT/api/health" 2>/dev/null; then ui_up=1; break; fi
  kill -0 "$START_PID" 2>/dev/null || die "deploy/start.sh exited before the UI came up"
  sleep 0.5
done
[ "$ui_up" -eq 1 ] || die "UI :$UI_PORT did not answer within 120s"
grep -q "\[start\] backend healthy" "$START_LOG" || die "start.sh did not wait for backend health"

check_health() {
  curl -fsS "$1" | python3 -I -c '
import json, sys
b = json.load(sys.stdin)
d = b.get("data") or {}
ok, status, db = b.get("ok"), d.get("status"), d.get("db")
print("    %s: ok=%s status=%s db=%s" % (sys.argv[1], ok, status, db))
sys.exit(0 if ok and db == "postgresql" else 1)' "$1"
}
check_health "http://127.0.0.1:$BACKEND_PORT/api/health" || die "backend /api/health is not db=postgresql"
check_health "http://127.0.0.1:$UI_PORT/api/health" || die "/api/health through the Next proxy is not db=postgresql"
code="$(curl -sS -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' \
  --data '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' "http://127.0.0.1:$UI_PORT/mcp")"
[ "$code" = "401" ] || die "POST /mcp without bearer through the proxy returned $code (expected 401)"
echo "    POST /mcp (no bearer) via :$UI_PORT → 401"
code="$(curl -sS -o /dev/null -w '%{http_code}' "http://127.0.0.1:$UI_PORT/")"
[ "$code" = "200" ] || die "dashboard / returned $code"
echo "    GET / (dashboard) → 200"

echo "    SIGTERM → start.sh"
kill -TERM "$START_PID"
for _ in $(seq 1 60); do kill -0 "$START_PID" 2>/dev/null || break; sleep 0.5; done
kill -0 "$START_PID" 2>/dev/null && die "start.sh did not exit within 30s of SIGTERM"
wait "$START_PID" 2>/dev/null || true
START_PID=""
for p in "$BACKEND_PORT" "$UI_PORT"; do port_in_use "$p" && die ":$p still listening after SIGTERM"; done
echo "    both processes stopped; ports $BACKEND_PORT/$UI_PORT free"

# ---------------------------------------------------------------------------
step "4/5 docker build ."
if command -v docker >/dev/null 2>&1; then
  docker build -t inbox0:gate-p15 .
else
  echo "SKIPPED: docker not installed"
fi

# ---------------------------------------------------------------------------
step "5/5 hosted smoke"
if [ -n "${HOSTED_URL:-}" ]; then
  bash scripts/smoke-hosted.sh "$HOSTED_URL"
else
  echo "SKIPPED: HOSTED_URL not set (after deploy: HOSTED_URL=https://inbox0.smalltech.in ./scripts/gate-p15.sh)"
fi

printf '\nGATE P15: PASS\n'
