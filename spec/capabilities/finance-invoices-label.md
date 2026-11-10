# Capability: Finance/Invoices Label (account0 hand-off)

## What It Does
Files threads that carry an invoice, bill, receipt or tax-document attachment into a
**Finance › Invoices** sub-category and applies the real Gmail label
**`Finance/Invoices`** (nested under `Finance`), so the separate local agent
**account0** (accounting/GST co-pilot) can pick them up. This is the first slice of
Phase 2 and the first — and only — live Gmail write: adding/removing labels.

## The account0 contract (binding)
| Term | Value |
|---|---|
| Gmail label | exactly `Finance/Invoices` (parent label `Finance` is ensured too, so Gmail nests it). No `ZI/` prefix — this name is the interface. |
| What qualifies | a thread with at least one PDF or image attachment (`application/pdf`, `image/*`, or a `.pdf/.png/.jpg/.jpeg/.heic/.webp/.tif/.tiff` filename) that is an invoice, bill, receipt or tax document — vendor invoices, SaaS receipts, GST invoices / credit-debit notes, TDS certificates (Form 16/16A), 26AS/AIS, challans |
| What never qualifies | a thread with no PDF/image attachment, even if the subject says "invoice" (it stays plain Finance) |
| Inbox state | label only — the thread is **never** archived, trashed, spammed or deleted by this slice |
| Removal | undoing the run removes the `Finance/Invoices` labels that run added (one click) |
| account0's side | **read-only**: account0 lists/reads threads carrying `Finance/Invoices` and never mutates Gmail. inbox0 owns the label. |

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| ClassifierView incl. attachment metadata (filename + mime type only) | privacy-bounded metadata | Gmail API (partial-response fetch, see architecture.md) | yes |
| Sender history | prior non-undone Invoices decisions per sender | `thread_decisions` | no |
| "Apply in Gmail" promotion | `categories.auto_apply` | taxonomy panel toggle | yes (for live writes) |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Invoices decisions (`source=rule` / `profile` / `llm`) | records | ledger + feed |
| `add_label Finance/Invoices` audit rows (`simulated=false` only when promoted) | audit rows | [run-undo-audit](run-undo-audit.md) |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Gmail API | ensure labels `Finance`, `Finance/Invoices`; `threads.modify` add/remove that label | interrupt-with-reason; resumable |

## Business Rules
- Tiers, cheapest first (no LLM when a tier decides): (1) **rule** — qualifying
  attachment + an invoice keyword in attachment filename / subject / sender address /
  snippet; (2) **sender history** — qualifying attachment + the sender already has ≥2
  non-undone Invoices decisions; (3) **LLM** — may pick Invoices, but a pick without a
  qualifying attachment is demoted to Finance.
- Rule is fixed `label_only` (like "Needs review"); the label name is fixed and survives
  a category rename.
- Live writes are opt-in per category: nothing reaches Gmail until the user flips that
  category's **Apply labels in Gmail** toggle (the explicit promotion to automatic).
  Pressing "Clean my inbox" is the per-run approval. Every other effect stays dry-run
  (audited, `simulated=true`, Gmail untouched) — see architecture.md § Gmail write mode.
- Email bodies and attachment contents are never fetched or sent to the LLM.

## Success Criteria
- [ ] A thread with `invoice-123.pdf` from a new vendor is filed Invoices by the rule tier with zero LLM calls.
- [ ] A thread without a PDF/image attachment is never labelled `Finance/Invoices`.
- [ ] With Invoices promoted, the audit row for its label is `simulated=false`; unpromoted categories and every `remove_inbox` are `simulated=true`.
- [ ] Undo removes the `Finance/Invoices` labels the run added; simulated rows are undone without any Gmail call.
- [ ] Existing users get the Invoices sub-category via migration; new users via seed.

> **Assumed:** "approve a cluster" from the brief maps onto this spec's flow as the
> per-category "Apply labels in Gmail" toggle (promotion) plus the manual "Clean my
> inbox" press; there is no cluster-approval queue in this spec.
> **Assumed:** the agent may create the plain `Finance` parent label (outside `ZI/`)
> purely so Gmail nests `Finance/Invoices`; it never puts that parent label on threads.
