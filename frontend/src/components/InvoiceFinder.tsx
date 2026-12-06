'use client'

import { useState } from 'react'
import { api, ApiError } from '../lib/api'
import { formatBytes, formatDate, lastMonth, monthLabel } from '../lib/format'
import type { InvoiceCandidate, InvoiceFindResult, InvoiceMailboxStat } from '../lib/types'
import { Chip, ErrorNote, Loading, Section } from './ui'

const TIER_LABEL: Record<InvoiceCandidate['tier'], string> = {
  rule: 'rule',
  profile: 'sender history',
  llm: 'AI (metadata)',
  unscreened: 'unscreened',
}

function statText(stat: InvoiceMailboxStat, first: boolean): string {
  if (stat.error === 'needs_reconnect') return `${stat.address} needs reconnect`
  if (stat.error === 'rate_limited') return `${stat.address} rate limited by Gmail — try again shortly`
  if (stat.error) return `${stat.address} could not be searched (${stat.error.replace(/_/g, ' ')})`
  if (!stat.searched) return `${stat.address} not searched`
  // spec/ui.md: "tools@… 23 candidates · admin@… 9 · sai@… needs reconnect"
  const noun = stat.candidates === 1 ? 'candidate' : 'candidates'
  return first ? `${stat.address} ${stat.candidates} ${noun}` : `${stat.address} ${stat.candidates}`
}

function CandidateRow({ c }: { c: InvoiceCandidate }) {
  const out = c.direction_hint === 'sent'
  return (
    <tr
      data-testid="invoice-row"
      data-mailbox={c.mailbox}
      data-direction={c.direction_hint}
      data-tier={c.tier}
      className="border-b border-zi-border align-top"
    >
      <td className="py-2 pr-4 whitespace-nowrap" data-testid="invoice-date">
        {formatDate(c.date)}
      </td>
      <td className="py-2 pr-4" data-testid="invoice-mailbox">
        {c.mailbox}
      </td>
      <td className="py-2 pr-4" data-testid="invoice-direction">
        <Chip tone={out ? 'info' : 'neutral'}>{out ? 'Out' : 'In'}</Chip>
      </td>
      <td className="py-2 pr-4" data-testid="invoice-party">
        <span className="text-zi-fg-faint">{out ? 'to ' : 'from '}</span>
        {out ? c.to : c.from}
      </td>
      <td className="py-2 pr-4 text-zi-fg" data-testid="invoice-subject">
        {c.email_link ? (
          <a href={c.email_link} target="_blank" rel="noreferrer" className="zi-link">
            {c.subject}
          </a>
        ) : (
          c.subject
        )}
      </td>
      <td className="py-2 pr-4" data-testid="invoice-document">
        {c.attachments.length > 0 ? (
          <ul className="space-y-0.5">
            {c.attachments.map((a) => (
              <li key={a.attachment_id || a.filename}>
                {a.filename} <span className="text-zi-fg-faint">({formatBytes(a.size)})</span>
              </li>
            ))}
          </ul>
        ) : (
          <span className="text-zi-fg-muted">email body</span>
        )}
      </td>
      <td className="py-2" data-testid="invoice-tier">
        <Chip>{TIER_LABEL[c.tier]}</Chip>
      </td>
    </tr>
  )
}

/**
 * §10 Invoice finder (spec/ui.md Phase 4) — the dashboard preview of
 * `find_invoices`: metadata only, never a download.
 */
