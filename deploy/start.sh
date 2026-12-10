#!/usr/bin/env bash
# inbox0 container entrypoint (Cloud Run, spec/architecture.md › Deployment).
#
#   1. alembic upgrade head            (Cloud SQL Postgres; INBOX0_DB_* or INBOX0_DATABASE_URL)
#   2. FastAPI (uvicorn) on 127.0.0.1:$BACKEND_PORT (8001), proxy headers trusted
#   3. wait until GET /api/health answers, THEN start the Next.js standalone server on 0.0.0.0:$PORT (8080),
#      which proxies /api/**, /auth/**, /mcp to the backend (rewrites baked in at image build time)
#   4. SIGTERM/SIGINT are forwarded to both; if either process dies, the other is stopped and the container
#      exits with the dead one's status (Cloud Run then restarts it).
#
# Paths default to the image layout (/app, /app/web) but are overridable so scripts/gate-p15.sh can run this
# same script locally on alternate ports: APP_DIR, WEB_DIR, BACKEND_PORT, PORT, PYTHON, NODE.
set -uo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
WEB_DIR="${WEB_DIR:-$APP_DIR/web}"
BACKEND_PORT="${BACKEND_PORT:-8001}"
PORT="${PORT:-8080}"
PYTHON="${PYTHON:-python}"
NODE="${NODE:-node}"
HEALTH_TIMEOUT_S="${HEALTH_TIMEOUT_S:-120}"

BACKEND_PID=""
WEB_PID=""

log() { echo "[start] $*"; }

stop_all() {
  local sig="${1:-TERM}"
  [ -n "$WEB_PID" ] && kill -"$sig" "$WEB_PID" 2>/dev/null
  [ -n "$BACKEND_PID" ] && kill -"$sig" "$BACKEND_PID" 2>/dev/null
}

on_signal() {
  log "signal received: stopping web + backend"
  stop_all TERM
  wait 2>/dev/null
  exit 0
}
trap on_signal TERM INT

cd "$APP_DIR" || { log "no $APP_DIR"; exit 1; }

log "alembic upgrade head"
"$PYTHON" -m alembic upgrade head || { log "migration failed"; exit 1; }

log "backend: uvicorn on 127.0.0.1:$BACKEND_PORT"
PORT="$BACKEND_PORT" "$PYTHON" -m uvicorn api.app:app --app-dir "$APP_DIR/src" \
  --host 127.0.0.1 --port "$BACKEND_PORT" \
  --proxy-headers --forwarded-allow-ips='*' --timeout-graceful-shutdown 20 &
BACKEND_PID=$!

health_ok() {
  "$PYTHON" - "$BACKEND_PORT" <<'PY' >/dev/null 2>&1
import json, sys, urllib.request
with urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/api/health", timeout=3) as r:
    body = json.load(r)
sys.exit(0 if r.status == 200 and body.get("ok") is not False else 1)
PY
}

deadline=$(( $(date +%s) + HEALTH_TIMEOUT_S ))
until health_ok; do
  if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    wait "$BACKEND_PID"; rc=$?
    log "backend exited during startup (status $rc)"
    exit "$rc"
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    log "backend not healthy after ${HEALTH_TIMEOUT_S}s"
    stop_all TERM; wait 2>/dev/null; exit 1
  fi
  sleep 0.5
done
log "backend healthy"

log "web: Next.js standalone on 0.0.0.0:$PORT"
HOSTNAME=0.0.0.0 PORT="$PORT" NODE_ENV=production "$NODE" "$WEB_DIR/server.js" &
WEB_PID=$!

# Whichever exits first ends the container.
wait -n "$BACKEND_PID" "$WEB_PID"
rc=$?
if kill -0 "$BACKEND_PID" 2>/dev/null; then dead="web"; else dead="backend"; fi
log "$dead exited (status $rc): stopping the other"
stop_all TERM
wait 2>/dev/null
[ "$rc" -eq 0 ] && rc=1   # an unexpected exit is never a success for a long-running service
exit "$rc"
