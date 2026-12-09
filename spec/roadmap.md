# Zero Inbox — Roadmap

## What It Is

Zero Inbox is a production-grade, multi-user Gmail triage agent. A user signs in with
their real Google account, connects Gmail, and presses one button — **"Clean my
inbox"**. The agent labels the mail in their INBOX into a user-editable taxonomy
(Finance, Newsletters, Notifications, Personal, Needs review, …), applies each
category's rule (label only, or label + archive), and streams every action to a live
feed in plain English. Everything the agent does is reversible with **one click per
run**, and every Gmail mutation is recorded in a full audit trail.

## Who Uses It

- The owner (single-tenant hosting today) and a small set of invited Google OAuth
  test users. Real per-user data isolation from day one.

## Product Principles (binding)

1. **INBOX only.** The agent reads and mutates only threads currently in INBOX.
   Archived mail is never touched.
2. **Gmail is never corruptible.** Only additive/reversible mutations (add label,
   remove INBOX label). One click undoes an entire run. All agent-created state
   (labels, decisions) is fully removable.
3. **Bodies never leave the machine.** No email body is ever sent to any LLM.
   Classification uses sender, subject, headers (List-Unsubscribe, Reply-To), Gmail
   signals (category tab, thread size, has-user-replied), attachment filenames + mime
   types, and the ~90-char Gmail snippet only. *(Narrow amendments: Phase 4 — invoice documents to account0;
   Phase 6 — `read_mail` to Zer0 at the person's request. inbox0's own LLM never sees a body.)*
4. **One coherent surface.** A single dashboard — no screen sprawl.
5. **Manual trigger only.** No schedules, ever.
6. **Resumable, never-redo.** A dead run (rate limit, crash) continues exactly where
   it stopped on the next trigger; a per-thread decision index guarantees work
   already done is never redone.
7. **No stalls, no tracebacks.** Hard per-call timeouts; a revoked token yields a
   "reconnect Gmail" prompt, never a raw error.
8. **Very low cost.** Batched cheap-model calls, sender-profile LLM bypass, per-run
   and cumulative cost visibility.

## Success Criteria

- [ ] A new OAuth test user can sign in, connect Gmail, see a mini-audit, adjust the
      default taxonomy, and clean a 50-thread chunk — first try, no rough edges.
- [ ] Undoing a run restores every affected thread's labels and INBOX state exactly.
- [ ] Zero email bodies appear in any LLM request payload (asserted by test).
- [ ] A run killed mid-chunk resumes without re-deciding any already-decided thread.
- [ ] An NVIDIA outage mid-run is invisible except as a fallback event in the feed;
      the run completes on router0 and returns to NVIDIA when it recovers.
- [ ] Every mutation appears in the ledger with timestamp, reason, and run ID.

## Out of Scope

- Any schedule, cron, autopilot, or background trigger.
- Deep-read escalation, body-content classification, or reply drafting.
- Digest emails, chat-to-rules, proactive assistance, clustering UI, per-thread
  (sub-run) undo granularity, non-Gmail channels, mobile apps.
- Multi-workspace / Google Workspace admin features.

## Phases of Development

### Phase 1 — First clean chunk, first-time-right

**Goal:** Sign in with Google → connect Gmail → fast observable mini-audit → default
taxonomy shown and editable → trigger ONE 50-thread cleaning chunk (newest first)
with a live activity feed → a run card with working whole-run undo. Frontend is the
visually complete single dashboard; ledger search, cost dashboard, and sender-profile
panels are present as clearly-labelled **NON-FUNCTIONAL — coming in Phase 2** stubs.

**Capabilities:** [google-signin](capabilities/google-signin.md),
[inbox-audit](capabilities/inbox-audit.md),
[taxonomy-management](capabilities/taxonomy-management.md),
[triage-run](capabilities/triage-run.md),
[live-activity-feed](capabilities/live-activity-feed.md),
[run-undo-audit](capabilities/run-undo-audit.md)

**Independent slices** (disjoint paths; dependencies marked):

| Slice | Owns | Depends on |
|---|---|---|
| `db-and-domain` | `src/db/models.py`, `src/db/session.py`, `src/domain/` | — |
| `auth-gmail` | `src/api/auth.py`, `src/api/session.py`, `src/channels/gmail/` (oauth, client, mutations, normalize), `src/security/crypto.py` | `db-and-domain` |
| `llm-provider` | `src/llm/` (NVIDIA client, router0 fallback, timeouts, cost accounting) | — |
| `taxonomy-api` | `src/api/taxonomy.py`, `src/db/seed.py` | `db-and-domain` |
| `triage-graph` | `src/graph/` (state, nodes, edges, agent, runner), `src/prompts/classify.md` | `db-and-domain`, `llm-provider` (interfaces only — build against contracts in spec/agent.md, integrate at gate) |
| `runs-undo-api` | `src/api/runs.py`, `src/api/audit.py`, `src/tools/undo.py`, `src/api/events.py` (SSE), `src/events/` | `db-and-domain` |
| `frontend-dashboard` | `frontend/src/app/`, `frontend/src/components/`, `frontend/src/lib/` | — (builds against spec/api.md contracts) |
| `e2e-and-gate-tests` | `tests/unit/`, `tests/integration/`, `tests/e2e/`, `tests/conftest.py` (test-isolation guard) | contracts only |

