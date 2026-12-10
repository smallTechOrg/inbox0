# Architecture

## System Overview

```
Browser (Next.js dashboard, :3000)
   │  REST + SSE (proxied /api → :8001)
   ▼
FastAPI backend (:8001)
   ├─ Auth: Google OAuth (signed session cookie; encrypted refresh tokens)
   ├─ Gmail client: read INBOX threads, add/remove labels (reversible ops only)
   ├─ Triage runner: LangGraph graph (spec/agent.md), one run at a time per user
   ├─ Event bus: per-run SSE stream (feed + progress + cost ticker)
   └─ SQLite (./data/agent.db) — all state, keyed by user_id
LLM: router0 gateway only (router0 does provider failover), hard timeouts
Observability: LangSmith tracing + structured JSON logs (stdout)
```

## Components

- **`src/api/`** — FastAPI routers. Every response is a JSON envelope
  `{ok, data|error}`; errors are human-actionable sentences (never tracebacks).
  A revoked/expired Google token anywhere returns
  `{ok:false, error:{code:"gmail_reconnect", message:"Reconnect Gmail to continue."}}`.
- **`src/channels/gmail/`** — OAuth flow, token store (refresh tokens encrypted with
  `INBOX0_SECRET_KEY`-derived key), thread fetch (INBOX only, newest first,
  metadata-format — never full bodies), label CRUD, mutation executor. Every
  mutation goes through one choke point that (a) writes the audit row first,
  (b) refuses any op that is not `add_label`/`remove_label`/`remove_INBOX`, and
  (c) honors the test-isolation guard (below).
- **`src/llm/`** — one router0 client (`classify_batch()` for triage,
  `complete_json()` for the invoice finder). router0 is OpenAI-compatible and does
  the provider failover itself (see § LLM (Phase 4 / P13 change)). Hard per-call
  timeout (`INBOX0_LLM_TIMEOUT_SECONDS`, default 30s) — a stalled provider is
  impossible by construction. Records every call (provider, routed provider,
  purpose, model, tokens, latency, est. cost) to `llm_calls`.
- **`src/graph/`** — the LangGraph triage graph. See spec/agent.md.
- **`src/events/`** — in-process per-run event bus; events are also persisted as
  `run_events` rows so a reconnecting browser replays the feed.
- **`src/tools/undo.py`** — whole-run undo: replays the run's audit rows in reverse,
  inverting each mutation.
- **`frontend/`** — the single dashboard (spec/ui.md).

## Data Flow (one cleaning chunk)

1. `POST /api/runs` → create (or resume) the run row; runner starts in a background
   task; response returns `run_id` immediately.
2. Runner fetches the next up-to-50 undecided INBOX threads (newest first), skipping
   any `gmail_thread_id` already in `thread_decisions` for this user.
3. Threads are classified in metadata-only batches (≤25/batch); each decision row is
   written before its mutation is applied; each mutation writes an audit row, then
   executes against Gmail; each step emits a feed event.
4. Finalize writes run totals (counts, costs) and emits `run_finished`.
5. `POST /api/runs/{id}/undo` inverts every non-undone audit row, newest first.

## Privacy Boundary (hard rule)

The only fields ever serialized into an LLM prompt: sender address + display name,
subject, `List-Unsubscribe` presence, `Reply-To`, Gmail category tab, thread message
count, has-user-replied flag, the Gmail snippet (~90 chars), and attachment
**metadata** — filename + mime type per attachment (≤10, filenames ≤100 chars). The prompt builder
takes a `ClassifierView` dataclass containing exactly these fields — the body is
unrepresentable in the type. A unit test asserts no other field can reach a prompt.

Attachment metadata is fetched with a Gmail partial-response request
(`threads.get format=full` masked by `fields=messages(id,payload(filename,mimeType,parts(...)))`)
so no body or attachment data is ever transmitted to the backend.

> **Assumed:** a `fields`-masked `format=full` request counts as metadata-only — Gmail
> strips every `body` member server-side; nothing but filenames and mime types arrive.

### Amendment (Phase 4 / cross-repo P13): invoice documents for account0 — narrow exception

The LLM rule above is **unchanged**: no inbox0 LLM prompt ever contains a body, attachment bytes or a rendering.
The "never fetched" rule gets exactly one exception, [invoice-finder](capabilities/invoice-finder.md):

1. **Only invoice candidates** — a (mailbox, message, part) that a `find_invoices` call for the same person returned
   in the last 24 h (`invoice_candidates` row).
2. **Only on account0's request** — MCP `get_invoice_document` with account0's bearer token and an `X-Zer0-Identity`
   carrying `act.sub = account0` and scope `inbox0:invoices.read`, issued by Zer0 only when a tenant admin enabled the
   agent link and the person has roles on both agents.
