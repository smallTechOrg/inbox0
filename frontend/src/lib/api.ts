'use client'

import {
  ApiError,
  type AuditSnapshot,
  type Category,
  type CategoryRule,
  type Envelope,
  type Health,
  type InvoiceCandidate,
  type InvoiceFetchLogRow,
  type InvoiceFindResult,
  type InvoiceMailboxStat,
  type MailAccessRow,
  type Mailbox,
  type MailboxPurpose,
  type Me,
  type Run,
  type Zer0Identity,
} from './types'

/** Sign-in and OAuth entry points — spec/api.md § Auth & Account. */
export const LOGIN_URL = '/auth/google/login'
/** Phase 4: sign-in via Zer0 when the backend reports `zer0_issuer_configured`. */
export const ZER0_LOGIN_URL = '/auth/zer0/login'

/**
 * Per-mailbox Google consent (spec/api.md Phase 4) — a browser navigation,
 * never a fetch. Reconnect = same URL with the mailbox's purpose + address.
 */
export function mailboxConnectUrl(purpose: MailboxPurpose, loginHint?: string): string {
  const q = new URLSearchParams({ purpose })
  if (loginHint) q.set('login_hint', loginHint)
  return `/api/mailboxes/connect?${q.toString()}`
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, {
      ...init,
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    })
  } catch {
    throw new ApiError(
      'network_error',
      'Could not reach the server — is the backend running on port 8001?',
      0,
    )
  }

  let body: Envelope<T> | null = null
  try {
    body = (await res.json()) as Envelope<T>
  } catch {
    body = null
  }

  if (!res.ok || body?.ok === false || body?.error) {
    const code = body?.error?.code ?? `http_${res.status}`
    const message = body?.error?.message ?? `Request failed (${res.status}).`
    throw new ApiError(code, message, res.status)
  }
  return body?.data as T
}

export function isSignedOut(e: unknown): boolean {
  return e instanceof ApiError && (e.code === 'signed_out' || e.status === 401)
}

export function isGmailReconnect(e: unknown): boolean {
  return e instanceof ApiError && e.code === 'gmail_reconnect'
}

/* ── Normalizers — tolerate the data.md column names (`*_json`) if the API
   returns rows verbatim; the shape the UI consumes is fixed here. ────────── */

function asRecord(v: unknown): Record<string, unknown> {
  if (typeof v === 'string') {
    try {
      return JSON.parse(v) as Record<string, unknown>
    } catch {
      return {}
    }
  }
  return (v as Record<string, unknown>) ?? {}
}

function str(v: unknown): string {
  return v == null ? '' : String(v)
}

function strOrNull(v: unknown): string | null {
  return v == null || v === '' ? null : String(v)
}

function normalizeMailbox(raw: unknown): Mailbox {
  const r = asRecord(raw)
  return {
    id: str(r.id),
    address: str(r.address ?? r.google_email ?? r.email),
    purpose: r.purpose === 'primary' ? 'primary' : 'invoices',
    status: r.status === 'needs_reconnect' ? 'needs_reconnect' : 'connected',
    connected_at: strOrNull(r.connected_at),
    last_used_at: strOrNull(r.last_used_at),
  }
}

function normalizeMailboxList(raw: unknown): Mailbox[] {
  const rows = Array.isArray(raw) ? raw : ((asRecord(raw).mailboxes as unknown[]) ?? [])
  return Array.isArray(rows) ? rows.map(normalizeMailbox) : []
}

function normalizeZer0(raw: unknown): Zer0Identity | null {
  if (raw == null) return null
  const r = asRecord(raw)
  if (!r.tenant && !r.sub) return null
  return {
    tenant: str(r.tenant),
    sub: str(r.sub),
    roles: Array.isArray(r.roles) ? r.roles.map(String) : [],
  }
}

function normalizeCandidate(raw: unknown): InvoiceCandidate {
  const r = asRecord(raw)
  const atts = Array.isArray(r.attachments) ? r.attachments : []
  const tier = r.tier as InvoiceCandidate['tier']
  return {
    mailbox: str(r.mailbox),
    message_id: str(r.message_id),
    thread_id: str(r.thread_id),
    date: strOrNull(r.date),
    from: str(r.from),
    to: str(r.to),
    subject: str(r.subject),
    direction_hint: r.direction_hint === 'sent' ? 'sent' : 'received',
    tier: tier === 'rule' || tier === 'profile' || tier === 'llm' ? tier : 'unscreened',
    attachments: atts.map((a) => {
      const ar = asRecord(a)
      return {
        attachment_id: str(ar.attachment_id),
        filename: str(ar.filename),
        mime: str(ar.mime),
        size: Number(ar.size ?? 0),
      }
    }),
    body_candidate: Boolean(r.body_candidate),
    email_link: strOrNull(r.email_link),
  }
}

