'use client'

import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import { formatBytes, formatWhen } from '../lib/format'
import type { InvoiceFetchLogRow } from '../lib/types'
import { Chip, ErrorNote, Loading, Section } from './ui'

/**
 * §11 Invoice access log (spec/ui.md Phase 4) — the last 50
 * `document_fetches`: who fetched which invoice from which mailbox.
 */
export function InvoiceAccessLog({
  you,
  onFailure,
}: {
  you: string
  onFailure: (e: unknown) => string
}) {
  const [rows, setRows] = useState<InvoiceFetchLogRow[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      setRows(await api.invoices.fetchLog(50))
    } catch (e) {
      setError(onFailure(e))
    } finally {
      setLoading(false)
    }
  }, [onFailure])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const aside = (
    <button
      type="button"
      className="zi-btn zi-btn-secondary"
      disabled={loading}
      onClick={() => void refresh()}
    >
      Refresh
    </button>
  )

  return (
    <Section title="Invoice access log" testId="invoice-access-log" aside={aside}>
      {loading && rows.length === 0 ? (
        <Loading label="Loading the invoice access log…" />
      ) : error ? (
        <ErrorNote message={error} onRetry={() => void refresh()} />
      ) : rows.length === 0 ? (
        <p className="zi-body text-zi-fg-muted" data-testid="invoice-access-log-empty">
          account0 has not fetched any invoice yet.
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="zi-body w-full text-left text-zi-fg-muted">
            <thead>
              <tr className="zi-caption border-b border-zi-border text-zi-fg-faint">
                <th className="py-2 pr-4 font-medium">Time</th>
                <th className="py-2 pr-4 font-medium">Who</th>
                <th className="py-2 pr-4 font-medium">Mailbox</th>
                <th className="py-2 pr-4 font-medium">Subject</th>
                <th className="py-2 pr-4 font-medium">File</th>
                <th className="py-2 pr-4 font-medium">Size</th>
                <th className="py-2 font-medium">Outcome</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => {
                const okOutcome = r.outcome === 'ok' || r.outcome === 'served' || r.outcome === 'success'
                return (
                  <tr
                    key={`${r.fetched_at}-${i}`}
                    data-testid="access-log-row"
                    data-outcome={r.outcome}
                    className="border-b border-zi-border align-top"
                  >
                    <td className="py-2 pr-4 whitespace-nowrap">{formatWhen(r.fetched_at)}</td>
                    <td className="py-2 pr-4">
                      {r.caller} for {you}
                    </td>
                    <td className="py-2 pr-4">{r.mailbox}</td>
                    <td className="py-2 pr-4 text-zi-fg">{r.subject}</td>
                    <td className="py-2 pr-4">{r.filename ?? (r.part ? `part ${r.part}` : 'email body')}</td>
                    <td className="py-2 pr-4 whitespace-nowrap">{formatBytes(r.size_bytes)}</td>
                    <td className="py-2">
                      <Chip tone={okOutcome ? 'ok' : 'warn'}>{r.outcome || '—'}</Chip>
                      {r.reason && <p className="zi-caption mt-1 text-zi-fg-muted">{r.reason}</p>}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  )
}
