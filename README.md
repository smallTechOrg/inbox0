# Zero Inbox Agent

Reads your Gmail, categorises every **thread** (never individual messages), groups the result into
**clusters** so a few hundred threads collapse into ~30 decisions, and shows you exactly why each
decision was made — category, confidence, full reasoning, and which tier decided it.

**Phase 1 is strictly dry-run: nothing in your Gmail is ever changed.**

Built spec-first — the specification in [`spec/`](spec/) is the source of truth. Start with
[`spec/roadmap.md`](spec/roadmap.md).

---

## The overriding guardrail

**An important email must never be missed.** Every trade-off resolves toward keeping mail visible.
Permanent safety invariants:

- **Never delete anything, ever.** No trash, no spam-report. Archive + label only (Phase 2+).
- **Nothing acts without approval** until you explicitly promote a rule to automatic.
- **Full undo** for every mutation (Phase 2).
- **Email bodies are never persisted** to the database — only headers, identifiers, decisions and
  reasoning. Secrets (OTPs, API keys, card numbers, passwords) are redacted *before* anything leaves
  your machine.

---

## Requirements

| Tool | Version |
|------|---------|
| Python | 3.12+ |
| [`uv`](https://docs.astral.sh/uv/) | latest |
| Node | 20+ |
| `pnpm` | 9+ |
| PostgreSQL | 14+ locally (production: Cloud SQL Postgres 17) |

You also need:

1. A **router0 API key** (`r0-sk-…`) — router0 is smallTech's OpenAI-compatible LLM gateway and the
   only LLM provider (it does provider failover itself).
2. A **Google Cloud OAuth client** of your own (see below).

---

## Setup

### 1. Install dependencies

```bash
uv sync
cd frontend && pnpm install && cd ..
pnpm install                       # root: Playwright for the E2E suite
npx playwright install --with-deps chromium
```

### 1b. Create the local Postgres database

inbox0 runs on PostgreSQL (Phase 5). With no database settings at all it uses
`postgresql+psycopg://$USER@127.0.0.1:5432/inbox0`, so locally you only need:

```bash
createdb inbox0
uv run alembic upgrade head          # migrations 0001 … 0004 (head 0004_document_fetch_source)
```

Point it elsewhere with `INBOX0_DATABASE_URL=postgresql+psycopg://user:pass@host:5432/db`. An explicit
`sqlite:///…` URL still works (e.g. an older `.env` with `INBOX0_DATABASE_URL=sqlite:///./zero_inbox.db`).

**Moving an existing SQLite database to Postgres (one-off).** The copy script opens the SQLite file
read-only (it never modifies or deletes it), copies every table in foreign-key order with ids kept and
the encrypted refresh tokens byte-for-byte (never decrypted or printed), skips `alembic_version`,
resets sequences, and prints only per-table row counts. The target must be empty and migrated to the
same revision; the copy is one transaction.

```bash
createdb inbox0
INBOX0_DATABASE_URL=postgresql+psycopg://$USER@127.0.0.1:5432/inbox0 uv run alembic upgrade head
uv run python scripts/sqlite_to_postgres.py --sqlite ./zero_inbox.db \
  --postgres postgresql+psycopg://$USER@127.0.0.1:5432/inbox0
# then drop INBOX0_DATABASE_URL=sqlite:/// from .env (or set it to the Postgres URL)
```

Stop the dev server first (or copy the SQLite file aside) so the copy sees a settled database. Keep the
same `INBOX0_SECRET_KEY`: the copied refresh tokens are encrypted with it.

### 2. Create your Google Cloud OAuth client (test mode)

1. Open <https://console.cloud.google.com/> → create (or pick) a project.
2. **APIs & Services → Library → Gmail API → Enable.**
3. **APIs & Services → OAuth consent screen** → User type **External** → keep the app in
   **Testing** mode → add *your own* Google address under **Test users**.
   (Testing mode is intentional: this is a personal single-user install, so no Google verification
   review is required. Refresh tokens in test mode expire after 7 days — reconnect when prompted.)
4. Add these **scopes**:
   - `https://www.googleapis.com/auth/gmail.readonly`
   - `https://www.googleapis.com/auth/gmail.modify`
   - `https://www.googleapis.com/auth/gmail.settings.basic`
   - `https://www.googleapis.com/auth/gmail.compose`

   Phase 1 only ever issues **read** calls; the write scopes are requested once now so Phase 2 does
   not force a second consent round.
5. **Credentials → Create credentials → OAuth client ID → Web application.**
   Authorised redirect URI: `http://localhost:3000/api/mailboxes/oauth/callback` (mailbox connect; sign-in is Zer0's)
6. Copy the **Client ID** and **Client secret**.

### 3. Configure `.env`

Every setting is `INBOX0_<NAME>`; the old `AGENT_<NAME>` names are still read for one release. Sign-in is only
through Zer0 (`INBOX0_ZER0_*`); with no issuer the server starts only on a developer machine (`INBOX0_PUBLIC_URL`
on `http://localhost`, not on Cloud Run). Public health: `GET /health` → `{"status":"ok","version":"<sha>"}`
(503 `error` when the database is down); `GET /api/health` keeps its detailed shape.

```bash
cp .env.example .env
```

Then fill it in. `.env` is git-ignored and **must never be committed**.

| Variable | Meaning |
|----------|---------|
| `INBOX0_DATABASE_URL` | Postgres URL; empty = `postgresql+psycopg://$USER@127.0.0.1:5432/inbox0` (or composed from `INBOX0_DB_*` when `INBOX0_DB_HOST` is set — hosted) |
| `INBOX0_DB_HOST`, `INBOX0_DB_PORT`, `INBOX0_DB_NAME`, `INBOX0_DB_USER`, `INBOX0_DB_PASSWORD`, `INBOX0_DB_SSLMODE` | hosted only: parts of the Cloud SQL URL (password URL-quoted; from Secret Manager) |
| `INBOX0_TEST_DATABASE_URL` | tests only: a Postgres server the suite creates/drops its throwaway `inbox0_test_<hex>` databases on |
| `INBOX0_GMAIL_READ_ONLY` | `true` = mailboxes connect with `gmail.readonly` only and no Gmail write is ever made (hosted default) |
| `INBOX0_LLM_API_KEY` | your router0 token (legacy `AGENT_LLM_API_KEY` / `AGENT_ROUTER0_API_KEY` still read) |
| `INBOX0_LLM_BASE_URL` | `https://api.router0.smalltech.in/v1` |
| `INBOX0_LLM_MODEL` | `claude-haiku-5-5` |
| `INBOX0_GOOGLE_CLIENT_ID` | from step 2 |
| `INBOX0_GOOGLE_CLIENT_SECRET` | from step 2 |
| `INBOX0_SECRET_KEY` | signs sessions + encrypts stored refresh tokens (see below) |
| `PORT` | `8001` |
| `INBOX0_LOG_LEVEL` | `INFO` |
| `LANGCHAIN_API_KEY` | *optional* — enables LangSmith tracing when present |
| `INBOX0_PUBLIC_URL`, `INBOX0_ZER0_*`, `INBOX0_MCP_TOKEN_*`, `INBOX0_GOOGLE_MAILBOX_REDIRECT_URI`, `INBOX0_GMAIL_FAKE_DIR` | Phase 4 (Zer0 sign-in, mailboxes, invoice finder, MCP) — see `.env.example` |
| `INBOX0_VERSION` | the deployed commit, shown by `GET /health` (set by `deploy/deploy.sh`; `dev` when unset) |

Generate a secret key:

```bash
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

---

## Run it

```bash
uv run alembic upgrade head          # migrate the Postgres database (createdb inbox0 first)
cd frontend && pnpm build && cd ..   # static export into frontend/out
./scripts/run-server.sh              # supervised: FastAPI + static frontend on port 8001
```

**Use `./scripts/run-server.sh`, not a bare `uv run python -m src`.** The wrapper restarts
the server if it ever dies, logging every restart with a timestamp. That matters because the
API reconciles orphaned `running` triage runs on boot — supervised, that repair happens
automatically instead of waiting for someone to notice a dead process. A bare
`uv run python -m src` still works for a one-off foreground run, and it now enables
`faulthandler`, so a native crash dumps every thread's stack instead of ending the log
mid-line.

Open **<http://localhost:8001/app/>** — note the port, the `/app/`, and the **trailing slash**.

Then:

1. Click **Connect Gmail** → the real Google consent screen → approve → you are returned to the
   dashboard showing your connected address.
2. Click **Run triage (200 threads)** → a live progress bar counts threads as they are decided.
3. Sweep the queue: expand a cluster to see its threads; expand a thread to read the full reasoning
   and see the tier badge (`RULE` / `SENDER HISTORY` / `LLM`). Approve or reject a whole cluster.
4. The red **"DRY RUN — nothing in your Gmail has been changed"** banner stays pinned at the top.
   Check Gmail: nothing has moved.

---

## What Phase 1 does — and does not — do

**Real in Phase 1**

- Google OAuth connection to your own mailbox (the OAuth login *is* the dashboard session)
- Thread ingestion of your most recent ~200 inbox threads (headers + a redacted ~200-char snippet)
- Cost-tiered triage: deterministic rules → sender history → batched LLM
- Clustering into ~30 reviewable decisions
- Category, confidence, full reasoning and a **which-tier-fired** badge on every thread
- The **Needs your call** bucket for everything below the confidence floor
- Live run progress; approve / reject recorded in the database
- Structured JSON logging on stdout, plus LangSmith tracing when a key is present

**Not in Phase 1 (labelled `COMING SOON` stubs in the UI — greyed and disabled, never broken)**

Rules view · Chat · Daily digest · Backlog cleanup · VIP list editor · Priorities profile editor ·
Cost panel · Model dropdown · Undo · "Create Gmail filter" · "Draft reply" · Unsubscribe suggestions ·
Stale threads.

**Explicitly not done in Phase 1:** *any* write to Gmail. The Gmail adapter exposes read operations
only; its mutation methods raise `DryRunViolation` if called. Approving a cluster changes a row in
your local database and nothing else.

Phase 2 adds the never-miss safeguards, real archive/label actions and one-click undo. Phase 3 adds
rules, chat, digest, backlog cleanup and the cost panel. See [`spec/roadmap.md`](spec/roadmap.md).

---

## Observability

- **Structured logging is unconditional.** `src/observability/logging.py` configures `structlog` to
  emit one JSON object per event to stdout (timestamp, level, event, latency_ms, and the event's
  fields). Two privacy rules are enforced *in the logging pipeline*, not at call sites: secret-shaped
  fields (`api_key`, `refresh_token`, `client_secret`, cookies, OAuth `code`/`state`, …) render as
  `[REDACTED]`, and email content fields (`body`, `snippet`, …) render as `[OMITTED:body]`. Values
  that *look* like keys (`nvapi-…`, `sk-…`, `ghp_…`, `AKIA…`, `ya29.…`, `lsv2_…`, `GOCSPX-…`) are
  scrubbed even inside free text.
- **LangSmith tracing is opt-in by key presence.** `configure_tracing()` turns tracing on only when
  `LANGCHAIN_API_KEY` is set, sets `LANGCHAIN_TRACING_V2=true` and `LANGCHAIN_PROJECT`, and logs the
  fact — never the key. With no key it disables tracing and says so. `trace_config(run_name, …)`
  produces the `RunnableConfig` fragment (run name, tags, metadata) passed into the LangGraph run.
- One-call startup hook: `from observability import setup_observability`.

---

## Tests

Tests and evals run against the **real** router0 LLM gateway and the **real** Gmail API using the keys
in `.env`. Nothing is stubbed at the integration or E2E level.

**Postgres (the production engine).** Set `INBOX0_TEST_DATABASE_URL` to any database on a Postgres
server you may create databases on; the suite connects to it only to create one fresh, migrated
(`alembic upgrade head`) `inbox0_test_<hex>` database per session (plus one per migration test), and
drops them at the end. The isolation guard refuses any other database, including `inbox0`:

```bash
INBOX0_TEST_DATABASE_URL=postgresql+psycopg://$USER@127.0.0.1:5432/postgres \
  uv run pytest tests/unit tests/integration -q
```

Without `INBOX0_TEST_DATABASE_URL` each test gets a throwaway SQLite file under `tmp_path` (quick local
loop only; CI and `./scripts/gate-p15.sh` always run on Postgres).

### The full Phase 1 gate

```bash
uv run alembic upgrade head && uv run alembic current
uv run pytest tests/unit tests/integration -q
cd frontend && pnpm install && pnpm build && cd ..
./scripts/run-server.sh &         # supervised; serves http://localhost:8001
npx playwright test tests/e2e/ --reporter=line
```

All commands must exit 0, and `alembic current` must print a revision hash rather than a blank line.

### Notes on the suites

- `tests/integration/test_triage_pipeline.py` triages a fixture of **220 real-shaped threads** against
  the live router0 gateway and asserts all 220 have persisted decisions and that cluster
  item-counts sum to 220 — deliberately larger than any plausible sample size.
- `tests/integration/test_gmail_adapter.py` hits the **real Gmail API** with your stored refresh
  token, and **skips loudly (unverified, not passing)** if no mailbox is connected.
- `tests/integration/test_no_body_persisted.py` asserts no `Item`, `Decision` or log row holds body
  text.
- `tests/e2e/` (Playwright, chromium) runs against the **live app on port 8001**. `playwright.config.ts`
  reuses a server already listening on 8001 and otherwise starts `uv run python -m src` itself, so
  the E2E suite needs the database migrated and `frontend/out` built first. The triage journey
  (`tests/e2e/triage.spec.ts`) requires a **connected Gmail account** — Google's consent screen cannot
  be automated — and skips with an explicit reason when none is connected.

Run a single suite:

```bash
uv run pytest tests/unit -q
uv run pytest tests/unit/observability -q
npx playwright test tests/e2e/smoke.spec.ts --reporter=line
```

---

## Deploy (Cloud Run + Cloud SQL, Phase 5)

Hosted at **https://inbox0.smalltech.in**: Cloud Run service `inbox0` (project `ai-agent-boilerplate0`,
`us-central1`, no run.app URL), database `inbox0` / role `inbox0_app` on the shared Cloud SQL instance
`ai-agent-db` (private IP, `sslmode=require`, direct VPC egress). Service account, secret containers,
database/role and domain mapping are Terraform's (account0 master plan, `infra` slice).

- **Image** (`Dockerfile`): one container. `deploy/start.sh` runs `alembic upgrade head`, starts FastAPI
  on `127.0.0.1:8001` (uvicorn `--proxy-headers --forwarded-allow-ips='*'`), waits for `/api/health`, then
  starts the Next.js standalone server on `$PORT` (8080), which proxies `/api/**`, `/auth/**`, `/mcp` to
  the backend. SIGTERM goes to both; if either dies the container exits. WeasyPrint's Pango/HarfBuzz/
  fontconfig and DejaVu/Noto fonts are installed; runs as a non-root user. The frontend's backend
  origin is `API_ORIGIN` (default `http://localhost:8001`; baked in at build time for the standalone
  server: `NEXT_OUTPUT=standalone API_ORIGIN=http://127.0.0.1:8001`).
- **Deploy**: `deploy/deploy.sh` is a dry run by default (prints every command, contacts nothing);
  `deploy/deploy.sh --apply` builds with Cloud Build (`gcloud run deploy --source .`) and deploys;
  `--step deploy|verify`; `rollback [REV]`. GitHub Actions: `.github/workflows/ci.yml` (Postgres 17
  service, pytest unit+integration on Postgres, frontend build) and `deploy.yml` (after green CI on
  `main` or manual; keyless WIF provider `inbox0-github`, deployer `zer0-deployer`, then a health check
  and `scripts/smoke-hosted.sh`).
- **Settings**: plain env `INBOX0_DB_HOST=10.110.112.7 INBOX0_DB_PORT=5432 INBOX0_DB_NAME=inbox0
  INBOX0_DB_USER=inbox0_app INBOX0_DB_SSLMODE=require INBOX0_PUBLIC_URL=https://inbox0.smalltech.in
  INBOX0_ZER0_ISSUER=https://zer0.smalltech.in INBOX0_ZER0_CLIENT_ID=inbox0 INBOX0_GMAIL_READ_ONLY=true
  INBOX0_GOOGLE_MAILBOX_REDIRECT_URI=https://inbox0.smalltech.in/api/mailboxes/oauth/callback`, plus
  `INBOX0_GOOGLE_CLIENT_ID` (GitHub variable). Secrets (Secret Manager, values set by hand, mounted by
  name): `INBOX0_DB_PASSWORD`←`inbox0-db-password`, `INBOX0_SECRET_KEY`←`inbox0-secret-key`,
  `INBOX0_LLM_API_KEY`←`inbox0-llm-api-key` (required); `INBOX0_ZER0_CLIENT_SECRET`←`inbox0-zer0-client-secret`,
  `INBOX0_GOOGLE_CLIENT_SECRET`←`inbox0-google-client-secret`, `INBOX0_MCP_TOKEN_ZER0`←`inbox0-mcp-token-zer0`,
  `INBOX0_MCP_TOKEN_ACCOUNT0`←`inbox0-mcp-token-account0` (mounted when they have a value).
- **Redirect URIs to register**:
  - Zer0 OIDC client `inbox0` (production Zer0): `https://inbox0.smalltech.in/auth/zer0/callback`
  - Google OAuth web client (mailbox connect): `https://inbox0.smalltech.in/api/mailboxes/oauth/callback`
- **One instance only** (`--max-instances 1`, CPU always allocated, timeout 900 s, 1 CPU / 1 GiB): the
  Zer0 sign-in and mailbox-connect pending state and the triage run/event bus live in process memory,
  so a second instance would fail sign-ins that land on the other instance. Keep max-instances at 1
  until that state moves to the database.
- **Cookies** are `Secure` whenever `INBOX0_PUBLIC_URL` is https (or the request arrived with
  `X-Forwarded-Proto: https`) — session, Google state, Zer0 pending and mailbox-connect state alike.
- **Migrating the local data**: `scripts/sqlite_to_postgres.py` (above) works against any target URL.
- **Gate / smoke**: `./scripts/gate-p15.sh` (fresh local Postgres DB → migrations → tests on Postgres →
  boots `deploy/start.sh` on ports 8011/3011 → `docker build .` or `SKIPPED: docker not installed`);
  after a deploy `./scripts/smoke-hosted.sh https://inbox0.smalltech.in` (health `db=postgresql`,
  `POST /mcp` without bearer → 401, `/auth/zer0/login` → 302 to `https://zer0.smalltech.in`).

---

## Layout

```
src/
  api/            FastAPI routes, session cookie, {data,error} envelope
  channels/       ChannelAdapter interface + the Gmail adapter (only impl in v1)
  graph/          LangGraph triage cascade (see spec/agent.md)
  tools/          pure functions: redact, rules, clustering, …
  llm/            LLMClient (router0 only) + llm_calls ledger
  db/             SQLAlchemy 2.0 models + session factory
  domain/         Pydantic domain models
  security/       Fernet encryption of stored refresh tokens
  observability/  structlog JSON logging + LangSmith tracing
frontend/         Next.js 15 static export, mounted by FastAPI at /app
tests/            unit · integration (real APIs) · e2e (Playwright)
spec/             the source of truth
```

---

## Security

- Secrets live only in `.env`, which is git-ignored. Never hard-code or commit a key.
- OAuth refresh tokens are encrypted at rest with Fernet, keyed from `INBOX0_SECRET_KEY`.
- Every `/api/*` route is scoped to the session's `user_id`; returning another user's row is a defect.
- If you rotate `INBOX0_SECRET_KEY`, existing stored tokens become undecryptable — reconnect Gmail.
