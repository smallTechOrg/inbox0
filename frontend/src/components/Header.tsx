'use client'

import { useEffect, useRef, useState } from 'react'
import { api, LOGIN_URL } from '../lib/api'
import type { Me } from '../lib/types'

/**
 * Header + the ONLY error surface for token problems: the persistent
 * "Reconnect Gmail to continue" banner (spec/ui.md §1).
 */
export function Header({
  me,
  needsReconnect,
  reconnectUrl = null,
  onSignedOut,
}: {
  me: Me
  needsReconnect: boolean
  /** Phase 4: per-mailbox reconnect for the primary mailbox; legacy sign-in otherwise. */
  reconnectUrl?: string | null
  onSignedOut: () => void
}) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [readOnly, setReadOnly] = useState(false)

  useEffect(() => {
    let alive = true
    api
      .health()
      .then((h) => alive && setReadOnly(h.gmail_read_only))
      .catch(() => undefined) // health unreachable → no banner
    return () => {
      alive = false
    }
  }, [])
  const menuRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!menuOpen) return
    const close = (e: MouseEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setMenuOpen(false)
    }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [menuOpen])

  const signOut = async () => {
    setBusy('Signing out…')
    try {
      await api.logout()
    } catch {
      // Session may already be gone — either way, return to the front door.
    }
    onSignedOut()
  }

  const disconnect = async () => {
    if (!window.confirm('Disconnect Gmail? The agent will lose access until you reconnect.')) return
    setBusy('Disconnecting…')
    try {
      await api.disconnectGmail()
    } catch {
      // Fall through — reload state either way.
    }
    window.location.reload()
  }

  return (
    <header className="space-y-3">
      <div className="flex items-center justify-between">
        <p className="zi-h3">Zero Inbox</p>
        <div className="flex items-center gap-3">
          {me.zer0?.tenant && (
            <span
              className="zi-caption rounded-zi-r-sm bg-zi-bg-subtle px-2 py-1 text-zi-fg-muted"
              data-testid="header-tenant"
              title="Your Zer0 workspace"
            >
              {me.zer0.tenant}
            </span>
          )}
          <div className="relative" ref={menuRef}>
            <button
              type="button"
              className="zi-focusable flex items-center gap-2 rounded-zi-r-md border border-zi-border bg-zi-bg px-3 py-1.5"
              aria-haspopup="menu"
              aria-expanded={menuOpen}
              onClick={() => setMenuOpen((v) => !v)}
            >
              {me.picture_url ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={me.picture_url} alt="" className="h-6 w-6 rounded-full" />
              ) : (
                <span
                  aria-hidden
                  className="flex h-6 w-6 items-center justify-center rounded-full bg-zi-bg-inverse text-xs font-semibold text-white"
                >
                  {(me.name ?? me.email).charAt(0).toUpperCase()}
                </span>
              )}
              <span className="zi-body">{me.name ?? me.email}</span>
            </button>
            {menuOpen && (
              <div role="menu" className="zi-menu absolute right-0 z-10 mt-1 w-56 py-1">
                <p className="zi-caption px-3 py-1.5 text-zi-fg-faint">{me.email}</p>
                <button type="button" role="menuitem" className="zi-menuitem" onClick={signOut}>
                  {busy === 'Signing out…' ? busy : 'Sign out'}
                </button>
                <button type="button" role="menuitem" className="zi-menuitem" onClick={disconnect}>
                  {busy === 'Disconnecting…' ? busy : 'Disconnect Gmail'}
                </button>
              </div>
            )}
          </div>
        </div>
      </div>

      {readOnly && (
        <div
          role="status"
          data-testid="read-only-banner"
          className="rounded-zi-r-md border border-zi-border px-4 py-3"
        >
          <p className="zi-body">
            <strong>Read-only mode.</strong> inbox0 only reads your mailboxes (Gmail read-only access) and
            never changes, labels or archives mail. Cleaning runs are previews.
          </p>
        </div>
      )}

      {needsReconnect && (
        <div
          role="alert"
          data-testid="reconnect-banner"
          className="flex flex-wrap items-center justify-between gap-3 rounded-zi-r-md border border-zi-warn/40 bg-zi-warn-bg px-4 py-3"
        >
          <p className="zi-body text-zi-warn">
            <strong>Reconnect Gmail to continue.</strong> Google revoked or expired the
            connection — nothing was lost, and nothing runs until you reconnect.
          </p>
          <a href={reconnectUrl ?? LOGIN_URL} className="zi-btn zi-btn-primary no-underline">
            Reconnect Gmail
          </a>
        </div>
      )}
    </header>
  )
}