3. **Streamed, never persisted** — bytes live in process memory for the duration of that one request
   (`src/invoices/documents.py` returns a `bytes` object straight into the MCP response; no DB column, file, cache or
   log line holds them; a scan test asserts this). Only size and SHA-256 are recorded in `document_fetches`.
4. **HTML receipts** — when the candidate has no attachment, the body is fetched and rendered to PDF in memory for
   that request only (remote resources blocked), under the same rules 1–3.
4a. **Hosted invoice links** — for a body candidate only, `src/invoices/documents.py` may hand the already-read HTML
   to `src/invoices/hosted_link.py`, which follows the body's links (manual redirects, ≤ 5 hops, https, no
   cookies/auth, intermediate bodies unread) and downloads a PDF only from allowlisted Stripe hosts
   (`pay.stripe.com/receipts/`, `invoice.stripe.com/i/`; `*.stripe.com` for the PDF download); the PDF obeys rules
   1–3; only the host is logged or audited, never a URL. Any failure falls back to rule 4.
5. **Code-path isolation** — `src/invoices/documents.py` is the only module that may call
   `attachments.get` or read a body; it does not import `src/llm/`, and an import-lint test enforces both.

### Amendment 2 (Phase 6 / SMA-175): mail bodies to Zer0 on request — narrow exception

The inbox0 LLM rule is **still unchanged**: no inbox0 prompt ever contains a body. One more path may read a body and
send it out of inbox0, [mail-access](capabilities/mail-access.md) `read_mail`:

1. **Only to Zer0, only on request** — MCP `read_mail` with Zer0's bearer token and a plain (no `act`) Zer0 identity
   for the person; account0 and delegated identities are refused. Zer0's own model reads the text it receives —
   that is the point of the tool, and the user's explicit decision (2026-12-10).
2. **Only the person's own connected mailboxes** — the person comes from the verified identity; the mailbox must be
   one of theirs.
3. **Streamed, never persisted** — the text lives in memory for that request only; no DB column, file, cache or log
   line holds it. `mail_accesses` records message id, subject, `body_chars` and outcome only (sentinel test).
4. **Code-path isolation** — `src/mail_access/reader.py` is the only other module (besides
   `src/invoices/documents.py`) that may read a body; it does not import `src/llm/` (import-lint test).
5. Search (`search_mail`) is metadata only (the same `fields`-masked read as the invoice finder).

## Invoice finder, MCP and Zer0 (Phase 4 / P13)

```
account0 ──Bearer INBOX0_MCP_TOKEN_ACCOUNT0 + X-Zer0-Identity(aud inbox0, act account0, scope)──┐
Zer0 (Slack) ──Bearer INBOX0_MCP_TOKEN_ZER0 + X-Zer0-Identity(aud inbox0)──────────────────────┤
                                                                                                ▼
                                       POST /mcp  (src/mcp/)  →  identity gate (src/zer0/)
                                                     │
                     find_invoices ──► src/invoices/finder.py ──► Gmail (all connected mailboxes, metadata)
                                                     │                 └─► router0 (metadata-only tier)
                     get_invoice_document ─► src/invoices/documents.py ─► Gmail attachment / body → PDF (memory)
                     search_mail ─► src/mail_access/search.py ─► Gmail q (all mail, metadata)        [Zer0 only]
                     read_mail ───► src/mail_access/reader.py ─► Gmail body → text (memory)          [Zer0 only]
```
- `src/zer0/`: `issuer.py` (discovery + JWKS cache), `tokens.py` (verify A + v1.1), `login.py` (`/auth/zer0/*`).
- `src/mcp/`: `server.py` (JSON-RPC transport as tools0 `spec/mcp.md`), `tools.py` (the three tools).
- `src/invoices/`: `finder.py`, `tiers.py` (rule/profile reuse from the finance-invoices-label code + LLM tier),
  `documents.py`, `render.py` (HTML → PDF), `search_query.py`.
