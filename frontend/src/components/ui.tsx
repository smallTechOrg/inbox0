'use client'

/** Shared primitives — one card, one badge, one spinner-with-label everywhere. */

export function Section({
  title,
  aside,
  children,
  id,
  testId,
}: {
  title: string
  aside?: React.ReactNode
  children: React.ReactNode
  /** Optional anchor (e.g. `mailboxes` for `/#mailboxes`). */
  id?: string
  testId?: string
}) {
  return (
    <section className="zi-card scroll-mt-6 p-5" id={id} data-testid={testId}>
      <div className="mb-4 flex items-center justify-between gap-3">
        <h2 className="zi-h2">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  )
}

/** Spinner is never alone — always carries its present-participle label. */
export function Loading({ label }: { label: string }) {
  return (
    <p className="zi-body flex items-center gap-2 text-zi-fg-muted" role="status">
      <span className="zi-spinner" aria-hidden />
      {label}
    </p>
  )
}

export function ErrorNote({
  message,
  onRetry,
  retryLabel = 'Try again',
}: {
  message: string
  onRetry?: () => void
  retryLabel?: string
}) {
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center gap-3 rounded-zi-r-md border border-zi-danger/30 bg-zi-danger-bg px-4 py-3"
    >
      <p className="zi-body text-zi-danger">{message}</p>
      {onRetry && (
        <button type="button" className="zi-btn zi-btn-secondary" onClick={onRetry}>
          {retryLabel}
        </button>
      )}
    </div>
  )
}

/**
 * The BINDING Phase-2 stub badge (spec/ui.md § Stub convention). Byte-exact
 * text — Playwright asserts on it. A stub must never look like a bug.
 */
export function Phase2Badge() {
  return (
    <span
      data-testid="phase2-stub-badge"
      className="zi-caption inline-flex items-center gap-1.5 rounded-zi-r-sm bg-zi-info-bg px-2.5 py-1 text-zi-info"
    >
      Coming in Phase 2 — not yet functional
    </span>
  )
}

/** A small neutral chip — purpose, tier, direction. */
export function Chip({
  children,
  tone = 'neutral',
  testId,
}: {
  children: React.ReactNode
  tone?: 'neutral' | 'ok' | 'warn' | 'info'
  testId?: string
}) {
  const style = {
    neutral: 'bg-zi-bg-subtle text-zi-fg-muted',
    ok: 'bg-zi-ok-bg text-zi-ok',
    warn: 'bg-zi-warn-bg text-zi-warn',
    info: 'bg-zi-info-bg text-zi-info',
  }[tone]
  return (
    <span
      data-testid={testId}
      className={`zi-caption inline-flex items-center whitespace-nowrap rounded-zi-r-sm px-2 py-0.5 ${style}`}
    >
      {children}
    </span>
  )
}

/**
 * A dismissible toast pinned bottom-right — used for the mailbox OAuth
 * callback errors (spec/api.md Phase 4). Always a plain sentence.
 */
export function Toast({ message, onDismiss }: { message: string; onDismiss: () => void }) {
  return (
    <div
      role="alert"
      data-testid="toast"
      className="fixed bottom-6 right-6 z-20 flex max-w-sm items-start gap-3 rounded-zi-r-md border border-zi-danger/30 bg-zi-danger-bg px-4 py-3 shadow-lg"
    >
      <p className="zi-body text-zi-danger">{message}</p>
      <button
        type="button"
        className="zi-focusable zi-caption text-zi-fg-muted"
        aria-label="Dismiss"
        onClick={onDismiss}
      >
        ✕
      </button>
    </div>
  )
}
