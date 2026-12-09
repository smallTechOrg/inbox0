# Capabilities Index

Ground-up redesign, 2026-08. Any capability file not listed here is superseded and
must be deleted.

## Phase 1

| Capability | One line |
|---|---|
| [google-signin](google-signin.md) | Google sign-in + Gmail connection, encrypted tokens, reconnect-not-traceback |
| [inbox-audit](inbox-audit.md) | Fast read-only mini-audit of the INBOX |
| [taxonomy-management](taxonomy-management.md) | Editable per-user categories with per-category rules, seeded defaults |
| [triage-run](triage-run.md) | One manual 50-thread cleaning chunk — batched, header-only, resumable, never-redo |
| [live-activity-feed](live-activity-feed.md) | Streaming plain-English actions, reasoning, progress, cost ticker |
| [run-undo-audit](run-undo-audit.md) | Run timeline cards, one-click whole-run undo, full audit trail |

## Phase 2

| Capability | One line |
|---|---|
| [backlog-drive](backlog-drive.md) | Chunk-by-chunk drive to inbox zero with progress |
| [sender-profiles](sender-profiles.md) | Repeat senders skip the LLM entirely |
| [ledger-search](ledger-search.md) | Searchable per-email decision ledger |
| [category-rules](category-rules.md) | Merge/delete/reassign categories as undoable runs |
| [cost-dashboard](cost-dashboard.md) | Per-run cost cards + cumulative totals |
| [finance-invoices-label](finance-invoices-label.md) | Invoices sub-category + real `Finance/Invoices` Gmail label for account0 (first live write; labels only) |

## Phase 4 — GST invoice pack for account0 (cross-repo P13; master plan account0 `spec/roadmap.md`)

| Capability | One line |
|---|---|
| [zer0-signin](zer0-signin.md) | "Sign in with Google" via Zer0 (contract v1 part B); mailboxes connected separately |
| [multi-mailbox](multi-mailbox.md) | Several Gmail mailboxes per person, each with its own consent; one `primary` for triage |
| [invoice-finder](invoice-finder.md) | Month invoice search across all mailboxes incl. Sent; documents streamed to account0 only, never stored |
| [mcp-server](mcp-server.md) | `list_mailboxes`, `find_invoices`, `get_invoice_document` over MCP; Zer0 identity v1 + v1.1 (`act`, `scope`) |

## Phase 5 — Hosted (cross-repo P15)

Postgres (Cloud SQL) + Cloud Run deploy; no new capability file (architecture.md › Deployment).

## Phase 6 — Mail search & read for Zer0 (SMA-175)

| Capability | One line |
|---|---|
| [mail-access](mail-access.md) | `search_mail` (Gmail query, all mail, metadata) + `read_mail` (one message's text) over MCP for Zer0 only; Mail access log on the dashboard |
