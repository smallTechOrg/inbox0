# Agent Graph — Triage Run

Framework: **LangGraph**. Pattern: linear pipeline with a batch loop and an
error-handler edge (no deep-read escalation, no planner — a single cheap batched
classification pass; see `harness/patterns/agentic-ai.md` "pipeline" pattern).

## State

```python
class RunState(TypedDict):
    run_id: str
    user_id: str
    chunk_limit: int                 # 50 (Phase 1) … 100 (Phase 2)
    threads: list[ClassifierView]    # undecided INBOX threads, newest first
    batches: list[list[ClassifierView]]
    batch_index: int
    decisions: list[Decision]        # this run's decisions so far
    counts: dict[str, int]           # per-category
    cost: CostTotals                 # calls, tokens, est_cost, fallback_events
    error: str | None                # human-readable; set only by error handler
```

`ClassifierView` holds ONLY the privacy-allowed fields (see architecture.md).
`Decision` = thread_id, category_id, confidence (0–1), one-line reason, needs_review.

## Nodes

| Node | Does |
|---|---|
| `load_chunk` | Fetch up to `chunk_limit` INBOX threads newest-first; drop any `gmail_thread_id` already in `thread_decisions` for this user (never-redo). Emit `chunk_loaded`. Empty chunk → straight to `finalize` ("inbox chunk clean"). |
| `match_profiles` | (Phase 2; Phase 1 pass-through) Decide threads whose sender has a `sender_profiles` row — no LLM. Emit one feed event each. |
| `classify_batch` | One `classify_batch()` LLM call for the next ≤25 undecided threads against the user's current taxonomy (fetched fresh each run — the agent adapts to edits). Confidence < 0.7 ⇒ keep best-guess category AND set `needs_review`. Persist each decision row immediately. Emit per-thread feed events with reasoning + cost ticker update. |
| `apply_actions` | For each new decision: apply the category's rule — always add the category label; `auto_archive` rule also removes INBOX; `needs_review` additionally adds the "Needs review" label. Audit row written before each Gmail call. Serial per run. |
| `error_handler` | Any node exception: persist run status `interrupted` with a human-readable reason (rate limit / reconnect Gmail / provider down), emit `run_interrupted`, go to `finalize`. Work already persisted stays; the next `POST /runs` resumes. |
| `finalize` | Write run totals + status (`completed`/`interrupted`), emit `run_finished`. Always runs. |

## Edges

```
START → load_chunk → match_profiles → classify_batch → apply_actions
apply_actions → classify_batch        # while batch_index < len(batches)
apply_actions → finalize              # when all batches done
load_chunk → finalize                 # empty chunk
(any node exception) → error_handler → finalize → END
```

## Concurrency & Resumability

- One active run per user (enforced at `POST /runs`; a second trigger while running
  returns the active run_id).
- Batches are sequential; Gmail mutations are serial. Within `classify_batch` the
  single LLM call covers the whole batch (that IS the batching).
- Resumability is **data-driven, not checkpoint-driven**: `thread_decisions` is the
  source of truth. A resumed run re-enters `load_chunk`, which skips decided
  threads; decided-but-unapplied decisions (decision row exists, no audit row) are
  re-applied idempotently. No LangGraph checkpointer needed.

## LLM Call Contract (inside `classify_batch`)

- Prompt: `src/prompts/classify.md` + taxonomy (names, descriptions) + batch of
  `ClassifierView`s. Output: strict JSON list of `{thread_id, category, confidence,
  reason}`; unparseable entries → `needs_review` with reason "classifier output
  invalid", never a crash.
- Provider: router0 only (`INBOX0_LLM_MODEL`, default `claude-haiku-5-5`); router0 does the provider
  failover, 30s hard timeout; a router0 failure interrupts the run resumably (no client-side `fallback` event).

## Assembly

```python
g = StateGraph(RunState)
for name in ("load_chunk", "match_profiles", "classify_batch", "apply_actions",
             "error_handler", "finalize"):
    g.add_node(name, wrap_with_error_edge(node_fns[name]))  # exceptions → error_handler
g.set_entry_point("load_chunk")
g.add_conditional_edges("load_chunk", has_threads, {True: "match_profiles", False: "finalize"})
g.add_edge("match_profiles", "classify_batch")
g.add_edge("classify_batch", "apply_actions")
g.add_conditional_edges("apply_actions", more_batches, {True: "classify_batch", False: "finalize"})
g.add_edge("error_handler", "finalize")
g.add_edge("finalize", END)
agent = g.compile()
```

`src/graph/runner.py` exposes `run_triage(user_id, run_id)`; the API starts it as a
FastAPI background task and streams its events over SSE.

## Invoice finder (Phase 4 / cross-repo P13) — AI-native lens

| Opportunity | Decision |
|---|---|
| Is this thread an invoice candidate? | **Routing + resource-aware optimisation** (agentic-ai.md #2, #16): rule tier → sender-history tier → ONE batched metadata-only LLM call per ≤ 25 leftover threads (≤ 8 per find) → `unscreened`. Not a LangGraph graph: a find is a synchronous request with a bounded loop, no resumability need (account0 re-calls), so plain functions in `src/invoices/finder.py`. |
| Read the invoice itself (amounts, In/Out) | **Not inbox0's job** — account0 extracts with its own model. inbox0's AI never sees bodies or bytes (privacy boundary). |
| Answer "which invoices did we get?" in Slack | **MCP / tool use** (#10, #5): Zer0's model calls `find_invoices`; inbox0 adds no model to that path. |
| "Find / read my mail about X" in Slack (Phase 6) | **MCP / tool use**: Zer0's model writes the Gmail query and calls `search_mail`, then `read_mail`; inbox0 adds no model to that path (no query rewriting, no summarising — bodies never reach inbox0's LLM). |
| Agent-to-agent with account0 | **A2A** (#15) via MCP with Zer0-sanctioned delegation (`act`, scope); **guardrails** (#18): candidate allowlist, delegated-only tool, import-lint isolation of `documents.py` from `src/llm/`. |

### Invoice candidate tier (LLM call contract)
- Prompt `src/prompts/invoice_candidate.md` + up to 25 `ClassifierView`s (the same privacy-bounded type, plus
  `direction_hint`). Output strict JSON list `{thread_id, kind: invoice|receipt|proforma|quote|statement|other,
  confidence}`; `invoice`/`receipt` with confidence ≥ 0.5 → candidate (`tier=llm`); unparseable → treat that batch
  as `unscreened`, never a crash.
- Provider: router0 (`INBOX0_LLM_MODEL`, default `claude-haiku-5-5`), hard timeout; logged to `llm_calls` with
  `purpose=invoice_finder`; a router0 failure degrades the tier to `unscreened` (account0 still filters).
- The payload-spy test of Phase 1 is extended to this call.
