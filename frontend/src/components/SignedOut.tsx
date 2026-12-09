'use client'

import { useEffect, useState } from 'react'
import { api, LOGIN_URL, ZER0_LOGIN_URL } from '../lib/api'

/**
 * The signed-out front door (spec/ui.md § Signed-out state): hero, one
 * "Sign in with Google" action, and the honesty band. The only backend call
 * is the secret-free `GET /api/health`, which says whether sign-in goes via
 * Zer0 (Phase 4) — same button, same look, plus a one-line caption.
 */
export function SignedOut() {
  const [viaZer0, setViaZer0] = useState(false)

  useEffect(() => {
    let alive = true
    api
      .health()
      .then((h) => alive && setViaZer0(h.zer0_issuer_configured))
      .catch(() => undefined) // health unreachable → legacy Google sign-in link
    return () => {
      alive = false
    }
  }, [])

  return (
    <main className="mx-auto flex min-h-screen max-w-[var(--zi-content-max)] flex-col items-center justify-center gap-10 px-6 py-16 text-center">
      <div className="max-w-xl space-y-4">
        <h1 className="zi-display">Zero Inbox</h1>
        <p className="zi-body-lg text-zi-fg-muted">
          One button cleans your Gmail inbox. The agent files each thread into categories you
          control, narrates every action in plain English as it happens, and one click undoes an
          entire run.
        </p>
      </div>

      <div className="flex flex-col items-center gap-2">
        <a
          href={viaZer0 ? ZER0_LOGIN_URL : LOGIN_URL}
          className="zi-btn zi-btn-primary zi-btn-lg no-underline"
          data-testid="sign-in"
        >
          Sign in with Google
        </a>
        {viaZer0 && (
          <p className="zi-caption text-zi-fg-muted" data-testid="sign-in-caption">
            One Google sign-in for all smallTech agents
          </p>
        )}
      </div>

      {/* The honesty band — what the agent does and does not do. */}
      <ul className="zi-body grid max-w-2xl gap-2 rounded-zi-r-lg border border-zi-border bg-zi-bg-subtle px-6 py-5 text-left text-zi-fg-muted sm:grid-cols-3 sm:gap-4">
        <li>
          <strong className="text-zi-fg">Headers only.</strong> It reads senders, subjects and the
          short snippet — never an email body.
        </li>
        <li>
          <strong className="text-zi-fg">Everything is undoable.</strong> Every change is recorded
          and reversible with one click per run.
        </li>
        <li>
          <strong className="text-zi-fg">INBOX only.</strong> Cleaning never reads or touches
          archived mail.
        </li>
      </ul>
      <p
        className="zi-body max-w-2xl rounded-zi-r-lg border border-zi-border bg-zi-bg-subtle px-6 py-4 text-left text-zi-fg-muted"
        data-testid="honesty-account0"
      >
        If you allow account0 (in Zer0), inbox0 passes invoice PDFs from your connected mailboxes to
        account0 on request — never stored here, never read by inbox0&rsquo;s AI.
      </p>
      <p
        className="zi-body max-w-2xl rounded-zi-r-lg border border-zi-border bg-zi-bg-subtle px-6 py-4 text-left text-zi-fg-muted"
        data-testid="honesty-zer0-mail"
      >
        If you use inbox0 from Zer0, Zer0 can search your connected mailboxes and read an email you ask
        about — never stored here, never read by inbox0&rsquo;s AI.
      </p>
    </main>
  )
}
