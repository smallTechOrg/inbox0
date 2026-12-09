# Data Model

SQLite (SQLAlchemy 2.x), Postgres-compatible types only. **Every table except
`users` carries `user_id` (FK, indexed); all queries filter by it.** No email body
is stored anywhere; the largest stored text fragment is the ~90-char Gmail snippet.

## Entities

### users
`id` (uuid pk), `email`, `name`, `picture_url`, `created_at`.

### gmail_accounts
`id`, `user_id` (unique), `google_email`, `refresh_token_encrypted`,
`status` (`connected` | `needs_reconnect`), `connected_at`.
Lifecycle: a revoked/failed refresh flips status to `needs_reconnect`; reconnecting
overwrites the token and restores `connected`. Disconnect deletes the row.

### categories
`id`, `user_id`, `name`, `description` (guides the classifier), `rule`
(`label_only` | `label_and_archive`), `gmail_label_id` (nullable, created lazily),
`is_needs_review` (bool — the reserved "Needs review" category, not deletable),
`position`, `created_at`, `parent_id` (nullable self-FK — sub-categories, e.g.
Invoices under Finance), `gmail_label_name` (nullable fixed label override, e.g.
`Finance/Invoices`; default label is `ZI/<name>`), `auto_apply` (bool, default
false — the user's "Apply labels in Gmail" promotion; see architecture.md § Gmail
Write Mode).
Seed defaults per user: Finance (with sub-category Invoices →
`Finance/Invoices`), Newsletters, Notifications, Personal, Shopping, Travel, Needs
review. Migration `0002` adds Invoices for existing users. Rename/merge/delete cascade rules: merge repoints
`thread_decisions.category_id` and relabels in Gmail via a normal audited run-less
mutation set that is itself undoable (Phase 2 depth; Phase 1 supports
rename/add/delete-if-unused and rule edit).

### runs
`id`, `user_id`, `status` (`running` | `completed` | `interrupted` | `undone`),
`trigger` (`clean_chunk`), `chunk_limit`, `started_at`, `finished_at`,
`threads_decided`, `counts_json` (per-category), `llm_calls`, `tokens_in`,
`tokens_out`, `est_cost_usd`, `fallback_events`, `interrupt_reason` (nullable),
`undone_at` (nullable).

### thread_decisions  — the per-thread decision index (never-redo + ledger core)
`id`, `user_id`, `run_id`, `gmail_thread_id` (unique per user), `sender`,
`subject`, `snippet`, `category_id`, `confidence`, `reason` (one line),
`needs_review` (bool), `source` (`llm` | `profile` | `rule`), `undone` (bool),
`decided_at`.
Lifecycle: written before mutations; on run undo, `undone=true` and the row no
longer blocks re-decision (undone threads may be re-triaged by a later run).

### mutations — the audit trail
`id`, `user_id`, `run_id`, `gmail_thread_id`, `action`
(`add_label` | `remove_label` | `remove_inbox` | `restore_inbox`),
`label_name` (nullable), `reason`, `simulated` (bool — true = dry-run, Gmail never
called; undo of a simulated row is also simulated), `applied_at`, `undone_at` (nullable).
Undo = for each non-undone row of the run, newest first, apply the inverse and set
`undone_at`. Inverses: add_label↔remove_label, remove_inbox↔restore_inbox.

### run_events — persisted feed
`id`, `user_id`, `run_id`, `seq`, `type` (`chunk_loaded` | `decision` | `action` |
`fallback` | `cost_tick` | `run_interrupted` | `run_finished` | `undo_*`),
`sentence` (plain English), `detail_json` (reasoning, tokens, etc.), `created_at`.
Enables feed replay on reconnect and the run-card drill-down.

### llm_calls — cost ledger
`id`, `user_id`, `run_id`, `provider` (`nvidia` | `router0`; rows written before the router0 switch may read `gemini`), `model`, `tokens_in`,
`tokens_out`, `latency_ms`, `est_cost_usd`, `was_fallback` (bool), `error`
(nullable), `created_at`. Per-user cumulative totals are aggregates over this table.

### sender_profiles (Phase 2)
`id`, `user_id`, `sender_address`, `category_id`, `hit_count`, `created_from`
(`auto` — N consistent decisions | `manual`), `created_at`.
Auto-created after 3 consistent high-confidence decisions for a sender.
> **Assumed:** threshold 3, editable later; profile deleted if its category is
> deleted.

