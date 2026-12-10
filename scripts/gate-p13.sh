#!/usr/bin/env bash
# Phase 4 (cross-repo P13) gate — spec/roadmap.md › Phase 4 › Gate.
#
#   ./scripts/gate-p13.sh
#
# 1. alembic upgrade head on a fresh temp SQLite DB
# 2. uv run pytest tests/unit tests/integration -q          (real router0 key from .env)
# 3. uv run pytest tests/integration/p13/test_router0_live.py -q   (one real router0 call)
# 4. pnpm --dir frontend build
# 5. live stack (backend :8001 on the temp DB + fake Gmail, built frontend :3000),
#    seeded fake user + minted session →
#    pnpm --dir frontend exec playwright test tests/e2e/p13
#
# Live Gmail is never touched: the backend runs with INBOX0_GMAIL_FAKE_DIR (fake
# mailboxes), INBOX0_TEST_ISOLATION=1 and INBOX0_GMAIL_WRITE_DISABLED=1. Secrets come
# from the repo-root .env (loaded by pydantic-settings); explicit env vars set here
# override .env values. Both servers are killed (process groups) on exit.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BACKEND_PORT=8001
FRONTEND_PORT=3000

TMP_BASE="${TMPDIR:-/tmp}"
TMP="$(mktemp -d "${TMP_BASE%/}/gate-p13.XXXXXX")"
BACKEND_PID=""
FRONTEND_PID=""
BACKEND_LOG="$TMP/backend.log"
FRONTEND_LOG="$TMP/frontend.log"

step() { printf '\n==> [gate-p13] %s\n' "$*"; }
die() { printf '\n!! [gate-p13] %s\n' "$*" >&2; exit 1; }

kill_group() {
  # Kill a process group led by $1 (started via set -m), then the pid itself.
  local pid="$1"
  [ -n "$pid" ] || return 0
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 50); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.1
    done
    kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
  fi
}

print_logs() {
  for f in "$BACKEND_LOG" "$FRONTEND_LOG"; do
    if [ -s "$f" ]; then
      printf '\n----- tail -n 60 %s -----\n' "$(basename "$f")" >&2
      tail -n 60 "$f" >&2 || true
    fi
  done
}

cleanup() {
  local rc=$?
  set +e
  if [ "$rc" -ne 0 ]; then
    print_logs
    printf '\nGATE P13: FAIL (exit %s)\n' "$rc" >&2
  fi
  kill_group "$FRONTEND_PID"
  kill_group "$BACKEND_PID"
  rm -rf "$TMP"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ---------------------------------------------------------------------------
# pnpm: the default node's corepack pnpm is broken on some machines (asdf with no
# global nodejs version). Prefer a working `pnpm`; otherwise pin asdf to a node
# that ships one.
# ---------------------------------------------------------------------------
resolve_pnpm() {
  if pnpm --version >/dev/null 2>&1; then return 0; fi
  for v in 23.11.0 22.16.0; do
    if ASDF_NODEJS_VERSION="$v" pnpm --version >/dev/null 2>&1; then
      export ASDF_NODEJS_VERSION="$v"
      return 0
    fi
  done
  die "no working pnpm found (tried default, ASDF_NODEJS_VERSION=23.11.0 / 22.16.0)"
}

port_in_use() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }

wait_for_url() {
  # wait_for_url <url> <seconds> <pid> <name>
  local url="$1" secs="$2" pid="$3" name="$4"
  for _ in $(seq 1 "$((secs * 2))"); do
    if curl -fsS -o /dev/null "$url" 2>/dev/null; then return 0; fi
    kill -0 "$pid" 2>/dev/null || die "$name exited before $url came up"
    sleep 0.5
  done
  die "$name did not answer $url within ${secs}s"
}

check_ports() {
  local p
  for p in "$BACKEND_PORT" "$FRONTEND_PORT"; do
    if port_in_use "$p"; then
      lsof -nP -iTCP:"$p" -sTCP:LISTEN >&2 || true
      die "port :$p is already in use — stop that server first (the gate starts its own backend/frontend with the fake-Gmail env; reusing a dev server would test the wrong DB)"
    fi
  done
}

# Fail fast, before minutes of pytest, if the e2e ports are taken.
check_ports

DB_URL="sqlite:///$TMP/gate.db"