function normalizeFind(raw: unknown): InvoiceFindResult {
  const r = asRecord(raw)
  const w = asRecord(r.window)
  const boxes = Array.isArray(r.mailboxes) ? r.mailboxes : []
  const cands = Array.isArray(r.candidates) ? r.candidates : []
  return {
    find_id: str(r.find_id),
    month: str(r.month),
    window: { from: strOrNull(w.from), to: strOrNull(w.to) },
    mailboxes: boxes.map((b): InvoiceMailboxStat => {
      const br = asRecord(b)
      return {
        address: str(br.address),
        searched: br.searched !== false,
        messages_scanned: Number(br.messages_scanned ?? 0),
        candidates: Number(br.candidates ?? 0),
        error: strOrNull(br.error),
      }
    }),
    candidates: cands.map(normalizeCandidate),
    next_page_token: strOrNull(r.next_page_token),
  }
}

function normalizeFetchLog(raw: unknown): InvoiceFetchLogRow[] {
  const rows = Array.isArray(raw) ? raw : ((asRecord(raw).fetches as unknown[]) ?? [])
  if (!Array.isArray(rows)) return []
  return rows.map((x) => {
    const r = asRecord(x)
    return {
      fetched_at: strOrNull(r.fetched_at),
      caller: str(r.caller) || 'account0',
      act_sub: strOrNull(r.act_sub),
      mailbox: str(r.mailbox),
      subject: str(r.subject),
      part: strOrNull(r.part),
      filename: strOrNull(r.filename),
      mime: strOrNull(r.mime),
      size_bytes: r.size_bytes == null ? null : Number(r.size_bytes),
      outcome: str(r.outcome),
      reason: strOrNull(r.reason),
    }
  })
}

function normalizeMailAccessLog(raw: unknown): MailAccessRow[] {
  if (!Array.isArray(raw)) return []
  return raw.map((x) => {
    const r = asRecord(x)
    const num = (v: unknown) => (v == null ? null : Number(v))
    return {
      created_at: strOrNull(r.created_at),
      tool: str(r.tool),
      caller: str(r.caller) || 'zer0',
      mailboxes: Array.isArray(r.mailboxes) ? r.mailboxes.map((m) => str(m)).filter(Boolean) : [],
      query: strOrNull(r.query),
      message_id: strOrNull(r.message_id),
      subject: strOrNull(r.subject),
      result_count: num(r.result_count),
      body_chars: num(r.body_chars),
      truncated: r.truncated === true,
      outcome: str(r.outcome),
      reason: strOrNull(r.reason),
    }
  })
}

function normalizeMe(raw: unknown): Me {
  const r = asRecord(raw)
  const user = asRecord(r.user ?? r)
  const gmailRaw = r.gmail_status ?? r.gmail ?? asRecord(r.gmail_account).status ?? 'none'
  const status = (typeof gmailRaw === 'string' ? gmailRaw : asRecord(gmailRaw).status) as
    | Me['gmail_status']
    | undefined
  return {
    email: String(user.email ?? ''),
    name: (user.name as string) ?? null,
    picture_url: (user.picture_url as string) ?? null,
    gmail_status: status === 'connected' || status === 'needs_reconnect' ? status : 'none',
    zer0: normalizeZer0(r.zer0),
    mailboxes: Array.isArray(r.mailboxes) ? normalizeMailboxList(r.mailboxes) : null,
  }
}

function normalizeAudit(raw: unknown): AuditSnapshot | null {
  if (raw == null) return null
  const r = asRecord(raw)
  let senders = (r.top_senders ?? r.top_senders_json) as unknown
  if (typeof senders === 'string') {
    try {
      senders = JSON.parse(senders)
    } catch {
      senders = []
    }
  }
  const senderList: unknown[] = Array.isArray(senders) ? senders : []
  return {
    total_inbox_threads: Number(r.total_inbox_threads ?? 0),
    unread: Number(r.unread ?? 0),
    oldest_days: Number(r.oldest_days ?? 0),
    top_senders: senderList.map((s) => {
      const row = asRecord(s)
      return { address: String(row.address ?? row.sender ?? ''), count: Number(row.count ?? 0) }
    }),
    category_tab_counts: asRecord(r.category_tab_counts ?? r.category_tab_counts_json) as Record<
      string,
      number
    >,
    created_at: (r.created_at as string) ?? null,
  }
}

