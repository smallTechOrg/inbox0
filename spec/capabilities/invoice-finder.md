# Capability: Invoice Finder (for account0's GST month pack)

## What It Does
For a month, finds the emails in all of a person's connected mailboxes — received **and sent**, any folder — that
carry an invoice (attachment, or an HTML receipt without attachment), returns their metadata, and on account0's
request streams back one invoice document at a time without ever storing it.

Part of the GST invoice pack (cross-repo P13; master plan: account0 `spec/roadmap.md` › P12–P16). Exposed through
[mcp-server](mcp-server.md) (`find_invoices`, `get_invoice_document`) and, metadata only, on the dashboard.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| `month` | `YYYY-MM` | MCP args / dashboard | yes |
| `days_before`, `days_after` | int (0–31; default 5 / 15) | MCP args | no |
| `timezone` | IANA name (default `Asia/Kolkata`) | MCP args | no |
| `mailboxes` | list of addresses (default: all the person's connected mailboxes) | MCP args | no |
| Thread metadata (ClassifierView fields + labels incl. `SENT`, From/To addresses, date) | privacy-bounded metadata | Gmail API, metadata/partial-response fetch | yes |
| Sender history | prior non-undone Invoices decisions per sender | `thread_decisions` | no |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Candidates: `mailbox`, `message_id`, `thread_id`, `date`, `from`, `to`, `subject`, `direction_hint` (`sent`/`received`), `tier` (`rule`/`profile`/`llm`/`unscreened`), `attachments` [`attachment_id` (stable MIME part id), `filename`, `mime`, `size`], `body_candidate` (bool), `email_link` | list (paged) | MCP result / dashboard |
| Per-mailbox stats: `searched`, `messages_scanned`, `candidates`, `error` | list | MCP result |
| `invoice_find_runs` + `invoice_candidates` rows (metadata only) | records | [data.md](../data.md) |
| Document bytes (PDF/image, or a PDF rendering of the email body) | bytes, base64 in the MCP result | account0 only, never stored |
| `document_fetches` audit row (who, mailbox, message, part, size, sha256 — no bytes) | record | [data.md](../data.md) |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Gmail API | `users.messages.list` with `q` (below), `includeSpamTrash=false`; `users.messages.get` `format=metadata` / `fields`-masked `format=full` for part names | that mailbox reported with `error` (`needs_reconnect` / `rate_limited`); others continue |
| Hosted invoice link (Stripe) | redirect hops of a body link (Location only) + GET `<pay.stripe.com/receipts/…\|invoice.stripe.com/i/…>/pdf` | fall back to the HTML → PDF rendering |
| Gmail API | `users.messages.attachments.get` (fresh attachment id resolved from the stable part id at fetch time); `users.messages.get format=full` for the body only when `body=true` | `isError` result with a plain reason |
| router0 (LLM tier) | one metadata-only batch call per ≤ 25 unscreened threads, ≤ 8 calls per find | tier skipped; those threads returned as `unscreened` |

## Business Rules
- Search query per mailbox: `after:<epoch of month start − days_before> before:<epoch of month end + days_after + 1
  day> (has:attachment OR subject:(invoice OR receipt OR bill OR "tax invoice" OR "payment received"))` over all
  mail incl. Sent and archived (Spam/Trash excluded). This is read-only and outside the triage "INBOX only" rule.
- Candidate tiers reuse [finance-invoices-label](finance-invoices-label.md), cheapest first: (1) **rule** — qualifying
  attachment + invoice keyword in filename / subject / sender / snippet; (2) **sender history** — qualifying
  attachment + sender has ≥ 2 non-undone Invoices decisions; (3) **LLM on metadata** (same privacy-bounded
  ClassifierView; prompt `src/prompts/invoice_candidate.md`). Threads with a qualifying attachment left over after the
  LLM budget are returned as `unscreened` (recall over precision: account0 skips non-invoices with a reason).
- **Body candidates** (no qualifying attachment): only when the subject matches the invoice keyword list AND tier 2 or
  3 says invoice/receipt. They are returned with `body_candidate=true` and no attachments.
- `direction_hint = sent` when the message has the `SENT` label or From = the mailbox address; else `received`.
- `email_link` = `https://mail.google.com/mail/u/?authuser=<mailbox>#all/<thread_id>`.
- **Documents are fetched only for invoice candidates, only on account0's request**: `get_invoice_document` refuses
  any (mailbox, message, part) that is not in an `invoice_candidates` row from a find made for the same person in the
  last 24 hours, and refuses calls without `act.sub = account0` (mcp-server.md).
- Bytes are streamed through memory to the response and **never persisted** (no DB, no disk, no cache, no log) and
  **never sent to inbox0's LLM**. Only PDF and images (`application/pdf`, `image/png|jpeg|webp|heic|tiff`) ≤ 15 MB
  are returned.
- **HTML receipt → PDF**: for `body=true` inbox0 renders the message's `text/html` part (else `text/plain` in a
  `<pre>`) to PDF in memory for this request only (WeasyPrint; remote URLs blocked — only `cid:` inline images of the
  same message are embedded; a header block shows From, To, Date, Subject).