### inbox_snapshots (mini-audit)
`id`, `user_id`, `total_inbox_threads`, `unread`, `oldest_days`,
`top_senders_json` (top 10: address + count), `category_tab_counts_json`,
`created_at`.

## Phase 4 additions (cross-repo P13) — migration `0003_mailboxes_invoice_finder`

### users (changed)
Adds `zer0_tenant` (nullable), `zer0_sub` (nullable); unique (`zer0_tenant`, `zer0_sub`). Rows from before Zer0
sign-in keep nulls until linked ([zer0-signin](capabilities/zer0-signin.md)).

### gmail_accounts (changed — one row per connected mailbox)
Drops the unique constraint on `user_id`; adds unique (`user_id`, `google_email`), `purpose` (`primary` |
`invoices`), `scopes` (space-separated granted scopes), `last_used_at` (nullable). At most one `primary` per user
(partial unique index). Migration: every existing row becomes `purpose=primary`. Disconnect deletes the row and its
`invoice_candidates`.

### invoice_find_runs (metadata only)
`id`, `user_id`, `month` (`YYYY-MM`), `window_from`, `window_to`, `caller` (`zer0` | `account0` | `dashboard`),
`act_sub` (nullable), `mailboxes_json` (per-mailbox stats), `candidates` (count), `llm_calls`, `created_at`.

### invoice_candidates (metadata only; expires 24 h after creation)
`id`, `user_id`, `find_run_id`, `mailbox`, `message_id`, `thread_id`, `email_date`, `from_addr`, `to_addrs`,
`subject`, `direction_hint` (`sent` | `received`), `tier` (`rule` | `profile` | `llm` | `unscreened`),
`attachments_json` ([{`attachment_id` (MIME part id), `filename`, `mime`, `size`}]), `body_candidate` (bool),
`created_at`. Unique (`find_run_id`, `mailbox`, `message_id`). Rows older than 7 days are deleted on startup and daily.
This is the allowlist `get_invoice_document` checks.

### document_fetches (audit; never bytes)
`id`, `user_id`, `mailbox`, `message_id`, `part` (attachment part id or `body`), `caller`, `act_sub`, `mime`,
`size_bytes`, `sha256`, `outcome` (`ok` | `refused` | `error`), `reason` (nullable), `fetched_at`, `source`
(nullable; `attachment` | `hosted_link` | `body_render` on `ok`), `link_host` (nullable; host only, never a URL —
migration `0004_document_fetch_source`).

### llm_calls (changed)
Adds `purpose` (`triage` | `invoice_finder`, default `triage`) and `routed_provider` (nullable); `run_id` nullable
for finder calls; `provider` = `router0` from Phase 4.

> **Assumed:** candidate metadata (sender, subject, filenames) is the same class of data inbox0 already stores for
> triage, so keeping it 7 days for audit is within the privacy rule; bytes and bodies are never stored.

## Phase 5 (cross-repo P15)
Same schema on PostgreSQL 17 (Cloud SQL); Alembic migrations `0001`–`0003` run unchanged on Postgres.

## Phase 6 additions (SMA-175) — migration `0005_mail_accesses`

### mail_accesses (audit; never a body)
`id`, `user_id`, `tool` (`search_mail` | `read_mail`), `caller`, `act_sub` (nullable), `mailboxes` (comma-separated
addresses searched / the one read, ≤ 1000), `query` (nullable, ≤ 500; the Gmail search string), `message_id`
(nullable), `subject` (nullable, ≤ 300; read only), `result_count` (nullable), `body_chars` (nullable; characters
returned), `truncated` (bool), `outcome` (`ok` | `refused` | `error`), `reason` (nullable), `created_at`.
Indexed (`user_id`, `created_at`).

## Relationships

users 1—1 gmail_accounts; users 1—N categories/runs/thread_decisions/mutations/
run_events/llm_calls/sender_profiles/inbox_snapshots; runs 1—N thread_decisions,
mutations, run_events, llm_calls; categories 1—N thread_decisions, sender_profiles.
Phase 4: users 1—N gmail_accounts (was 1—1), invoice_find_runs, document_fetches; invoice_find_runs 1—N
invoice_candidates. Phase 6: users 1—N mail_accesses.