**Gate (exact, real keys from `.env`, live-Gmail-safe via test-isolation guard):**

```
uv run pytest tests/unit tests/integration -q && pnpm --dir frontend build && pnpm --dir frontend exec playwright test tests/e2e/phase1
```

**How the user tests it:** `uv run python -m src` (backend, port 8001) and
`pnpm --dir frontend dev` (port 3000). Open http://localhost:3000, click "Sign in
with Google", approve Gmail access, watch the mini-audit counts appear, tweak a
category name, press **Clean my inbox**. Expect: a live feed streaming one sentence
per action with expandable reasoning and a cost ticker; on completion a run card with
per-category counts and an **Undo this run** button; clicking it restores Gmail
exactly (verify in Gmail: labels removed, archived threads back in INBOX). The
Ledger, Costs, and Sender profiles panels are visible but labelled "Coming in
Phase 2 — not yet functional" — that is by design, not a bug.

### Phase 2 — Drive to inbox zero, profiles, ledger, costs

**Goal:** Chew through the whole backlog chunk-by-chunk toward inbox zero, with
repeat senders bypassing the LLM, a searchable ledger, deeper per-category rules,
and full cost dashboards — wiring every Phase 1 stub into a real feature.

**First slice (shipped ahead of the rest):** [finance-invoices-label](capabilities/finance-invoices-label.md)
— the Invoices sub-category and the real `Finance/Invoices` Gmail label consumed
read-only by account0. Labels are the only live write; everything else stays dry-run.

**Capabilities:** [backlog-drive](capabilities/backlog-drive.md),
[sender-profiles](capabilities/sender-profiles.md),
[ledger-search](capabilities/ledger-search.md),
[category-rules](capabilities/category-rules.md),
[cost-dashboard](capabilities/cost-dashboard.md)

**Independent slices:**

| Slice | Owns | Depends on |
|---|---|---|
| `backlog-and-profiles` | `src/graph/` additions (progress node, profile-match node), `src/tools/profiles.py`, `src/api/profiles.py` | — |
| `ledger-api` | `src/api/ledger.py` | — |
| `rules-depth` | taxonomy rule engine additions in `src/tools/rules.py`, `src/api/taxonomy.py` merge/rename semantics | — |
| `costs-api` | `src/api/costs.py` | — |
| `frontend-phase2` | dashboard panels replacing the labelled stubs (ledger search, cost cards, profiles, inbox-zero progress) | backend slices' API contracts (spec/api.md, fixed up front) |
| `phase2-tests` | `tests/*/phase2`, `tests/e2e/phase2` | contracts only |

**Gate:**

```
uv run pytest tests/unit tests/integration -q && pnpm --dir frontend exec playwright test tests/e2e/phase2
```

**How the user tests it:** press "Clean my inbox" repeatedly; watch the inbox-zero
progress bar fall chunk by chunk (50–100 threads each, newest first), adjust the
taxonomy between chunks and see the agent adapt; search the ledger for a sender and
see decision/reason/undo state per email; open Costs and see per-run cards (calls,
tokens, est. cost, fallback events) plus cumulative totals; confirm a known repeat
sender (e.g. GitHub) is filed with "sender profile — no LLM call" in the feed.

### Phase 3 — Deploy

**Goal:** `Dockerfile` + `docker-compose.yml` + `docs/deploy.md` for a cheap VPS,
including the documented SQLite→Postgres migration path. No new product capability.

**Slices:** `docker` (Dockerfile, compose, .dockerignore), `deploy-docs`
(`docs/deploy.md`, `docs/postgres-migration.md`) — both independent.

**Gate:**

```
docker compose up -d --build && curl -fsS http://localhost:8001/api/health && pnpm --dir frontend exec playwright test tests/e2e/phase1
```

**How the user tests it:** follow `docs/deploy.md` verbatim on a clean machine; the
full Phase 1 journey works inside the container.

> Phase 3's VPS target is superseded by Phase 5 (Cloud Run); its Dockerfile is reused.

---

