'use client'

import { useState } from 'react'
import { api, ApiError, mailboxConnectUrl } from '../lib/api'
import { formatWhen } from '../lib/format'
import type { Mailbox } from '../lib/types'
import { Chip, ErrorNote, Loading, Section } from './ui'

const PURPOSE_LABEL: Record<Mailbox['purpose'], string> = {
  primary: 'Triage + invoices',
  invoices: 'Invoices (read-only)',
}

function MailboxRow({ mailbox, onChanged }: { mailbox: Mailbox; onChanged: () => void }) {
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const disconnect = async () => {
    setConfirming(false)
    setBusy(true)
    setError(null)
    try {
      await api.mailboxes.disconnect(mailbox.id)
      onChanged()
    } catch (e) {
      if (e instanceof ApiError && e.code === 'primary_in_use') {
        setError('A cleaning run is using this mailbox — disconnect it after the run finishes.')
      } else {
        setError(e instanceof ApiError ? e.message : 'Disconnect failed — try again.')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <li
      data-testid="mailbox-row"
      data-address={mailbox.address}
      data-purpose={mailbox.purpose}
      data-status={mailbox.status}
      className="space-y-2 py-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-3">
          <p className="zi-h3 truncate" data-testid="mailbox-address">
            {mailbox.address}
          </p>
          <Chip tone={mailbox.purpose === 'primary' ? 'info' : 'neutral'} testId="mailbox-purpose">
            {PURPOSE_LABEL[mailbox.purpose]}
          </Chip>
          {mailbox.status === 'connected' ? (
            <Chip tone="ok" testId="mailbox-status">
              Connected
            </Chip>
          ) : (
            <a
              href={mailboxConnectUrl(mailbox.purpose, mailbox.address)}
              className="zi-btn zi-btn-primary no-underline"
              data-testid="mailbox-reconnect"
            >
              Reconnect
            </a>
          )}
        </div>
        <div className="flex items-center gap-2">
          {confirming ? (
            <>
              <span className="zi-caption text-zi-fg-muted">
                Disconnect {mailbox.address}? inbox0 revokes its access at Google.
              </span>
              <button type="button" className="zi-btn zi-btn-danger" onClick={() => void disconnect()}>
                Yes, disconnect
              </button>
              <button type="button" className="zi-btn zi-btn-secondary" onClick={() => setConfirming(false)}>
                Cancel
              </button>
            </>
          ) : (
            <button
              type="button"
              className="zi-btn zi-btn-secondary"
              disabled={busy}
              onClick={() => setConfirming(true)}
            >
              {busy ? 'Disconnecting…' : 'Disconnect'}
            </button>
          )}
        </div>
      </div>
      <p className="zi-caption text-zi-fg-muted">
        Connected {formatWhen(mailbox.connected_at)} · last used{' '}
        {mailbox.last_used_at ? formatWhen(mailbox.last_used_at) : 'never'}
      </p>
      {error && <ErrorNote message={error} />}
    </li>
  )
}

/**
 * §9 Mailboxes (spec/ui.md Phase 4) — every Gmail mailbox the person has
 * connected, each with its own Google consent (multi-mailbox.md).
 */
export function MailboxesSection({
  mailboxes,
  loading,
  error,
  onRetry,
  onChanged,
}: {
  mailboxes: Mailbox[]
  loading: boolean
  error: string | null
  onRetry: () => void
  onChanged: () => void
}) {
  const hasPrimary = mailboxes.some((m) => m.purpose === 'primary')

  const actions = (
    <div className="flex flex-wrap gap-2">
      {!hasPrimary && !loading && (
        <a
          href={mailboxConnectUrl('primary')}
          className="zi-btn zi-btn-secondary no-underline"
          data-testid="connect-primary-mailbox"
        >
          Connect Gmail for cleaning
        </a>
      )}
      <a
        href={mailboxConnectUrl('invoices')}
        className="zi-btn zi-btn-primary no-underline"
        data-testid="connect-invoices-mailbox"
      >
        Connect another mailbox (for invoices)
      </a>
    </div>
  )

  return (
    <Section title="Mailboxes" id="mailboxes" testId="mailboxes-section" aside={actions}>
      {loading && mailboxes.length === 0 ? (
        <Loading label="Loading your mailboxes…" />
      ) : error ? (
        <ErrorNote message={error} onRetry={onRetry} />
      ) : mailboxes.length === 0 ? (
        <p className="zi-body text-zi-fg-muted" data-testid="mailboxes-empty">
          No mailbox connected. Connect the mailboxes that receive vendor bills or send your sales
          invoices.
        </p>
      ) : (
        <ul className="divide-y divide-zi-border" data-testid="mailbox-list">
          {mailboxes.map((m) => (
            <MailboxRow key={m.id || m.address} mailbox={m} onChanged={onChanged} />
          ))}
        </ul>
      )}
    </Section>
  )
}
