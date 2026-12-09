# UI — The Single Dashboard

One page (`/`). No other routes except the signed-out front door on the same page.
Screen sprawl was the old design's core pain: every feature is a **section of one
dashboard**, not a screen.

## Signed-out state

Hero + "Sign in with Google" button + a short honesty band: what the agent reads
(headers + snippet, never bodies), that everything is undoable, INBOX-only.

## Signed-in dashboard (top to bottom)

0. **Write-mode banner** (pinned, always visible): "Labelling ON for categories set
   to 'Apply labels in Gmail' (e.g. Finance › Invoices → `Finance/Invoices`).
   Everything else — archiving and all other categories — is DRY RUN: recorded,
   nothing changed in Gmail."

1. **Header** — product name, user avatar/menu (sign out, disconnect Gmail). If
   `needs_reconnect`: a persistent banner "Reconnect Gmail to continue" with the
   OAuth button — the only error surface for token problems.
2. **Command strip** — the big **"Clean my inbox"** button (disabled with reason
   while a run is active; reads "Resume cleaning" if last run was interrupted) +
   inbox-state counts from the latest audit (total in INBOX, unread, oldest,
   remaining-to-decide). First visit auto-triggers the mini-audit with a visible
   "auditing your inbox…" progress state.
3. **Live activity feed** (visible while a run is active, collapses to the run card
   after) — streaming one-sentence actions ("Filed 'ACME invoice' → Finance —
   archived"), each expandable to show the model's reasoning + confidence;
   progress bar (n/50) and per-category running counts; cost ticker (calls, tokens,
   est. $) that also surfaces fallback events ("NVIDIA timed out — switched to
   router0 for this batch"). Reconnect-safe: reload replays the feed via
   `?after_seq`.
4. **Run timeline** — past runs as cards: when, threads, per-category counts, cost,
   status badge (`completed`/`interrupted`/`undone`), and a one-click **Undo this
   run** button with confirm; undo progress streams into the card. Interrupted
   cards say why in plain English.
5. **Taxonomy panel** — category chips with per-category rule selector
   ("Label only" / "Label + archive"), an **Apply labels in Gmail** toggle (off = dry
run), inline rename, add, delete; sub-categories render as "Finance › Invoices" with
their fixed Gmail label shown; "Needs review"
   chip is pinned and highlighted; low-confidence flag explained here. Edits apply
   to the next chunk ("the agent adapts").
6. **Ledger section** — *Phase 1: labelled stub.* A designed panel with search box
   and empty result table under a badge: **"Coming in Phase 2 — not yet
   functional."** Phase 2 wires it: search by sender/subject/category, rows show
   decision, one-line reason, needs-review flag, undo state.
7. **Costs section** — *Phase 1: the live ticker is real; the historical dashboard
   is a labelled stub* with the same "Coming in Phase 2" badge. Phase 2: per-run
   cost cards + cumulative totals + fallback-event counts.
8. **Sender profiles** — *Phase 1: labelled stub.* Phase 2: list of learned
   profiles ("GitHub → Notifications, 41 hits"), delete/add.

## Phase 4 additions (cross-repo P13) — still one dashboard

- **Signed-out state**: the "Sign in with Google" button goes via Zer0 when configured (same look; small caption
  "One Google sign-in for all smallTech agents"). The honesty band gains: "If you allow account0 (in Zer0), inbox0
  passes invoice PDFs from your connected mailboxes to account0 on request — never stored here, never read by
  inbox0's AI."
- **Header**: tenant name next to the avatar when signed in via Zer0.
- **9. Mailboxes section** (anchor `#mailboxes`, placed after the command strip): one row per mailbox — address,
  purpose chip ("Triage + invoices" for primary, "Invoices (read-only)"), status (`connected` green /
  "Reconnect" button), connected/last used; **Disconnect** with confirm. Buttons **Connect another mailbox (for
  invoices)** and, when none exists, **Connect Gmail for cleaning** (primary). Empty state: "No mailbox connected.
  Connect the mailboxes that receive vendor bills or send your sales invoices."
- **10. Invoice finder section**: month picker (default last month) + **Find invoices** → per-mailbox counts
  ("tools@… 23 candidates · admin@… 9 · sai@… needs reconnect") and a table (date, mailbox, In/Out hint from
  sent/received, from/to, subject, attachments or "email body", tier). Metadata only; no download buttons. Caption:
  "account0 collects these when you click Collect month there."
- **11. Invoice access log**: last 50 `document_fetches` — time, "account0 for <you>", mailbox, subject, file name,
  size, outcome. Empty state: "account0 has not fetched any invoice yet."
- The write-mode banner is unchanged (the finder never writes to Gmail).

## Phase 6 additions (SMA-175)

- **Signed-out honesty band** gains: "If you use inbox0 from Zer0, Zer0 can search your connected mailboxes and read
  an email you ask about — never stored here, never read by inbox0's AI." (`data-testid="honesty-zer0-mail"`)
- **12. Mail access log** (anchor `#mail-access`, after the Invoice access log): last 50 `mail_accesses` — time,
  "Zer0 for <you>", what (search: the query in monospace + "n results"; read: the subject + "n characters", "(clipped)"
  when truncated), mailbox(es), outcome chip + reason. Refresh button. Empty state: "Zer0 has not searched or read
  your mail yet." No body text is ever shown. There is no search box: Zer0 is the interface.

## Stub convention (binding)

Every non-functional surface carries the same visual badge component ("Coming in
Phase 2 — not yet functional") and disabled inputs — a stub must never be mistakable
for a bug. Playwright asserts the badges exist in Phase 1 and are gone in Phase 2.

## States & polish (first-time-right bar)

Loading, empty ("Inbox chunk clean — nothing to do"), interrupted, and
gmail_reconnect states are designed, not defaulted. No raw JSON, no spinners
without text, dark-friendly neutral styling.
