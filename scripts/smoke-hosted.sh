#!/usr/bin/env bash
# Post-deploy smoke for a hosted inbox0 (spec/roadmap.md › Phase 5 › Gate).
#
#   ./scripts/smoke-hosted.sh https://inbox0.smalltech.in
#
#   1. GET  /api/health          → 200, ok, data.status=ok, data.db=postgresql
#   2. POST /mcp (no bearer)     → 401
#   3. GET  /auth/zer0/login     → 302 to the production Zer0 (https://zer0.smalltech.in/…), Secure pending cookie
#   4. GET  /health              → 200 {"status":"ok","version":…} (agent standard § Health)
#   5. GET  /auth/google/login   → 404 (sign-in is only through Zer0)
# Read-only: no sign-in, no Gmail, no secret is sent.
set -euo pipefail

URL="${1:?usage: smoke-hosted.sh <base-url>}"
URL="${URL%/}"
ZER0_EXPECTED="${ZER0_EXPECTED:-https://zer0.smalltech.in}"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
fail() { echo "SMOKE FAIL: $*" >&2; exit 1; }

echo "==> GET $URL/api/health"
code="$(curl -sS -m 60 -o "$TMP/health.json" -w '%{http_code}' "$URL/api/health")" || fail "health request failed"
[ "$code" = "200" ] || fail "/api/health returned $code"
python3 -I - "$TMP/health.json" <<'PY' || fail "/api/health body is not ok with db=postgresql"
import json, sys
body = json.load(open(sys.argv[1]))
data = body.get("data") or {}
print(f"    status={data.get('status')} db={data.get('db')} version={data.get('version')} "
      f"gmail_read_only={data.get('gmail_read_only')} zer0={data.get('zer0_issuer_configured')}")
sys.exit(0 if body.get("ok") and data.get("status") == "ok" and data.get("db") == "postgresql" else 1)
PY

echo "==> POST $URL/mcp without a bearer token"
code="$(curl -sS -m 60 -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' \
  --data '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' "$URL/mcp")" || fail "mcp request failed"
[ "$code" = "401" ] || fail "POST /mcp without bearer returned $code (expected 401)"
echo "    401"

echo "==> GET $URL/auth/zer0/login"
code="$(curl -sS -m 60 -o /dev/null -D "$TMP/login.h" -w '%{http_code}' "$URL/auth/zer0/login")" || fail "login request failed"
[ "$code" = "302" ] || fail "/auth/zer0/login returned $code (expected 302)"
location="$(grep -i '^location:' "$TMP/login.h" | head -1 | cut -d' ' -f2- | tr -d '\r')"
case "$location" in
  "$ZER0_EXPECTED"/*) echo "    302 -> ${location%%\?*}" ;;
  *) fail "/auth/zer0/login redirects to '${location%%\?*}', not the production Zer0 $ZER0_EXPECTED" ;;
esac
if [[ "$URL" == https://* ]]; then
  grep -i '^set-cookie:' "$TMP/login.h" | grep -qi 'secure' || fail "pending cookie is not Secure on https"
  echo "    pending cookie: Secure"
fi

echo "==> GET $URL/health"
code="$(curl -sS -m 60 -o "$TMP/std.json" -w '%{http_code}' "$URL/health")" || fail "/health request failed"
[ "$code" = "200" ] || fail "/health returned $code"
python3 -I - "$TMP/std.json" <<'PY' || fail "/health body is not {status: ok, version}"
import json, sys
body = json.load(open(sys.argv[1]))
print(f"    status={body.get('status')} version={body.get('version')}")
sys.exit(0 if body.get("status") == "ok" and body.get("version") else 1)
PY

echo "==> GET $URL/auth/google/login (retired)"
code="$(curl -sS -m 60 -o /dev/null -w '%{http_code}' "$URL/auth/google/login")" || fail "google login request failed"
[ "$code" = "404" ] || fail "/auth/google/login returned $code (expected 404: sign-in is only through Zer0)"
echo "    404"

echo "SMOKE OK: $URL"
