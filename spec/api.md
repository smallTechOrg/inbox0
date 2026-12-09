# API

FastAPI, port 8001. Envelope: `{ "ok": true, "data": … }` or
`{ "ok": false, "error": { "code", "message" } }`. Auth: signed session cookie;
unauthenticated → 401 `{code:"signed_out"}`. Any Google token failure →
`{code:"gmail_reconnect", message:"Reconnect Gmail to continue."}` (never a
traceback). All routes are per-session-user scoped.

## Auth & Account (Phase 1)

| Method Path | Does |
|---|---|
| `GET /auth/google/login` | Redirect to Google consent (openid + gmail.modify scopes). |
| `GET /auth/google/callback` | Exchange code, upsert user + gmail_account, set session cookie, redirect to `/`. |
| `POST /api/auth/logout` | Clear session. |
| `GET /api/me` | User + gmail connection status (`connected`/`needs_reconnect`/`none`). |
| `POST /api/gmail/disconnect` | Delete token row. |

> **Assumed:** one consent flow grants both sign-in and Gmail access (single OAuth
> client, `gmail.modify` scope) — no separate "connect Gmail" round trip; the UI's
> "Connect Gmail" state appears only after a `needs_reconnect`.

## Audit & Taxonomy (Phase 1)

| `POST /api/audit` | Run the mini-audit (counts, oldest, top senders, tab mix); returns snapshot. Read-only, <10s. |
| `GET /api/audit/latest` | Latest snapshot. |
| `GET /api/taxonomy` | Categories with rules, ordered. |
| `POST /api/taxonomy` | Add category `{name, description, rule}`. |
| `PATCH /api/taxonomy/{id}` | Rename / edit description / change rule / `auto_apply` ("Apply labels in Gmail"). Invoices' rule is fixed `label_only` (409). Categories carry `parent_id`, `label_name`, `auto_apply`. |
| `DELETE /api/taxonomy/{id}` | Delete (409 if in use in Phase 1; merge target required in Phase 2: `?merge_into=<id>`). "Needs review" not deletable (409). |

## Runs, Feed, Undo (Phase 1)

| `POST /api/runs` | Start (or resume the interrupted) cleaning run, `{chunk_limit?}` default 50. 409-with-active-run_id if already running. Returns `{run_id}`. |
| `GET /api/runs` | Run cards, newest first (status, counts, costs, undo state). |
| `GET /api/runs/{id}` | Card detail + this run's decisions. |
| `GET /api/runs/{id}/events` | SSE: replays persisted `run_events` from `?after_seq`, then live. |
| `POST /api/runs/{id}/undo` | Whole-run undo, **async**: returns `{run_id, undo_started}` immediately (replaying a 50-thread run takes tens of seconds); progress streams as `undo_*` events on the same channel and completion lands as `undone_at` on the run card; 409 if running or already undone. |
| `GET /api/health` | Liveness + config sanity (no secrets) + `gmail_write_mode` (`labels_for_promoted_categories`). |

## Phase 2

| `GET /api/ledger?q=&category=&needs_review=&page=` | Searchable per-email ledger (decision, reason, undo state) over `thread_decisions`. |
| `GET /api/costs` | Per-run cost cards + cumulative totals. |
| `GET /api/profiles` / `POST /api/profiles` / `DELETE /api/profiles/{id}` | Sender profiles. |
| `GET /api/progress` | Inbox-zero progress: remaining undecided INBOX threads vs total. |

## Phase 4 — Zer0 sign-in, mailboxes, invoice finder, MCP (cross-repo P13)

| Method Path | Does |
|---|---|
| `GET /auth/zer0/login` | Redirect to Zer0's `authorization_endpoint` (state, nonce, PKCE S256, `scope=openid email profile`, `tenant` when `AGENT_ZER0_TENANT` is set). 404 `zer0_disabled` when `AGENT_ZER0_ISSUER` is unset. |
| `GET /auth/zer0/callback` | Verify state, exchange code (client_secret_basic), verify ID token, upsert user, set session, redirect `/`. Errors → a page (400/502), never a traceback. |
| `GET /auth/google/login`, `/auth/google/callback` | Unchanged when Zer0 is off; with Zer0 on only if `AGENT_LEGACY_LOGIN=true` (else 404). |
| `GET /api/me` | Adds `zer0: {tenant, sub, roles}` (null in legacy mode) and `mailboxes` (as below); `gmail` status = the primary mailbox. |
| `GET /api/mailboxes` | `[{id, address, purpose, status, connected_at, last_used_at}]` |
| `GET /api/mailboxes/connect?purpose=invoices\|primary&login_hint=` | Redirect to Google consent (per-mailbox; scopes per multi-mailbox.md). |
| `GET /api/mailboxes/oauth/callback` | Exchange code, read the address, upsert the mailbox, redirect `/#mailboxes`. `{code:"mailbox_email_missing"}` / `{code:"oauth_failed"}` shown as a toast. |
| `POST /api/mailboxes/{id}/disconnect` | Revoke + delete. 409 `primary_in_use` while a run is active on it. |
| `GET /api/invoices/find?month=YYYY-MM&page_token=` | Dashboard preview of `find_invoices` (metadata only; `caller=dashboard`). |
| `GET /api/invoices/fetch-log?limit=50` | Recent `document_fetches` rows (who/when/mailbox/subject/filename/size/outcome). |
| `POST /mcp` | MCP server ([mcp-server](capabilities/mcp-server.md)); `GET /mcp` → 405. Not under the session cookie: bearer + `X-Zer0-Identity`. |

`GET /api/health` adds `zer0_issuer_configured`, `mcp_callers` (names with a token set), `llm` (`router0`, model,
key present) and `db` (`sqlite` / `postgresql`).

## Phase 6 — Mail search & read for Zer0 (SMA-175)

| Method Path | Does |
|---|---|
| `GET /api/mail/access-log?limit=50` | Recent `mail_accesses` rows, newest first (1–200): `{created_at, tool, caller, mailboxes, query, message_id, subject, result_count, body_chars, truncated, outcome, reason}`. Never body text. |
| `POST /mcp` | Adds tools `search_mail` and `read_mail` ([mail-access](capabilities/mail-access.md)); Zer0 bearer + plain identity only. |