export function InvoiceFinder({ onFailure }: { onFailure: (e: unknown) => string }) {
  const [month, setMonth] = useState(lastMonth)
  const [state, setState] = useState<
    | { kind: 'idle' }
    | { kind: 'loading'; month: string }
    | { kind: 'error'; message: string }
    | { kind: 'ready'; result: InvoiceFindResult }
  >({ kind: 'idle' })
  const [loadingMore, setLoadingMore] = useState(false)
  const [moreError, setMoreError] = useState<string | null>(null)

  const valid = /^\d{4}-\d{2}$/.test(month)

  const find = async () => {
    if (!valid) return
    setState({ kind: 'loading', month })
    setMoreError(null)
    try {
      setState({ kind: 'ready', result: await api.invoices.find(month) })
    } catch (e) {
      setState({ kind: 'error', message: onFailure(e) })
    }
  }

  const loadMore = async () => {
    if (state.kind !== 'ready' || !state.result.next_page_token) return
    const prev = state.result
    setLoadingMore(true)
    setMoreError(null)
    try {
      const next = await api.invoices.find(prev.month || month, prev.next_page_token)
      setState({
        kind: 'ready',
        result: {
          ...prev,
          candidates: [...prev.candidates, ...next.candidates],
          next_page_token: next.next_page_token,
        },
      })
    } catch (e) {
      setMoreError(e instanceof ApiError ? e.message : onFailure(e))
    } finally {
      setLoadingMore(false)
    }
  }

  const busy = state.kind === 'loading'

  return (
    <Section title="Invoice finder" testId="invoice-finder-section">
      <p className="zi-caption mb-4 text-zi-fg-muted" data-testid="invoice-finder-caption">
        account0 collects these when you click Collect month there.
      </p>

      <form
        className="mb-4 flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault()
          void find()
        }}
      >
        <label className="space-y-1">
          <span className="zi-caption block text-zi-fg-muted">Month</span>
          <input
            type="month"
            className="zi-input"
            data-testid="invoice-month"
            value={month}
            onChange={(e) => setMonth(e.target.value)}
            disabled={busy}
            required
          />
        </label>
        <button
          type="submit"
          className="zi-btn zi-btn-primary"
          data-testid="find-invoices"
          disabled={busy || !valid}
        >
          {busy && <span className="zi-spinner" aria-hidden />}
          Find invoices
        </button>
      </form>

      {state.kind === 'idle' && (
        <p className="zi-body text-zi-fg-muted" data-testid="invoice-finder-idle">
          Pick a month and click Find invoices — inbox0 searches the received and sent mail of
          every connected mailbox.
        </p>
      )}

      {state.kind === 'loading' && (
        <Loading label={`Searching your mailboxes for ${monthLabel(state.month)} invoices…`} />
      )}

      {state.kind === 'error' && <ErrorNote message={state.message} onRetry={() => void find()} />}

      {state.kind === 'ready' && (
        <div className="space-y-4" data-testid="invoice-finder-result" data-month={state.result.month}>
          {state.result.mailboxes.length > 0 ? (
            <p className="zi-body text-zi-fg-muted" data-testid="invoice-mailbox-summary">
              {state.result.mailboxes.map((s, i) => (
                <span key={s.address}>
                  {i > 0 && ' · '}
                  <span
                    data-testid="invoice-mailbox-stat"
                    data-mailbox={s.address}
                    data-count={s.candidates}
                    data-error={s.error ?? ''}
                    className={s.error ? 'text-zi-warn' : undefined}
                  >
                    {statText(s, i === 0)}
                  </span>
                </span>
              ))}
            </p>
          ) : (
            <p className="zi-body text-zi-fg-muted" data-testid="invoice-mailbox-summary">
              No mailbox connected yet — connect one above to search it.
            </p>
          )}

          {state.result.candidates.length === 0 ? (
            <p className="zi-body text-zi-fg-muted" data-testid="invoice-finder-empty">
              No invoice candidates found for {monthLabel(state.result.month || month)}.
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="zi-body w-full text-left text-zi-fg-muted" data-testid="invoice-table">
                <thead>
                  <tr className="zi-caption border-b border-zi-border text-zi-fg-faint">
                    <th className="py-2 pr-4 font-medium">Date</th>
                    <th className="py-2 pr-4 font-medium">Mailbox</th>
                    <th className="py-2 pr-4 font-medium">In/Out</th>
                    <th className="py-2 pr-4 font-medium">From / To</th>
                    <th className="py-2 pr-4 font-medium">Subject</th>
                    <th className="py-2 pr-4 font-medium">Document</th>
                    <th className="py-2 font-medium">Tier</th>
                  </tr>
                </thead>
                <tbody>
                  {state.result.candidates.map((c) => (
                    <CandidateRow key={`${c.mailbox}/${c.message_id}`} c={c} />
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {state.result.next_page_token && (
            <button
              type="button"
              className="zi-btn zi-btn-secondary"
              data-testid="invoice-load-more"
              disabled={loadingMore}
              onClick={() => void loadMore()}
            >
              {loadingMore && <span className="zi-spinner" aria-hidden />}
              {loadingMore ? 'Loading more candidates…' : 'Load more'}
            </button>
          )}
          {moreError && <ErrorNote message={moreError} onRetry={() => void loadMore()} />}
        </div>
      )}
    </Section>
  )
}
