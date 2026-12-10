# Zero Inbox Agent — Notes for AI Sessions

A spec-driven, multi-user Gmail triage agent: FastAPI + LangGraph + SQLite backend (`src/`),
Next.js dashboard (`frontend/`). The spec in `spec/` is the source of truth — **read it before
writing application code**, in this order: `roadmap.md`, `architecture.md`, `capabilities/`,
`data.md`, `api.md`, `ui.md`, `agent.md`.

Build workflow (spec-first phases, testing gates, fix/sync flows) is provided by pre-installed
skills — nothing workflow-related lives in this repo.

## Hard rules

- Spec wins over code; reconcile drift toward the spec.
- Email **bodies never go to inbox0's LLM** — classification uses sender/subject/headers/Gmail
  signals/snippet only (enforced by a payload-spy test). The only paths that read a body are
  `invoices/documents.py` (PDFs to account0) and `mail_access/reader.py` (`read_mail` to Zer0, at the
  user's request) — never stored, import-lint isolated from `src/llm/`.
- Every Gmail mutation is audited before it happens and reversible per run; never delete mail.
- LLM: router0 only (OpenAI-compatible gateway, `INBOX0_LLM_API_KEY`/`INBOX0_LLM_BASE_URL`/`INBOX0_LLM_MODEL`);
  router0 does provider failover; hard per-call timeouts. No other LLM vendors or direct provider calls.
- Tests run against the real LLM/API keys in `.env`; the test-isolation guard must keep the live
  Gmail account untouched — never weaken it.
- Commit every logical unit of work; never leave the tree dirty.

## Running

Backend: `uv run python -m src` (port 8001). Frontend: `pnpm --dir frontend dev` (port 3000).
Migrations: `uv run alembic upgrade head`. Tests: `uv run pytest`.
