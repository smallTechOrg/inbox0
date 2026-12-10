# Capability: MCP Server (for Zer0 and account0)

## What It Does
Serves inbox0's invoice tools (and, from Phase 6, mail search/read for Zer0) over MCP so Zer0 (Slack) can ask about invoices and account0 can collect a month's
invoice documents on a person's behalf, with every call verified against Zer0 identity contract v1 (section A) and
v1.1 (`act` + `scope`, zer0 `spec/identity.md`).

Part of the GST invoice pack (cross-repo P13; master plan: account0 `spec/roadmap.md` › P12–P16).

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| `Authorization: Bearer <token>` | per-caller MCP token (`INBOX0_MCP_TOKEN_ZER0`, `INBOX0_MCP_TOKEN_ACCOUNT0`) | Zer0 / account0 | yes |
| `X-Zer0-Identity` | JWT (contract A; with `act` + `scope` when account0 calls) | Zer0 / account0 (from Zer0's token exchange) | yes on `tools/call` |
| JSON-RPC 2.0 body | `initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call` | caller | yes |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Tool results: `structuredContent` + the same JSON as text; `isError: true` with a plain reason on refusal/failure | JSON-RPC | caller |
| Log line per call: `sub`, `tenant`, `caller`, `act`, tool, decision, latency | structured log | stdout |

## Tools

Conventions (smallTech agent standard § MCP, SMA-176): date filters `from`/`to` (`to` exclusive), list `limit`
default 20 max 50 with `total` and `truncated`, `url` on every item, `readOnlyHint: true` on every tool (all are
read-only).

| Tool | Arguments | Result | Access |
|---|---|---|---|
| `list_mailboxes` | `limit?` (default 20, max 50) | `mailboxes` [`address`, `purpose`, `status`, `connected_at`, `last_used_at`, `url`], `total`, `truncated`, `url` (dashboard) | viewer; delegated scope `inbox0:invoices.read`; `readOnlyHint: true` |
| `find_invoices` | `from` + `to` (ISO date or date-time, `to` exclusive, ≤ 92 days) — or `month` (`YYYY-MM`) with `days_before?`/`days_after?` (kept for older callers); `timezone?`, `mailboxes?`, `limit?` (default 20, max 50), `page_token?` | `find_id`, `month` (of the window start), `window` {`from`, `to`}, `mailboxes` [`address`, `searched`, `messages_scanned`, `candidates`, `error`], `candidates` [see invoice-finder.md Outputs, plus `url` = the Gmail link], `next_page_token`, `total` (all candidates of the find), `truncated`, `url` | viewer; delegated scope `inbox0:invoices.read`; `readOnlyHint: true` |
| `get_invoice_document` | `mailbox`, `message_id`, and exactly one of `attachment_id` (inbox0's stable part id from `find_invoices`) or `body: true` | `filename`, `mime`, `size`, `sha256`, `data_base64`, `rendered_from_body` (bool), `source` (`attachment` \| `hosted_link` \| `body_render`), `link_host` (host only, or null) | viewer; **delegated-only**: `act.sub` must be `account0` and `scope` must contain `inbox0:invoices.read`; `readOnlyHint: true` |
| `search_mail`, `read_mail` (Phase 6) | see [mail-access](mail-access.md) | see mail-access.md | viewer; **Zer0 only** (Zer0 bearer, no `act`); `readOnlyHint: true` |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Zer0 | discovery + JWKS (cached ≤ 1 h; one refetch on unknown `kid`, at most every 10 s) | tool call refused "inbox0 cannot verify Zer0 identity right now" |
| Gmail / router0 | via [invoice-finder](invoice-finder.md) | per invoice-finder |

## Business Rules
- Transport as tools0 `spec/mcp.md`: `POST /mcp`, Streamable HTTP, stateless, JSON responses only, no batches;
  protocol version echo (`2025-06-18`, `2025-03-26`); `GET /mcp` 405.
- **Bearer → caller**: the token identifies the caller (`zer0` or `account0`), compared in constant time. Missing or
  unknown → HTTP 401 with a JSON-RPC error. A caller whose token setting is empty cannot call.
- **Identity on every `tools/call`** (always required — new endpoint, no legacy mode): RS256 via `INBOX0_ZER0_ISSUER`
  discovery/JWKS, `iss`, `aud` = `inbox0`, `exp`/`iat` (60 s skew, `exp − iat` ≤ 300 s), `typ` = `zer0-identity`,
  `tenant` in `INBOX0_ZER0_TENANTS` (empty = any tenant). The person = inbox0 user with (`zer0_tenant`, `zer0_sub`);
  unknown → tools answer with 0 mailboxes and "Sign in to inbox0 at <url> and connect your mailboxes".
- **Delegation (v1.1)**: with `act`, `act.sub` must equal the bearer's caller and `scope` must contain the tool's scope;
  a subject token whose `linked` is false is refused. Without `act`, the caller must be `zer0`;
  `get_invoice_document` is then refused ("Only account0 can fetch invoice documents").
- Roles: highest of `roles`; every tool needs `viewer`+. No tool changes anything in Gmail.
- A refusal is an `isError: true` result with a plain reason, never a JSON-RPC error. `tools/list` is not filtered.
- `get_invoice_document` results are not logged beyond size/sha256; the bytes never reach logs.
- Result size: `data_base64` ≤ 20 MiB encoded (15 MB raw cap).

## Success Criteria
- [ ] Fake Zer0 issuer tests: valid; wrong `aud`; wrong `iss`; expired (and 60 s skew); bad signature; unknown `kid`
      (one refetch); wrong `typ`; tenant not allowed; no role; `act.sub` ≠ bearer caller; missing scope; no `act` on
      `get_invoice_document`; no header → refused; no bearer → 401.
- [ ] account0's bearer + an `act`-identity with `inbox0:invoices.read` can `find_invoices` and `get_invoice_document`.
- [ ] Zer0's bearer + a plain identity can `find_invoices` (metadata) but not `get_invoice_document`.

> **Assumed:** separate bearer tokens per caller (rather than one shared token) so `act.sub` can be checked against an
> authenticated service, as contract v1.1 C.3 requires.
