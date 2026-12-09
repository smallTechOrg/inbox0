'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, isGmailReconnect, isSignedOut, mailboxConnectUrl } from '../lib/api'
import type { AuditSnapshot, Category, Mailbox, Me, Run } from '../lib/types'
import { useRunFeed } from '../lib/useRunFeed'
import { ActivityFeed } from './ActivityFeed'
import { CommandStrip } from './CommandStrip'
import { Header } from './Header'
import { InvoiceAccessLog } from './InvoiceAccessLog'
import { MailAccessLog } from './MailAccessLog'
import { InvoiceFinder } from './InvoiceFinder'
import { MailboxesSection } from './MailboxesSection'
import { CostsStub, LedgerStub, ProfilesStub } from './Phase2Stubs'
import { RunTimeline } from './RunTimeline'
import { TaxonomyPanel } from './TaxonomyPanel'
import { ErrorNote, Toast } from './ui'

/** `?mailbox_error=<code>` from the mailbox OAuth callback → a plain sentence. */
const MAILBOX_ERROR_TEXT: Record<string, string> = {
  mailbox_email_missing:
    'Google did not return an email address for that mailbox — try connecting it again.',
  oauth_failed: 'Connecting the mailbox did not finish at Google — try again.',
}

/**
 * The one-surface signed-in dashboard (spec/ui.md), top to bottom:
 * header → command strip → mailboxes (§9) → live feed → run timeline →
 * invoice finder (§10) → invoice access log (§11) → taxonomy → Phase-2 stubs.
 */
