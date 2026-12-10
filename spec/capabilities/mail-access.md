# Capability: Mail Search & Read for Zer0

## What It Does
Lets Zer0 (Slack) search all of the asking person's connected mailboxes with Gmail's own search syntax and read
one email's text, so a person can ask Zer0 things like "find the AWS billing emails from last month and tell me
what changed". Exposed **only over MCP** and **only to Zer0** (no account0, no dashboard search box). The dashboard
shows a read-only **Mail access log** of every search and read.

Tracked as Linear SMA-175. Phase 6 in [roadmap](../roadmap.md).

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| `search_mail` args: `query` (Gmail search syntax, 1–500 chars), `mailboxes?` (addresses; default all connected), `from?`/`to?` (ISO date or date-time, `to` exclusive; dates in `timezone?`, default Asia/Kolkata; added to the query as `after:`/`before:` epoch seconds), `limit?` (messages per page over all mailboxes, default 20, max 50, spread evenly per mailbox), `max_results?` (deprecated: per mailbox, 1–25), `page_token?` | MCP `tools/call` | Zer0 | `query` |
| `read_mail` args: `mailbox`, `message_id`, `max_chars?` (1 000–100 000, default 20 000) | MCP `tools/call` | Zer0 | `mailbox`, `message_id` |
| Zer0 bearer + plain `X-Zer0-Identity` (no `act`) | headers | Zer0 | yes |

## Outputs
| Output | Type | Destination |
|---|---|---|
| `search_mail` → `query`, `mailboxes` [`address`, `searched`, `results`, `error`], `messages` [`mailbox`, `message_id`, `thread_id`, `date`, `from`, `to`, `subject`, `snippet`, `labels`, `attachments` [`filename`, `mime`, `size`], `url` (Gmail link)], `next_page_token`, `total` (Gmail's estimate), `truncated`, `url` | MCP result | Zer0 |
| `read_mail` → `mailbox`, `message_id`, `thread_id`, `date`, `from`, `to`, `cc`, `subject`, `labels`, `attachments` [`filename`, `mime`, `size`], `body_text`, `body_format` (`text` \| `html_as_text` \| `none`), `body_chars` (full length), `truncated` (bool) | MCP result | Zer0 |
| One `mail_accesses` row per call (never a body) | DB | Mail access log |
| `GET /api/mail/access-log` rows | JSON | dashboard §12 |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Gmail | `users.messages.list` (`q`, `includeSpamTrash=false`, `maxResults`, `pageToken`) + `users.messages.get` `format=full` masked by `fields` (metadata only) per hit | per mailbox: `searched=false`, `error` = `needs_reconnect` \| `rate_limited` \| `gmail_error`; other mailboxes still answer |
| Gmail | `users.messages.get` `format=full` (body read, `read_mail` only) | `isError` with a plain reason ("Reconnect this mailbox in inbox0…", "That message was not found in <mailbox>") |

## Business Rules
- **Zer0 only.** Both tools need the Zer0 bearer and an identity **without** `act`; any `act` or the account0
  bearer → refused "Only Zer0 can search or read mail". `viewer`+ role, `linked: false` refused (as
  [mcp-server](mcp-server.md)). The person is resolved from the identity, never from arguments — a call can only
  reach the asking person's own connected mailboxes (any `purpose`). Unknown person → empty results + sign-in message.
- **Read-only.** No tool changes anything in Gmail (`readOnlyHint: true`). Spam/Trash are excluded from search.
- **Search = Gmail search.** `query` is passed to Gmail unchanged (all mail incl. archived and Sent, exactly what the
  Gmail search box finds). Results are metadata only (no bodies). Each mailbox is paged independently; `page_token`
  is an opaque token carrying each mailbox's Gmail page token; a mailbox whose pages are exhausted is not searched
  again. Messages are merged newest first.
- **Read = one message's text.** `read_mail` returns the `text/plain` part, else the `text/html` part converted to
  plain text (scripts/styles dropped, links kept as text), clipped to `max_chars` with `truncated=true`. Attachments
  are listed by name/mime/size only — never their bytes (invoice documents stay account0-only via
  `get_invoice_document`).
- **Privacy boundary (amendment, architecture.md › Privacy Boundary › Amendment 2):** the body leaves inbox0 only in
  the `read_mail` response to Zer0; it is held in memory for that request, never stored, logged, cached, or sent to
  inbox0's own LLM. `src/mail_access/reader.py` is the only module (besides `invoices/documents.py`) that may read a
  body; it does not import `src/llm/` (import-lint test).
- **Audit before return.** Every call writes one `mail_accesses` row: tool, caller, mailboxes, query (search), message
  id + subject (read), result count / body chars, outcome (`ok` \| `refused` \| `error`), reason. Never body text.
- Log line per call as [mcp-server](mcp-server.md); `read_mail` logs `body_chars` only.

## Success Criteria
- [ ] Fake Gmail (2 mailboxes): `search_mail` with `from:billing@cloudnine.test` returns exactly that sender's
      messages across both mailboxes with metadata only; `in:sent` returns only sent mail; `max_results=1` pages
      through every hit via `next_page_token` with no duplicates.
- [ ] `read_mail` returns the fixture's plain text; an HTML-only message comes back as text without tags;
      `max_chars` clips with `truncated=true`.
- [ ] account0's bearer, or any identity with `act`, is refused for both tools; no identity → refused; unknown person
      → 0 results + sign-in message.
- [ ] A mailbox the person has not connected → refused, Gmail never called.
- [ ] Every call writes exactly one `mail_accesses` row and no row/log line contains body text (sentinel test).
- [ ] Dashboard §12 lists searches and reads newest first (Playwright: section renders, empty state).

> **Assumed:** `read_mail` does not require the message to have come from a prior `search_mail` (unlike invoice
> documents): Zer0 may hold a message id from an earlier conversation; the mailbox ownership check is the boundary.