function normalizeRun(raw: unknown): Run {
  const r = asRecord(raw)
  return {
    id: String(r.id ?? r.run_id ?? ''),
    status: (r.status as Run['status']) ?? 'completed',
    chunk_limit: Number(r.chunk_limit ?? 50),
    started_at: (r.started_at as string) ?? null,
    finished_at: (r.finished_at as string) ?? null,
    threads_decided: Number(r.threads_decided ?? 0),
    counts: asRecord(r.counts ?? r.counts_json) as Record<string, number>,
    llm_calls: Number(r.llm_calls ?? 0),
    tokens_in: Number(r.tokens_in ?? 0),
    tokens_out: Number(r.tokens_out ?? 0),
    est_cost_usd: Number(r.est_cost_usd ?? 0),
    fallback_events: Number(r.fallback_events ?? 0),
    interrupt_reason: (r.interrupt_reason as string) ?? null,
    undone_at: (r.undone_at as string) ?? null,
  }
}

/* ── The API surface, exactly spec/api.md Phase 1 ────────────────────────── */

export const api = {
  me: async () => normalizeMe(await request<unknown>('/api/me')),
  health: async (): Promise<Health> => {
    const r = asRecord(await request<unknown>('/api/health'))
    return {
      zer0_issuer_configured: r.zer0_issuer_configured === true,
      gmail_read_only: r.gmail_read_only === true,
    }
  },
  logout: () => request<unknown>('/api/auth/logout', { method: 'POST' }),
  disconnectGmail: () => request<unknown>('/api/gmail/disconnect', { method: 'POST' }),

  runAudit: async () => normalizeAudit(await request<unknown>('/api/audit', { method: 'POST' })),
  latestAudit: async () => normalizeAudit(await request<unknown>('/api/audit/latest')),

  taxonomy: {
    list: async () => {
      const data = await request<unknown>('/api/taxonomy')
      const rows = Array.isArray(data) ? data : (asRecord(data).categories as unknown[]) ?? []
      return rows as Category[]
    },
    add: (body: { name: string; description: string; rule: CategoryRule }) =>
      request<Category>('/api/taxonomy', { method: 'POST', body: JSON.stringify(body) }),
    patch: (id: string, patch: Partial<Pick<Category, 'name' | 'description' | 'rule'>>) =>
      request<Category>(`/api/taxonomy/${id}`, { method: 'PATCH', body: JSON.stringify(patch) }),
    remove: (id: string) => request<unknown>(`/api/taxonomy/${id}`, { method: 'DELETE' }),
  },

  runs: {
    /** 409-with-active-run_id is surfaced by the caller via ApiError. */
    start: (chunkLimit?: number) =>
      request<{ run_id: string }>('/api/runs', {
        method: 'POST',
        body: JSON.stringify(chunkLimit ? { chunk_limit: chunkLimit } : {}),
      }),
    list: async () => {
      const data = await request<unknown>('/api/runs')
      const rows = Array.isArray(data) ? data : (asRecord(data).runs as unknown[]) ?? []
      return rows.map(normalizeRun)
    },
    get: async (id: string) => normalizeRun(await request<unknown>(`/api/runs/${id}`)),
    undo: (id: string) => request<unknown>(`/api/runs/${id}/undo`, { method: 'POST' }),
    /** SSE endpoint URL — consumed by useRunFeed, not fetch. */
    eventsUrl: (id: string, afterSeq: number) =>
      `/api/runs/${encodeURIComponent(id)}/events?after_seq=${afterSeq}`,
  },

  /* ── Phase 4 (cross-repo P13) ─────────────────────────────────────────── */

  mailboxes: {
    list: async () => normalizeMailboxList(await request<unknown>('/api/mailboxes')),
    /** 409 `primary_in_use` while a run is active on it — surfaced via ApiError. */
    disconnect: (id: string) =>
      request<unknown>(`/api/mailboxes/${encodeURIComponent(id)}/disconnect`, { method: 'POST' }),
  },

  invoices: {
    find: async (month: string, pageToken?: string | null) => {
      const q = new URLSearchParams({ month })
      if (pageToken) q.set('page_token', pageToken)
      return normalizeFind(await request<unknown>(`/api/invoices/find?${q.toString()}`))
    },
    fetchLog: async (limit = 50) =>
      normalizeFetchLog(await request<unknown>(`/api/invoices/fetch-log?limit=${limit}`)),
  },
  mail: {
    accessLog: async (limit = 50) =>
      normalizeMailAccessLog(await request<unknown>(`/api/mail/access-log?limit=${limit}`)),
  },
}

export { ApiError }
