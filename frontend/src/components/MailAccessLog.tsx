'use client'

import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import { formatWhen } from '../lib/format'
import type { MailAccessRow } from '../lib/types'
import { Chip, ErrorNote, Loading, Section } from './ui'

/**
 * §12 Mail access log (spec/ui.md Phase 6, SMA-175) — the last 50 `mail_accesses`:
 * every search Zer0 ran and every email it read, for you. Never any body text,
 * and no search box: Zer0 is the interface.
 */
export function MailAccessLog({
  you,
  onFailure,
}: {
  you: string
  onFailure: (e: unknown) => string
}) {
  const [rows, setRows] = useState<MailAccessRow[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      setRows(await api.mail.accessLog(50))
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
    <Section title="Mail access log" id="mail-access" testId="mail-access-log" aside={aside}>
      {loading && rows.length === 0 ? (
        <Loading label="Loading the mail access log…" />
      ) : error ? (
        <ErrorNote message={error} onRetry={() => void refresh()} />
      ) : rows.length === 0 ? (
        <p className="zi-body text-zi-fg-muted" data-testid="mail-access-log-empty">
          Zer0 has not searched or read your mail yet.
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="zi-body w-full text-left text-zi-fg-muted">
            <thead>
              <tr className="zi-caption border-b border-zi-border text-zi-fg-faint">
                <th className="py-2 pr-4 font-medium">Time</th>
                <th className="py-2 pr-4 font-medium">Who</th>
                <th className="py-2 pr-4 font-medium">What</th>
                <th className="py-2 pr-4 font-medium">Mailbox</th>
                <th className="py-2 font-medium">Outcome</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => {
                const isRead = r.tool === 'read_mail'
                return (
                  <tr
                    key={`${r.created_at}-${i}`}
                    data-testid="mail-access-row"
                    data-tool={r.tool}
                    data-outcome={r.outcome}
                    className="border-b border-zi-border align-top"
                  >
                    <td className="py-2 pr-4 whitespace-nowrap">{formatWhen(r.created_at)}</td>
                    <td className="py-2 pr-4">
                      {r.caller === 'zer0' ? 'Zer0' : r.caller} for {you}
                    </td>
                    <td className="py-2 pr-4">
                      {isRead ? (
                        <>
                          <span className="zi-caption mr-2 text-zi-fg-faint">Read</span>
                          <span className="text-zi-fg">{r.subject || r.message_id || '—'}</span>
                          {r.body_chars != null && (
                            <span className="zi-caption ml-2">
                              {r.body_chars.toLocaleString()} characters{r.truncated ? ' (clipped)' : ''}
                            </span>
                          )}
                        </>
                      ) : (
                        <>
                          <span className="zi-caption mr-2 text-zi-fg-faint">Search</span>
                          <code className="font-mono text-zi-fg">{r.query || '—'}</code>
                          {r.result_count != null && (
                            <span className="zi-caption ml-2">
                              {r.result_count} {r.result_count === 1 ? 'result' : 'results'}
                            </span>
                          )}
                        </>
                      )}
                    </td>
                    <td className="py-2 pr-4">{r.mailboxes.length ? r.mailboxes.join(', ') : 'all'}</td>
                    <td className="py-2">
                      <Chip tone={r.outcome === 'ok' ? 'ok' : 'warn'}>{r.outcome || '—'}</Chip>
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