export function Dashboard({ me, onSignedOut }: { me: Me; onSignedOut: () => void }) {
  const [needsReconnect, setNeedsReconnect] = useState(me.gmail_status === 'needs_reconnect')

  const [audit, setAudit] = useState<AuditSnapshot | null>(null)
  const [auditState, setAuditState] = useState<'loading' | 'ready' | 'error'>('loading')

  const [categories, setCategories] = useState<Category[]>([])
  const [taxonomyLoading, setTaxonomyLoading] = useState(true)
  const [taxonomyError, setTaxonomyError] = useState<string | null>(null)

  const [runs, setRuns] = useState<Run[]>([])
  const [runsError, setRunsError] = useState<string | null>(null)

  const [activeRunId, setActiveRunId] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const [startError, setStartError] = useState<string | null>(null)

  const auditedOnce = useRef(false)

  // Phase 4: mailboxes. `null` from /api/me = a pre-Phase-4 backend → legacy
  // single-Gmail behaviour (gmail_status only).
  const mailboxesSupported = me.mailboxes != null
  const [mailboxes, setMailboxes] = useState<Mailbox[]>(me.mailboxes ?? [])
  const [mailboxesLoading, setMailboxesLoading] = useState(true)
  const [mailboxesError, setMailboxesError] = useState<string | null>(null)
  const [toast, setToast] = useState<string | null>(null)

  /** Route every API failure through one policy: signed-out → front door,
   *  gmail_reconnect → the banner (the only token-error surface). */
  const handleFailure = useCallback(
    (e: unknown): string => {
      if (isSignedOut(e)) {
        onSignedOut()
        return 'Signed out.'
      }
      if (isGmailReconnect(e)) {
        setNeedsReconnect(true)
        return 'Reconnect Gmail to continue.'
      }
      return e instanceof ApiError ? e.message : 'Something went wrong — try again.'
    },
    [onSignedOut],
  )

  const refreshRuns = useCallback(async () => {
    try {
      const list = await api.runs.list()
      setRuns(list)
      setRunsError(null)
      // Reattach to an in-flight run after a reload (reconnect-safe feed).
      const running = list.find((r) => r.status === 'running')
      setActiveRunId((cur) => cur ?? running?.id ?? null)
    } catch (e) {
      setRunsError(handleFailure(e))
    }
  }, [handleFailure])

  const refreshTaxonomy = useCallback(async () => {
    setTaxonomyError(null)
    try {
      setCategories(await api.taxonomy.list())
    } catch (e) {
      setTaxonomyError(handleFailure(e))
    } finally {
      setTaxonomyLoading(false)
    }
  }, [handleFailure])

  const refreshMailboxes = useCallback(async () => {
    setMailboxesLoading(true)
    setMailboxesError(null)
    try {
      const list = await api.mailboxes.list()
      setMailboxes(list)
      const primary = list.find((m) => m.purpose === 'primary')
      setNeedsReconnect(primary?.status === 'needs_reconnect')
    } catch (e) {
      setMailboxesError(handleFailure(e))
    } finally {
      setMailboxesLoading(false)
    }
  }, [handleFailure])

  // Mailbox OAuth callback lands on `/#mailboxes` or `/?mailbox_error=<code>#mailboxes`.
  useEffect(() => {
    const url = new URL(window.location.href)
    const code = url.searchParams.get('mailbox_error')
    if (code) {
      setToast(MAILBOX_ERROR_TEXT[code] ?? 'Connecting the mailbox failed — try again.')
      url.searchParams.delete('mailbox_error')
      window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`)
    }
    void refreshMailboxes().then(() => {
      if (window.location.hash === '#mailboxes') {
        document.getElementById('mailboxes')?.scrollIntoView({ block: 'start' })
      }
    })
  }, [refreshMailboxes])

  const runAudit = useCallback(async () => {
    setAuditState('loading')
    try {
      setAudit(await api.runAudit())
      setAuditState('ready')
    } catch (e) {
      handleFailure(e)
      setAuditState('error')
    }
  }, [handleFailure])

  // First load: taxonomy + runs + latest audit; first visit auto-audits.
  useEffect(() => {
    void refreshTaxonomy()
    void refreshRuns()
    ;(async () => {
      try {
        const latest = await api.latestAudit()
        if (latest) {
          setAudit(latest)
          setAuditState('ready')
        } else if (!auditedOnce.current) {
          auditedOnce.current = true
          await runAudit()
        }
      } catch (e) {
        handleFailure(e)
        // No snapshot endpoint result — try running a fresh audit once.
        if (!auditedOnce.current && !isGmailReconnect(e)) {
          auditedOnce.current = true
          await runAudit()
        } else {
          setAuditState('error')
        }
      }
    })()
  }, [refreshTaxonomy, refreshRuns, runAudit, handleFailure])

  // The live feed for the active run.
  const feed = useRunFeed(activeRunId)
  useEffect(() => {
    if (!feed.terminalType) return
    // Run ended — collapse the feed to its run card and refresh counts.
    setActiveRunId(null)
    void refreshRuns()
    void runAudit()
  }, [feed.terminalType, refreshRuns, runAudit])

  const startRun = async () => {
    setStarting(true)
    setStartError(null)
    try {
      const { run_id } = await api.runs.start()
      setActiveRunId(run_id)
      void refreshRuns()
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        // A run is already active — attach to it instead of erroring.
        await refreshRuns()
      } else {
        setStartError(handleFailure(e))
      }
    } finally {
      setStarting(false)
    }
  }

  const latest = runs[0] ?? null
  const runActive = activeRunId != null
  const resume = !runActive && latest?.status === 'interrupted'
  const primary = mailboxes.find((m) => m.purpose === 'primary') ?? null
  const hasPrimary = mailboxesSupported ? primary != null : me.gmail_status !== 'none'
  const disabledReason = needsReconnect
    ? 'Reconnect Gmail first — the agent has no access right now.'
    : !hasPrimary && !(mailboxesSupported && mailboxesLoading)
      ? 'No Gmail mailbox is connected for cleaning.'
      : null
  // With multi-mailbox support, (re)connecting always goes through per-mailbox consent;
  // the legacy /auth/google/login is refused when sign-in goes through Zer0.
  const reconnectUrl = mailboxesSupported
    ? mailboxConnectUrl('primary', primary?.address)
    : null
  const you = me.name ?? me.email

  const activeRun = activeRunId ? (runs.find((r) => r.id === activeRunId) ?? null) : null

  return (
    <main className="mx-auto max-w-[var(--zi-content-max)] space-y-6 px-6 py-8">
      <Header
        me={me}
        needsReconnect={needsReconnect}
        reconnectUrl={reconnectUrl}
        onSignedOut={onSignedOut}
      />

      <CommandStrip
        audit={audit}
        auditState={auditState}
        onRetryAudit={() => void runAudit()}
        runActive={runActive}
        disabledReason={disabledReason}
        resume={resume}
        onClean={() => void startRun()}
        starting={starting}
        primaryAddress={primary?.address ?? null}
        connectPrimaryUrl={
          mailboxesSupported && !hasPrimary && !mailboxesLoading ? mailboxConnectUrl('primary') : null
        }
      />

      {mailboxesSupported && (
        <MailboxesSection
          mailboxes={mailboxes}
          loading={mailboxesLoading}
          error={mailboxesError}
          onRetry={() => void refreshMailboxes()}
          onChanged={() => void refreshMailboxes()}
        />
      )}

      {startError && <ErrorNote message={startError} onRetry={() => void startRun()} />}

      {runActive && (
        <ActivityFeed feed={feed} chunkLimit={activeRun?.chunk_limit ?? 50} />
      )}

      {runsError ? (
        <ErrorNote message={runsError} onRetry={() => void refreshRuns()} />
      ) : (
        <RunTimeline
          runs={runs.filter((r) => r.id !== activeRunId)}
          onChanged={() => void refreshRuns()}
        />
      )}

      {mailboxesSupported && (
        <>
          <InvoiceFinder onFailure={handleFailure} />
          <InvoiceAccessLog you={you} onFailure={handleFailure} />
          <MailAccessLog you={you} onFailure={handleFailure} />
        </>
      )}

      <TaxonomyPanel
        categories={categories}
        loading={taxonomyLoading}
        loadError={taxonomyError}
        onChanged={() => void refreshTaxonomy()}
      />

      <LedgerStub />
      <CostsStub />
      <ProfilesStub />

      {toast && <Toast message={toast} onDismiss={() => setToast(null)} />}
    </main>
  )
}
