#!/usr/bin/env bash
# inbox0 hosted deploy: Cloud Run service `inbox0` (https://inbox0.smalltech.in) on the shared Cloud SQL instance
# ai-agent-db (database inbox0, role inbox0_app). Cross-repo P15 contract; mirrors sales0/zer0 deploy.sh.
#
#   deploy/deploy.sh                    DRY RUN (default): prints every command, executes nothing, contacts nothing
#   deploy/deploy.sh --apply            runs them
#   deploy/deploy.sh --step deploy      only one step (repeatable): deploy | verify
#   deploy/deploy.sh rollback [REV]     print (or with --apply run) the traffic switch back to a revision
#
# Infra (service accounts, secret containers, database + role, domain mapping) is Terraform's (account0 master plan
# `infra` slice); this script only builds + deploys. Secret VALUES are set by hand in Secret Manager and never read or
# printed here: the service mounts them with --set-secrets (names only are printed). A secret is mounted when it has
# an enabled version; the three required ones must, the rest are optional-if-they-exist.
# Plain settings go into a private temporary env file (never printed); INBOX0_GOOGLE_CLIENT_ID comes from this
# process's environment (GitHub Actions: repository/environment variable). Every optional setting is read as
# INBOX0_<NAME>, falling back to the pre-standard AGENT_<NAME> for one release. INBOX0_VERSION = the short SHA of the
# commit being deployed (GET /health shows it).
# Scaling: max-instances=1 is REQUIRED, not a cost knob — the Zer0 sign-in and mailbox-connect pending state and the
# triage run/event bus live in process memory (single instance; see README "Deploy").
set -euo pipefail

PROJECT="${PROJECT:-ai-agent-boilerplate0}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-inbox0}"
SA="${SA:-inbox0-run@ai-agent-boilerplate0.iam.gserviceaccount.com}"
PUBLIC_URL="${PUBLIC_URL:-https://inbox0.smalltech.in}"   # domain mapping; the run.app URL is disabled
DB_HOST="${DB_HOST:-10.110.112.7}"                        # ai-agent-db private IP (direct VPC egress)
DB_NAME="${DB_NAME:-inbox0}"
DB_USER="${DB_USER:-inbox0_app}"
ZER0_ISSUER="${ZER0_ISSUER:-https://zer0.smalltech.in}"
ZER0_CLIENT_ID="${ZER0_CLIENT_ID:-inbox0}"
LLM_BASE_URL="${LLM_BASE_URL:-https://api.router0.smalltech.in/v1}"

ZER0_REDIRECT_URI="$PUBLIC_URL/auth/zer0/callback"
VERSION="${INBOX0_VERSION:-$(git rev-parse --short HEAD 2>/dev/null || echo dev)}"
MAILBOX_REDIRECT_URI="$PUBLIC_URL/api/mailboxes/oauth/callback"

cd "$(dirname "$0")/.."