The next two phases are part of the **GST invoice pack** across account0, inbox0 and Zer0. Master plan (phase
numbers P12–P16, shared tool/claim/scope names): account0 `spec/roadmap.md` › "GST invoice pack — master cross-repo
plan". Build branch `feature/gst-invoice-pack-20261206-1345-v0.1`.

**Principle amendments (narrow, binding from Phase 4):** (1) *INBOX only* still governs triage; the read-only invoice
finder searches all mail incl. Sent for invoice candidates. (3) *Bodies never leave the machine* still holds for every
LLM; invoice documents (and an HTML receipt rendered to PDF) leave inbox0 **only** to account0, only for candidates,
only with a Zer0-sanctioned delegation, never stored (architecture.md › Privacy Boundary › Amendment). Out of scope
"Multi-workspace / Google Workspace admin features" stays, except multiple mailboxes per person.

### Phase 4 — Invoice finder for account0 (cross-repo P13)

**Goal:** sign in via Zer0, connect several mailboxes (tools@, admin@), preview a month's invoice candidates on the
dashboard, and serve `list_mailboxes` / `find_invoices` / `get_invoice_document` over MCP with Zer0 identity +
`act`/`scope` checks; all LLM calls via router0.

**Capabilities:** [zer0-signin](capabilities/zer0-signin.md), [multi-mailbox](capabilities/multi-mailbox.md),
[invoice-finder](capabilities/invoice-finder.md), [mcp-server](capabilities/mcp-server.md).

**Independent slices** (disjoint paths; dependencies marked):

| Slice | Owns | Depends on |
|---|---|---|
| `db-0003` | `alembic/versions/0003_mailboxes_invoice_finder.py`, `src/db/models.py` (new/changed models) | — |
| `zer0-identity` | `src/zer0/` (issuer, tokens, login), `src/api/auth.py` (Zer0 routes + legacy switch), `tests/unit/zer0/`, `tests/fakes/fake_zer0.py` | `db-0003` (users columns) |
| `mailboxes` | `src/channels/gmail/oauth.py` (per-mailbox connect), `src/channels/gmail/store.py` (many per user), `src/api/mailboxes.py`, `tests/fakes/fake_google_oauth.py` | `db-0003` |
| `fake-gmail` | `src/channels/gmail/adapter.py` (`FakeGmailAdapter` only), `src/cli.py` (`seed-fake-mailboxes`), `tests/fixtures/fake_gmail/` | `db-0003` (for the seed command) |
| `finder` | `src/invoices/{finder,tiers,search_query}.py`, `src/prompts/invoice_candidate.md`, `src/api/invoices.py` | `db-0003`, `fake-gmail` (adapter interface) |
| `documents` | `src/invoices/{documents,render}.py`, `tests/unit/invoices/test_no_persistence.py`, import-lint test | `finder` (candidate table contract only) |
| `mcp` | `src/mcp/{server,tools}.py`, `tests/integration/mcp/` | `zer0-identity` (verifier interface), `finder`/`documents` (function signatures) |
| `llm-router0` | `src/llm/` (router0 only, `AGENT_LLM_*`, `routed_provider`, `purpose`), `src/config/settings.py` LLM fields | — |
| `frontend-p4` | `frontend/src/app/` + `frontend/src/components/` sections 9–11, sign-in button, `tests/e2e/p13/` | API contract (api.md) |
| `gate-p13` | `scripts/gate-p13.sh`, `tests/integration/p13/test_router0_live.py`, `tests/live/test_invoice_finder_live.py` | contracts only |

**Gate (exact; real router0 key from `.env`, live Gmail untouched):**