- **Hosted invoice link (body candidates only)**: before rendering, `get_invoice_document(body=true)` looks for a
  hosted invoice/receipt link in the HTML body it already read (the body still never reaches an LLM or a store). It
  parses the `<a href>` links, puts anchors whose text matches `here|invoice|receipt|download|view`
  (case-insensitive) first (document order otherwise), and tries at most **3** distinct `https` links. Each link is
  resolved by following redirects **manually** — at most **5** hops, `https` only, no cookies or auth headers, a
  plain GET with auto-follow off whose body is never read (only the `Location` header) — until the URL's host is on
  the allowlist: `pay.stripe.com` with a path starting `/receipts/`, or `invoice.stripe.com` with a path starting
  `/i/`. The allowlisted page itself is not fetched; the PDF is requested at `<url path>/pdf` (query kept). That
  download may redirect (≤ 5 hops, `https`) only to the allowlisted hosts or any `*.stripe.com` host (e.g.
  `files.stripe.com`), and is accepted only with `Content-Type: application/pdf`, `%PDF` magic, ≤ 15 MB, within a
  20 s timeout. Any failure (no link, non-allowlisted host, loop / too many hops, `http`, non-PDF, oversize,
  timeout, network error) silently falls back to the HTML → PDF rendering below — never an error to the caller.
  Logs and the audit row carry the **host only** and the outcome, never a URL or token (URLs carry secrets).
- Every successful `get_invoice_document` result says what it returned: `source` = `attachment` | `hosted_link` |
  `body_render`, and `link_host` (the allowlisted host for `hosted_link`, else `null`). The same two values are
  recorded on the `document_fetches` row. These fields are additive; `rendered_from_body` stays (true only for
  `body_render`).
- A mailbox in `needs_reconnect` is skipped and named in the stats; a Gmail 429 backs off (≤ 3 tries) then reports
  `rate_limited`.
- At most 500 candidates per find (paged 100 per result with `page_token`).

## Success Criteria
- [ ] Fake Gmail with 2 mailboxes: a find for 2026-11 returns exactly the expected candidates (incl. the Sent-folder
      sales invoice with `direction_hint=sent`, the HTML receipt as `body_candidate`, nothing from a newsletter with
      a PDF brochure whose metadata the rule/LLM tiers reject), with per-mailbox stats.
- [ ] `get_invoice_document` returns the exact attachment bytes (sha256 equal to the fixture) and writes one
      `document_fetches` row; afterwards no file under the data dir and no DB column contains the bytes (scan test).
- [ ] `get_invoice_document` for a message that was never a candidate, or without `act`, is refused.
- [ ] The body rendering of the HTML receipt is a valid PDF whose text layer contains the receipt's amount.
- [ ] A body candidate whose "here" link is a click-tracking redirect to `pay.stripe.com/receipts/…` returns the
      Stripe PDF with `source=hosted_link`, `link_host=pay.stripe.com` (fake fetcher, no network); a non-allowlisted
      final host, a redirect loop, `http`, a non-PDF or an oversize response each fall back to `source=body_render`.
- [ ] A payload-spy test proves no LLM request from the finder contains a body, attachment bytes or rendered text.
- [ ] One real router0 call classifies a metadata batch (gate).

> **Assumed:** a body rendering is the only time inbox0 reads an email body; it happens only for a candidate already
> selected from metadata, on account0's request, and the text never reaches any inbox0 LLM or store.
> **Assumed:** Stripe serves a hosted receipt's / invoice's PDF at the page URL + `/pdf` (unverified against a live
> page at spec time; the fallback keeps the old behaviour if it is wrong).
> **Assumed:** WeasyPrint (needs Pango in the container) is acceptable; xhtml2pdf is the fallback if the image
> build cannot carry Pango.