- `src/channels/gmail/`: `oauth.py` gains per-mailbox connect (purpose, PKCE, state); `adapter.py` gains
  `FakeGmailAdapter` (reads `INBOX0_GMAIL_FAKE_DIR/<mailbox>/*.json` + attachment files) used only when
  `INBOX0_GMAIL_FAKE_DIR` is set; refused at startup when `INBOX0_PUBLIC_URL` is https. Fake format (shared with
  account0's P14 gate fixtures): `<dir>/<mailbox>/<message_id>.json` = `{thread_id, labels, date (RFC 3339), from,
  to, subject, snippet, html?, text?, attachments: [{part_id, filename, mime, file}]}` with `file` relative to
  `<dir>/<mailbox>/`. `uv run python -m src.cli seed-fake-mailboxes --tenant <slug> --sub <zer0 sub> --email <addr>`
  creates the user and one `invoices` mailbox per sub-directory (refused unless `INBOX0_GMAIL_FAKE_DIR` is set).
- `src/prompts/invoice_candidate.md`: the metadata-tier prompt (agent.md › Invoice candidate tier).
- `src/mail_access/` (Phase 6): `search.py` (`search_mail`: Gmail `q` per mailbox, per-mailbox paging, metadata via
  `invoices.mail_source`), `reader.py` (`read_mail`: body → text, clipped), `audit.py` (`mail_accesses` rows).

## LLM (Phase 4 / P13 change)

All inbox0 LLM calls go to **router0** only: `INBOX0_LLM_BASE_URL` (default `https://api.router0.smalltech.in/v1`),
`INBOX0_LLM_API_KEY` (an `r0-sk-…` token), `INBOX0_LLM_MODEL` (default `claude-haiku-5-5`). router0 does the provider
failover that the NVIDIA-primary/router0-fallback client did; the direct NVIDIA path is removed. The old
`AGENT_ROUTER0_API_KEY` / `AGENT_ROUTER0_BASE_URL` / `AGENT_ROUTER0_FALLBACK_MODEL` are still read as fallbacks for
one release. `llm_calls.provider` = `router0` with the routed provider from `X-Router0-Provider` in a new
`routed_provider` column. Hard timeout (`INBOX0_LLM_TIMEOUT_SECONDS`) unchanged.
> **Assumed:** the user's "all AI calls via router0" decision supersedes the NVIDIA-primary design and the roadmap
> success criterion about an NVIDIA outage; `CLAUDE.md`'s LLM hard rule carries the same update.

## Deployment (Phase 5 / cross-repo P15)

- Database: PostgreSQL 17 on Cloud SQL `ai-agent-db` (database `inbox0`, user `inbox0_app`) via `INBOX0_DATABASE_URL`
  (`postgresql+psycopg://…`, Secret Manager `inbox0-database-url`); local dev: local Postgres
  (`postgresql+psycopg://localhost/inbox0`). SQLite is dropped; Alembic migrations run on Postgres (the schema already
  uses only Postgres-compatible types); `scripts/sqlite_to_postgres.py` copies an existing `data/agent.db` once.
- No bucket: inbox0 stores no documents.
- Cloud Run service `inbox0` (us-central1, `inbox0.smalltech.in`, no run.app URL), one container: Next.js standalone
  on `$PORT` 8080 proxying `/api/**`, `/auth/**`, `/mcp` to uvicorn on `127.0.0.1:8001`; runtime SA `inbox0-run`;
  CPU always allocated, `max-instances=1` (in-process run/event bus), timeout 900 s. `Dockerfile` (Phase 3's if built, else
  new) with Pango for WeasyPrint; `deploy/deploy.sh` + `.github/workflows/deploy.yml` like sales0.
- Secrets: `inbox0-database-url`, `inbox0-llm-api-key`, `inbox0-zer0-client-secret`, `inbox0-google-client-secret`,
  `inbox0-secret-key` (`INBOX0_SECRET_KEY`), `inbox0-mcp-token-zer0`, `inbox0-mcp-token-account0` (also readable by
  `account0-run`). Terraform: infra repo `product_inbox0.tf`, `platform_sql.tf`, `platform_runtime_accounts.tf`.
- Phase 3's VPS/docker-compose target is superseded by Cloud Run; its Dockerfile is reused.

## New settings (Phase 4–5)

Every setting is `INBOX0_<NAME>` (smallTech agent standard § Settings, SMA-176); the pre-standard `AGENT_<NAME>`
names are read as a fallback for one release (an `INBOX0_` name always wins).

| Env | Default | Meaning |
|---|---|---|
| `INBOX0_PUBLIC_URL` | `http://localhost:3000` | dashboard base for links and redirect URIs |
| `INBOX0_ZER0_ISSUER`, `INBOX0_ZER0_CLIENT_ID` (`inbox0`), `INBOX0_ZER0_CLIENT_SECRET`, `INBOX0_ZER0_TENANT` | unset = no sign-in; allowed only on a developer machine (http loopback `INBOX0_PUBLIC_URL`, not Cloud Run), else the server refuses to start | [zer0-signin](capabilities/zer0-signin.md) |
| `INBOX0_ZER0_TENANTS` | empty = any | tenants allowed on MCP |
| `INBOX0_VERSION` | `dev` | deployed short SHA for `GET /health` (set by `deploy/deploy.sh`) |
| `INBOX0_MCP_TOKEN_ZER0`, `INBOX0_MCP_TOKEN_ACCOUNT0` | empty = that caller cannot call | [mcp-server](capabilities/mcp-server.md) |
| `INBOX0_GOOGLE_MAILBOX_REDIRECT_URI` | `<INBOX0_PUBLIC_URL>/api/mailboxes/oauth/callback` | per-mailbox consent |
| `INBOX0_GMAIL_READ_ONLY` | `false` (smalltech: `true`) | read-only mode: every mailbox (primary too) is connected with `gmail.readonly` only, a primary may be narrowed to it, every mutation is simulated (audited, never sent to Gmail) and the dashboard shows a "Read-only mode" banner. Decided by the user 2026-12-06: inbox0 must not change any mailbox for now. |
| `INBOX0_GMAIL_FAKE_DIR` | unset | tests/gates only |
| `INBOX0_LLM_BASE_URL`, `INBOX0_LLM_API_KEY`, `INBOX0_LLM_MODEL` | router0, —, `claude-haiku-5-5` | LLM |
| `INBOX0_DATABASE_URL` | `sqlite:///./data/agent.db` until Phase 5, then required (Postgres) | DB |
> **Assumed:** inbox0 keeps its existing `INBOX0_` settings prefix (pydantic-settings `env_prefix`), so the
> cross-agent names `<AGENT>_LLM_BASE_URL` etc. are `INBOX0_LLM_BASE_URL` here.