```
./scripts/gate-p13.sh
```
= `uv run alembic upgrade head` on a fresh temp SQLite DB → `uv run pytest tests/unit tests/integration -q` (fake
Zer0 issuer: every contract A + v1.1 case and the sign-in cases; fake Google OAuth: two mailboxes; fake Gmail: the
finder returns exactly the expected candidates for 2026-11 incl. Sent and an HTML receipt; `get_invoice_document`
bytes' sha256 = fixture and nothing persisted; refusal cases; payload spy) → `uv run pytest
tests/integration/p13/test_router0_live.py -q` (one **real** router0 call of the invoice-candidate tier on fixture
metadata, asserting the JSON verdicts for an obvious invoice and an obvious newsletter) → `pnpm --dir frontend build`
→ `pnpm --dir frontend exec playwright test tests/e2e/p13` (live server with fake Gmail: Mailboxes shows 2 rows,
Invoice finder for 2026-11 shows the expected subjects and counts).

**Live check (after the user connects real mailboxes):** `INBOX0_LIVE_FINDER=1 INBOX0_LIVE_USER=<your email> uv run
pytest tests/live/test_invoice_finder_live.py -q` — runs `find_invoices` for last month on the real mailboxes
(read-only), asserts every connected mailbox reports `searched=true` without error and ≥ 1 candidate overall, and
prints the per-mailbox counts; it fetches no document.

**How the user tests it:** run inbox0 with `AGENT_ZER0_*` pointing at a local Zer0 (or leave them unset to use the
legacy Google sign-in) → open http://localhost:3000 → Sign in → **Mailboxes** → **Connect another mailbox (for
invoices)** → pick tools@smalltech.in, consent → repeat for admin@smalltech.in → **Invoice finder** → November 2026 →
**Find invoices**: per-mailbox counts and a table incl. sent sales invoices. **Invoice access log** stays empty until
account0 collects (cross-repo P14).

### Phase 5 — Hosted on Cloud Run with Postgres (cross-repo P15)

**Goal:** inbox0 at https://inbox0.smalltech.in on Cloud Run + Cloud SQL, signed in via production Zer0, MCP
registered in Zer0. Slices: `postgres` (`AGENT_DATABASE_URL`, psycopg dep, `scripts/sqlite_to_postgres.py`, tests
on Postgres via `AGENT_TEST_DATABASE_URL`), `deploy` (`Dockerfile` with Pango, `deploy/deploy.sh`,
`.github/workflows/{ci,deploy}.yml`, `deploy/start.sh`), infra (`product_inbox0.tf` etc., owned by the account0
master plan's `infra` slice).

**Gate:** `./scripts/gate-p15.sh` = `uv run alembic upgrade head` against a fresh local Postgres database
(`AGENT_TEST_DATABASE_URL`) → `uv run pytest tests/unit tests/integration -q` on Postgres → `docker build .` → after
deploy `./scripts/smoke-hosted.sh https://inbox0.smalltech.in` (`/api/health` ok with `db=postgresql`, `POST /mcp`
without bearer → 401, `/auth/zer0/login` → 302 to the production Zer0).

**How the user tests it:** open https://inbox0.smalltech.in → Sign in with Google → connect tools@ and admin@ →
Invoice finder for last month shows candidates; then account0's Collect month (account0 roadmap P15).

### Phase 6 — Mail search & read for Zer0 (SMA-175)

**Goal:** a person asks Zer0 in Slack to find and read their mail; Zer0 calls inbox0's `search_mail` (Gmail search
syntax across all connected mailboxes, metadata) and `read_mail` (one message's text) over MCP. Zer0 only. The
dashboard gains a read-only **Mail access log**.

**Principle amendment (narrow, binding from Phase 6):** (3) *Bodies never leave the machine* — inbox0's own LLM still
never sees a body; a body may leave inbox0 only in a `read_mail` response to Zer0 for the person's own mailbox, never
stored (architecture.md › Privacy Boundary › Amendment 2).

**Capabilities:** [mail-access](capabilities/mail-access.md).

**Slices** (disjoint paths):

| Slice | Owns | Depends on |
|---|---|---|
| `db-0005` | `alembic/versions/0005_mail_accesses.py`, `src/db/models.py` (`MailAccess`) | — |
| `mail-access` | `src/mail_access/`, `src/mcp/tools.py` + `server.py` (two tools, Zer0-only policy), `src/api/mail.py`, `tests/integration/mail_access/`, isolation-test update | `db-0005` |
| `frontend-p6` | `frontend/src/components/MailAccessLog.tsx`, `lib/api.ts`/`types.ts`, Dashboard §12, honesty band, `tests/e2e/p13/mail-access-log.spec.ts` | API contract |

**Gate:**

```
uv run pytest tests/unit tests/integration -q && pnpm --dir frontend build && ./scripts/gate-p13.sh
```
(gate-p13 runs the full suite, the live router0 call and the p13 Playwright folder, which now includes the Mail
access log spec.)

**How the user tests it:** deploy, then in Slack ask Zer0 "search my mail for invoices from Cloudnine last month" →
Zer0 lists matches with mailbox/date/subject; ask "read the latest one" → Zer0 quotes the email. Open the dashboard →
**Mail access log** shows the search (query, mailboxes, result count) and the read (subject, characters returned).

### Later — Persistent mail index (requested 2026-12-06, not scheduled)

- Goal: classify each email once. A per-message index (metadata, category, one-line summary from metadata only —
  never bodies), kept per mailbox and updated incrementally with the Gmail History API (`historyId`), so a run only
  classifies mail that arrived since the last sync.
- `find_invoices` and the triage run read candidates from the index instead of re-scanning the window; a repeat
  find for a month becomes a DB query with zero LLM calls for mail already seen.
- Retention and privacy to decide with the user: today invoice candidates expire after 24 h because account0 is the
  system of record (it keeps every collected invoice, its source and the collection run permanently).
- Gate to be specified when scheduled.
