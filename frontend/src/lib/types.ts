/**
 * Types mirroring spec/api.md + spec/data.md exactly. Where the API spec is
 * silent on a JSON field name, the type accepts the data.md column name too
 * and `api.ts` normalizes — see the normalizers there.
 */

export interface Envelope<T> {
  ok: boolean
  data?: T
  error?: { code: string; message: string }
}

export class ApiError extends Error {
  constructor(
    public code: string,
    message: string,
    public status: number,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export type GmailStatus = 'connected' | 'needs_reconnect' | 'none'

export interface Me {
  email: string
  name: string | null
  picture_url: string | null
  /** Status of the PRIMARY mailbox (spec/api.md Phase 4). */
  gmail_status: GmailStatus
  /** Zer0 identity — null for a session made before Zer0 sign-in. */
  zer0: Zer0Identity | null
  /** Connected mailboxes; null when the backend predates Phase 4 (no field). */
  mailboxes: Mailbox[] | null
}

/* ── Phase 4 (cross-repo P13) — spec/api.md § Phase 4 ───────────────────── */

export interface Zer0Identity {
  tenant: string
  sub: string
  roles: string[]
}

export type MailboxPurpose = 'primary' | 'invoices'
export type MailboxStatus = 'connected' | 'needs_reconnect'

export interface Mailbox {
  id: string
  address: string
  purpose: MailboxPurpose
  status: MailboxStatus
  connected_at: string | null
  last_used_at: string | null
}

export interface InvoiceAttachment {
  attachment_id: string
  filename: string
  mime: string
  size: number
}

export interface InvoiceCandidate {
  mailbox: string
  message_id: string
  thread_id: string
  date: string | null
  from: string
  to: string
  subject: string
  direction_hint: 'sent' | 'received'
  tier: 'rule' | 'profile' | 'llm' | 'unscreened'
  attachments: InvoiceAttachment[]
  body_candidate: boolean
  email_link: string | null
}

export interface InvoiceMailboxStat {
  address: string
  searched: boolean
  messages_scanned: number
  candidates: number
  error: string | null
}

export interface InvoiceFindResult {
  find_id: string
  month: string
  window: { from: string | null; to: string | null }
  mailboxes: InvoiceMailboxStat[]
  candidates: InvoiceCandidate[]
  next_page_token: string | null
}

export interface InvoiceFetchLogRow {
  fetched_at: string | null
  caller: string
  act_sub: string | null
  mailbox: string
  subject: string
  part: string | null
  filename: string | null
  mime: string | null
  size_bytes: number | null
  outcome: string
  reason: string | null
}

/** Phase 6 (SMA-175): one `mail_accesses` row — Zer0's search_mail / read_mail. Never body text. */
export interface MailAccessRow {
  created_at: string | null
  tool: 'search_mail' | 'read_mail' | string
  caller: string
  mailboxes: string[]
  query: string | null
  message_id: string | null
  subject: string | null
  result_count: number | null
  body_chars: number | null
  truncated: boolean
  outcome: string
  reason: string | null
}

export interface Health {
  zer0_issuer_configured: boolean
  /** Read-only mode: every mailbox gmail.readonly, no Gmail writes. */
  gmail_read_only: boolean
}

export interface TopSender {
  address: string
  count: number
}

export interface AuditSnapshot {
  total_inbox_threads: number
  unread: number
  oldest_days: number
  top_senders: TopSender[]
  category_tab_counts: Record<string, number>
  created_at: string | null
}

export type CategoryRule = 'label_only' | 'label_and_archive'

export interface Category {
  id: string
  name: string
  description: string
  rule: CategoryRule
  is_needs_review: boolean
  position: number
}

export type RunStatus = 'running' | 'completed' | 'interrupted' | 'undone'

export interface Run {
  id: string
  status: RunStatus
  chunk_limit: number
  started_at: string | null
  finished_at: string | null
  threads_decided: number
  /** Per-category decided counts, e.g. { Finance: 3, Newsletters: 12 } */
  counts: Record<string, number>
  llm_calls: number
  tokens_in: number
  tokens_out: number
  est_cost_usd: number
  fallback_events: number
  interrupt_reason: string | null
  undone_at: string | null
}

/** One persisted feed event (spec/data.md run_events). */
export interface RunEvent {
  seq: number
  type: string // chunk_loaded | decision | action | fallback | cost_tick | run_interrupted | run_finished | undo_*
  sentence: string
  /** reasoning, confidence, category, tokens, cumulative cost, … */
  detail: Record<string, unknown>
  created_at?: string
}