## Gmail Write Mode (Phase 2 slice: finance-invoices-label)

The choke point decides per mutation whether it is **live** or **simulated (dry-run)**:

- `add_label` / `remove_label` are live only when the label belongs to a category the
  user promoted with **Apply labels in Gmail** (`categories.auto_apply=true`).
- `remove_inbox` / `restore_inbox` (archiving) are always simulated in this slice.
- Simulated mutations still write their audit row (`mutations.simulated=true`) before
  "applying", appear in the feed, and are undone without any Gmail call.
- No delete/trash/spam/filter op exists anywhere.

> **Assumed:** this replaces Phase 1's "every mutation is live": labelling is ON only
> for promoted categories, everything else is dry-run, per the account0 brief.

## Test-Isolation Guard

Reuse the repo's proven pattern: the Gmail mutation choke point checks an
environment flag set by `tests/conftest.py`; under tests, mutations are recorded to
the audit trail and returned as applied **without** calling Gmail's write API. Read
paths and LLM calls stay real (keys from `.env`). E2E tests run against a seeded
test user, never the live account's mutations.

## Multi-User Isolation

Every table carries `user_id`; every query filters by the session's user; Gmail
tokens, runs, decisions, taxonomy, profiles, and costs are all per-user. There is no
cross-user code path.
From Phase 4 a user is (Zer0 tenant, Zer0 `sub`); MCP calls resolve the user from the verified identity, never from
arguments, so a call can only reach the asking person's own mailboxes.

## Stack

| Layer | Choice |
|---|---|
| Language | Python 3.12+ (backend), TypeScript (frontend) |
| Agent framework | LangGraph |
| LLM | router0 only (smallTech's OpenAI-compatible LLM gateway; does provider failover) — `INBOX0_LLM_API_KEY`, `INBOX0_LLM_BASE_URL=https://api.router0.smalltech.in/v1`, `INBOX0_LLM_MODEL=claude-haiku-5-5` (legacy `AGENT_ROUTER0_*` read as fallbacks for one release) |
| Backend | FastAPI + uvicorn, port 8001 (`PORT`/`INBOX0_PORT`) |
| Database | SQLite via SQLAlchemy 2.x (`sqlite:///./data/agent.db`); Postgres migration path documented in Phase 3 (`docs/postgres-migration.md`) — schema uses only Postgres-compatible types |
| Frontend | Next.js 15 + React 19, dev port 3000, `/api` proxied to backend |
| Auth | Google OAuth 2.0 (`INBOX0_GOOGLE_CLIENT_ID/SECRET/REDIRECT_URI`), signed session cookie, refresh tokens encrypted at rest |
| Key libraries | `google-auth`/`google-api-python-client` (Gmail), `httpx` (LLM), `sse-starlette` (SSE), `pydantic-settings` |
| Deps | uv (Python), pnpm (frontend) |
| Observability | LangSmith (`LANGCHAIN_TRACING_V2=true`, `LANGCHAIN_API_KEY`) + structured JSON logging (request/response, latency, provider, error) from Phase 1 |
| E2E | Playwright in `tests/e2e/` (Phase 1 deliverable) |

> **Assumed:** SQLite is acceptable for current local hosting per the brief; the
> Postgres path is docs-only until Phase 3.
> **Assumed:** LangSmith tracing is enabled when `LANGCHAIN_API_KEY` is present and
> silently disabled otherwise (structured logs always on).
> **Assumed:** existing proven modules (`src/channels/gmail/*`, `src/llm/*`,
> `src/security/crypto.py`, `src/events/bus.py`, undo machinery, test-isolation
> guard) are reused where they conform to this spec; everything else in `src/` and
> `frontend/` that this spec does not name is deleted.