APPLY=0
STEPS=()
ACTION="deploy"
ROLLBACK_REV=""
while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1 ;;
    --step) shift; STEPS+=("${1:?--step needs a name}") ;;
    rollback) ACTION="rollback"; if [ $# -gt 1 ] && [[ "$2" != --* ]]; then shift; ROLLBACK_REV="$1"; fi ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done
[ ${#STEPS[@]} -eq 0 ] && STEPS=(deploy verify)

if [ "$APPLY" -eq 1 ]; then echo "# MODE: APPLY (executing)"; else echo "# MODE: DRY RUN (nothing is executed; pass --apply to run)"; fi
echo "# project=$PROJECT region=$REGION service=$SERVICE db=$DB_NAME role=$DB_USER sa=$SA"

run() { echo "\$ $*"; if [ "$APPLY" -eq 1 ]; then eval "$*"; fi; }
note() { echo "# $*"; }

# env var <- Secret Manager secret (contract: p15 "inbox0 env <- secret")
SECRET_PAIRS=(
  "INBOX0_DB_PASSWORD=inbox0-db-password"
  "INBOX0_SECRET_KEY=inbox0-secret-key"
  "INBOX0_LLM_API_KEY=inbox0-llm-api-key"
  "INBOX0_ZER0_CLIENT_SECRET=inbox0-zer0-client-secret"
  "INBOX0_GOOGLE_CLIENT_SECRET=inbox0-google-client-secret"
  "INBOX0_MCP_TOKEN_ZER0=inbox0-mcp-token-zer0"
  "INBOX0_MCP_TOKEN_ACCOUNT0=inbox0-mcp-token-account0"
)
REQUIRED_SECRETS=(inbox0-db-password inbox0-secret-key inbox0-llm-api-key)

# Plain (non-secret) hosted settings. INBOX0_DATABASE_URL is deliberately NOT set: the app composes
# postgresql+psycopg://INBOX0_DB_USER:<INBOX0_DB_PASSWORD>@INBOX0_DB_HOST:INBOX0_DB_PORT/INBOX0_DB_NAME?sslmode=require.
FIXED_ENV=(
  "INBOX0_DB_HOST=$DB_HOST" "INBOX0_DB_PORT=5432" "INBOX0_DB_NAME=$DB_NAME" "INBOX0_DB_USER=$DB_USER"
  "INBOX0_DB_SSLMODE=require"
  "INBOX0_PUBLIC_URL=$PUBLIC_URL"
  "INBOX0_ZER0_ISSUER=$ZER0_ISSUER" "INBOX0_ZER0_CLIENT_ID=$ZER0_CLIENT_ID"
  "INBOX0_GMAIL_READ_ONLY=true"
  "INBOX0_GOOGLE_MAILBOX_REDIRECT_URI=$MAILBOX_REDIRECT_URI"
  "INBOX0_LLM_BASE_URL=$LLM_BASE_URL"
  "INBOX0_LOG_LEVEL=INFO"
  "INBOX0_VERSION=$VERSION"
)
# Taken from this process's environment when set (GitHub variables); never secrets.
# Each is also read from the legacy AGENT_<NAME> when the INBOX0_ name is unset (one release).
OPTIONAL_ENV=(INBOX0_GOOGLE_CLIENT_ID INBOX0_LLM_MODEL INBOX0_ZER0_TENANT INBOX0_ZER0_TENANTS)
if [ -z "${INBOX0_GOOGLE_CLIENT_ID:-}" ] && [ -n "${AGENT_GOOGLE_CLIENT_ID:-}" ]; then
  INBOX0_GOOGLE_CLIENT_ID="$AGENT_GOOGLE_CLIENT_ID"; export INBOX0_GOOGLE_CLIENT_ID
fi

# A secret is usable when it has an enabled version (metadata only; values are never read).
secret_ready() {
  local out
  if out="$(gcloud secrets versions list "$1" --project "$PROJECT" --filter='state=ENABLED' --limit 1 --format='value(name)' 2>/dev/null)"; then
    [ -n "$out" ]
  else
    return 1
  fi
}

ENVFILE="<env-file>"
SECRETS_FLAG="<secrets>"

make_secrets_flag() {  # --apply only: names of the mounted secrets are printed, never values
  local pairs=() missing=() p env name
  for p in "${SECRET_PAIRS[@]}"; do
    env="${p%%=*}"; name="${p#*=}"
    if secret_ready "$name"; then pairs+=("$env=$name:latest"); fi
  done
  for name in "${REQUIRED_SECRETS[@]}"; do
    [[ " ${pairs[*]} " == *"=$name:latest"* ]] || missing+=("$name")
  done
  if [ ${#missing[@]} -gt 0 ]; then
    echo "ERROR: these required Secret Manager secrets have no enabled version: ${missing[*]}" >&2; exit 1
  fi
  SECRETS_FLAG="$(IFS=,; echo "${pairs[*]}")"
  note "secrets mounted (names only): ${SECRETS_FLAG}"
}

make_env_file() {  # private temp file; values are written, never printed
  ENVFILE="$(mktemp)"; chmod 600 "$ENVFILE"; trap 'rm -f "$ENVFILE"' EXIT
  OPTIONAL_NAMES="${OPTIONAL_ENV[*]}" python3 -I - "$ENVFILE" "${FIXED_ENV[@]}" <<'PY'
import json, os, sys
out, pairs = sys.argv[1], sys.argv[2:]
env = dict(p.split("=", 1) for p in pairs)
for k in os.environ.get("OPTIONAL_NAMES", "").split():
    legacy = "AGENT_" + k.removeprefix("INBOX0_")
    value = os.environ.get(k, "") or os.environ.get(legacy, "")
    if value:
        env[k] = value
json.dump(env, open(out, "w"))
PY
}

step_deploy() {
  note "step: deploy (Cloud Build from ./Dockerfile into Artifact Registry repo cloud-run-source-deploy, then Cloud Run)"
  local f
  for f in .gcloudignore .dockerignore; do
    if [ -f "$f" ] && grep -qxF '.env' "$f" && grep -qxF '.env.*' "$f" && grep -qxF '*.db' "$f"; then
      note "ok: $f excludes .env, .env.* and *.db"
    else
      echo "ERROR: $f must exclude .env, .env.* and *.db; refusing to continue" >&2; exit 1
    fi
  done
  note "version: INBOX0_VERSION=$VERSION"
  note "env vars (names only): fixed ${FIXED_ENV[*]%%=*}; optional-from-env ${OPTIONAL_ENV[*]}"
  if [ -z "${INBOX0_GOOGLE_CLIENT_ID:-}" ]; then
    # Without it every Gmail token refresh fails (find_invoices, search_mail, read_mail, mailbox connect) —
    # a deploy that drops it breaks production silently (2026-12-09). CI: set repo variable INBOX0_GOOGLE_CLIENT_ID.
    if [ "$APPLY" -eq 1 ]; then
      echo "ERROR: INBOX0_GOOGLE_CLIENT_ID is not set; refusing to deploy (it would break every Gmail call)" >&2; exit 1
    fi
    note "warning: INBOX0_GOOGLE_CLIENT_ID is not set in this environment: an --apply deploy would be refused"
  fi
  local names=() p
  for p in "${SECRET_PAIRS[@]}"; do names+=("${p#*=}"); done
  note "secrets: required ${REQUIRED_SECRETS[*]}; all candidates ${names[*]} (mounted when they have an enabled version)"
  if [ "$APPLY" -eq 1 ]; then make_secrets_flag; make_env_file
  else note "dry run: Secret Manager is not contacted; --apply resolves which optional secrets have a value"; fi
  note "scaling: max-instances 1 (in-memory OAuth/Zer0 pending state + run event bus), request-based billing (org policy custom.denyInstanceBilling), 1 CPU / 1Gi (WeasyPrint)"
  run "gcloud run deploy $SERVICE --project $PROJECT --region $REGION --source . \\
    --service-account $SA \\
    --allow-unauthenticated --no-default-url --port 8080 \\
    --min-instances 0 --max-instances 1 --cpu-throttling --timeout 900 --concurrency 40 --cpu 1 --memory 1Gi --cpu-boost \\
    --network default --subnet default --vpc-egress private-ranges-only \\
    --startup-probe 'httpGet.path=/api/health,httpGet.port=8080,initialDelaySeconds=5,periodSeconds=10,timeoutSeconds=5,failureThreshold=24' \\
    --env-vars-file \"\$ENVFILE\" --set-secrets \"\$SECRETS_FLAG\""
}

step_verify() {
  note "step: verify (read-only)"
  run "curl -fsS -m 60 $PUBLIC_URL/api/health"
  run "bash scripts/smoke-hosted.sh $PUBLIC_URL"
}

step_rollback() {
  if [ -z "$ROLLBACK_REV" ]; then
    note "rollback: list revisions, then re-run with 'rollback <REVISION>'"
    run "gcloud run revisions list --service $SERVICE --project $PROJECT --region $REGION --limit 5"
  else
    note "rollback: send 100% of traffic to $ROLLBACK_REV (the database is NOT rolled back)"
    run "gcloud run services update-traffic $SERVICE --project $PROJECT --region $REGION --to-revisions $ROLLBACK_REV=100"
  fi
}

if [ "$ACTION" = "rollback" ]; then step_rollback; exit 0; fi
for s in "${STEPS[@]}"; do
  case "$s" in
    deploy) step_deploy ;;
    verify) step_verify ;;
    *) echo "unknown step: $s" >&2; exit 2 ;;
  esac
done
note "register these redirect URIs:"
note "  Zer0 OIDC client '$ZER0_CLIENT_ID' (production Zer0 $ZER0_ISSUER): $ZER0_REDIRECT_URI"
note "  Google OAuth web client (INBOX0_GOOGLE_CLIENT_ID), mailbox connect: $MAILBOX_REDIRECT_URI"
note "done"