# Environment shared by alembic, the seed/mint CLI and the backend. Explicit env
# vars beat the repo-root .env in pydantic-settings, so the live DB/mailboxes in
# .env are never reached. Zer0 is unset (legacy sign-in; the session is minted).
export INBOX0_DATABASE_URL="$DB_URL"
export INBOX0_GMAIL_FAKE_DIR="$ROOT/tests/fixtures/fake_gmail"
export INBOX0_TEST_ISOLATION=1
export INBOX0_GMAIL_WRITE_DISABLED=1
export INBOX0_PUBLIC_URL="http://localhost:$FRONTEND_PORT"
export INBOX0_ZER0_ISSUER=""
export PORT="$BACKEND_PORT"

# ---------------------------------------------------------------------------
step "1/5 alembic upgrade head on a fresh temp SQLite DB ($TMP/gate.db)"
uv run alembic upgrade head
[ -s "$TMP/gate.db" ] || die "alembic did not create $TMP/gate.db — INBOX0_DATABASE_URL was not honoured"
uv run alembic current

# ---------------------------------------------------------------------------
# The suite's conftest binds every test to its own tmp DB; the variables above
# do not leak into it in any meaningful way, but unset the fake-Gmail switch so
# integration tests that build their own settings see the default (real-source)
# configuration exactly as on a developer machine.
step "2/5 uv run pytest tests/unit tests/integration -q"
env -u INBOX0_GMAIL_FAKE_DIR -u INBOX0_DATABASE_URL -u INBOX0_PUBLIC_URL -u INBOX0_ZER0_ISSUER \
    -u INBOX0_GMAIL_WRITE_DISABLED -u PORT \
  uv run pytest tests/unit tests/integration -q \
    --deselect tests/integration/p13/test_router0_live.py

step "3/5 uv run pytest tests/integration/p13/test_router0_live.py -q (real router0 call)"
env -u INBOX0_GMAIL_FAKE_DIR -u INBOX0_DATABASE_URL -u INBOX0_PUBLIC_URL -u INBOX0_ZER0_ISSUER \
    -u INBOX0_GMAIL_WRITE_DISABLED -u PORT \
  uv run pytest tests/integration/p13/test_router0_live.py -q

# ---------------------------------------------------------------------------
step "4/5 pnpm --dir frontend build"
resolve_pnpm
echo "pnpm $(pnpm --version) on node $(node --version 2>/dev/null || echo '?')${ASDF_NODEJS_VERSION:+ (ASDF_NODEJS_VERSION=$ASDF_NODEJS_VERSION)}"
if [ ! -d frontend/node_modules ]; then
  pnpm --dir frontend install --frozen-lockfile
fi
pnpm --dir frontend build
pnpm --dir frontend exec playwright install chromium

# ---------------------------------------------------------------------------
step "5/5 live stack (fake Gmail) + playwright tests/e2e/p13"
check_ports

echo "seeding fake mailboxes (tenant=acme sub=u_gate email=gate@acme.test)"
uv run python -m src.cli seed-fake-mailboxes --tenant acme --sub u_gate --email gate@acme.test
ZI_SESSION="$(uv run python -m src.cli mint-session --sub u_gate --tenant acme)"
[ -n "$ZI_SESSION" ] || die "mint-session printed nothing"

# set -m: each background job leads its own process group, so the trap can kill
# uvicorn / next (and their children) as a group.
set -m
uv run python -m src >"$BACKEND_LOG" 2>&1 &
BACKEND_PID=$!
PORT="$FRONTEND_PORT" API_ORIGIN="http://localhost:$BACKEND_PORT" \
  pnpm --dir frontend start --port "$FRONTEND_PORT" >"$FRONTEND_LOG" 2>&1 &
FRONTEND_PID=$!
set +m
echo "backend pid $BACKEND_PID (log $BACKEND_LOG), frontend pid $FRONTEND_PID (log $FRONTEND_LOG)"

wait_for_url "http://localhost:$BACKEND_PORT/api/health" 90 "$BACKEND_PID" "backend"
wait_for_url "http://localhost:$FRONTEND_PORT" 90 "$FRONTEND_PID" "frontend"
echo "both servers up"

# playwright.config.ts webServer entries have reuseExistingServer: true and the
# same URLs, so they reuse these two servers instead of spawning a dev stack.
ZI_REQUIRE_SESSION=1 ZI_SESSION="$ZI_SESSION" \
  pnpm --dir frontend exec playwright test tests/e2e/p13

printf '\nGATE P13: PASS\n'
