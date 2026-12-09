"""SQLAlchemy 2.0 models — the full Zero Inbox schema (spec/data.md).

Multi-user isolation is structural: **every table except `users` carries an
indexed `user_id` FK**, and every query filters by it. No email body is stored
anywhere — the largest text fragment is the ~90-char Gmail snippet. Only
Postgres-compatible types are used (String/Text/Integer/Float/Boolean/DateTime/
JSON) so the documented SQLite→Postgres migration is mechanical.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import false as sa_false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _uuid() -> str:
    return str(uuid.uuid4())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("zer0_tenant", "zer0_sub", name="uq_users_zer0_tenant_sub"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    picture_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    # Phase 4 (migration 0003): a user is (Zer0 tenant, Zer0 sub); null until linked.
    zer0_tenant: Mapped[str | None] = mapped_column(String(120), nullable=True)
    zer0_sub: Mapped[str | None] = mapped_column(String(255), nullable=True)


class GmailAccount(Base):
    """One row per connected mailbox (Phase 4: users 1—N gmail_accounts).

    ``purpose`` is ``primary`` (triage: read + labels; at most one per user —
    partial unique index) or ``invoices`` (read-only, invoice finder). Disconnect
    deletes the row; a failed refresh flips status to `needs_reconnect`;
    reconnect overwrites the token.
    """

    __tablename__ = "gmail_accounts"
    __table_args__ = (
        UniqueConstraint("user_id", "google_email", name="uq_gmail_accounts_user_email"),
        Index(
            "uq_gmail_accounts_one_primary",
            "user_id",
            unique=True,
            sqlite_where=text("purpose = 'primary'"),
            postgresql_where=text("purpose = 'primary'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    google_email: Mapped[str] = mapped_column(String(320), nullable=False)
    refresh_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="connected")
    connected_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    purpose: Mapped[str] = mapped_column(
        String(16), nullable=False, default="primary", server_default="primary"
    )
    #: Space-separated granted OAuth scopes.
    scopes: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_categories_user_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    rule: Mapped[str] = mapped_column(String(32), nullable=False, default="label_only")
    gmail_label_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # The reserved "Needs review" category — not deletable (409 at the API).
    is_needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    # Sub-categories (e.g. Invoices under Finance) — spec/data.md § categories.
    parent_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("categories.id"), nullable=True
    )
    # Fixed Gmail label override (e.g. "Finance/Invoices"); default is ZI/<name>.
    gmail_label_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # "Apply labels in Gmail" — the user's explicit promotion to live writes.
    auto_apply: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa_false()
    )


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    trigger: Mapped[str] = mapped_column(String(32), nullable=False, default="clean_chunk")
    chunk_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=50)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    threads_decided: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    counts_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    llm_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    est_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    fallback_events: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    interrupt_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ThreadDecision(Base):
    """The per-thread decision index — never-redo + ledger core.

    `gmail_thread_id` is unique **per user**: re-triaging an undone thread
    UPDATES this row (repointing run_id, clearing `undone`) rather than
    inserting a second one.
    """

    __tablename__ = "thread_decisions"
    __table_args__ = (
        UniqueConstraint("user_id", "gmail_thread_id", name="uq_thread_decisions_user_thread"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("runs.id"), nullable=False, index=True
    )
    gmail_thread_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sender: Mapped[str] = mapped_column(String(500), nullable=False)
    subject: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    snippet: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    category_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("categories.id"), nullable=False, index=True
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="llm")
    undone: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class Mutation(Base):
    """The audit trail. Written BEFORE the Gmail call it describes.

    Undo = for each non-undone row of the run, newest first, apply the inverse
    (see domain.enums.MUTATION_INVERSE) and stamp `undone_at`.
    """

    __tablename__ = "mutations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("runs.id"), nullable=False, index=True
    )
    gmail_thread_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    label_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # True = dry-run: audited, Gmail never called (architecture.md § Gmail Write Mode).
    simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa_false()
    )
    applied_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class RunEvent(Base):
    """Persisted feed events — enable SSE replay on reconnect (`?after_seq`)."""

    __tablename__ = "run_events"
    __table_args__ = (UniqueConstraint("run_id", "seq", name="uq_run_events_run_seq"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("runs.id"), nullable=False, index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    sentence: Mapped[str] = mapped_column(Text, nullable=False)
    detail_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class LlmCall(Base):
    """Cost ledger — one row per provider call; cumulative totals are aggregates.

    Phase 4: ``provider`` = ``router0``; ``routed_provider`` = the upstream from
    ``X-Router0-Provider``; ``purpose`` = ``triage`` | ``invoice_finder``;
    ``run_id`` is null for invoice-finder calls.
    """

    __tablename__ = "llm_calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    run_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("runs.id"), nullable=True, index=True
    )
    purpose: Mapped[str] = mapped_column(
        String(32), nullable=False, default="triage", server_default="triage"
    )
    routed_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    est_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    was_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class SenderProfile(Base):
    """Phase 2 — repeat-sender LLM bypass. Schema lands day one so the never-redo
    index and Phase-2 code share one migration-free database."""

    __tablename__ = "sender_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", "sender_address", name="uq_sender_profiles_user_sender"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    sender_address: Mapped[str] = mapped_column(String(320), nullable=False)
    category_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("categories.id"), nullable=False, index=True
    )
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_from: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class InboxSnapshot(Base):
    """The mini-audit result (read-only inbox stats)."""

    __tablename__ = "inbox_snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    total_inbox_threads: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unread: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    oldest_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    top_senders_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    category_tab_counts_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


# --------------------------------------------------------------------------
# Phase 4 (cross-repo P13) — migration 0003_mailboxes_invoice_finder
# --------------------------------------------------------------------------


class InvoiceFindRun(Base):
    """One ``find_invoices`` call (metadata only)."""

    __tablename__ = "invoice_find_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    month: Mapped[str] = mapped_column(String(7), nullable=False)  # YYYY-MM
    window_from: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    window_to: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    caller: Mapped[str] = mapped_column(String(16), nullable=False)  # zer0|account0|dashboard
    act_sub: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mailboxes_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    candidates: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class InvoiceCandidate(Base):
    """A message a find run returned — the allowlist ``get_invoice_document`` checks.

    Metadata only; never bytes or bodies. Rows older than 7 days are purged
    (``invoices.retention``).
    """

    __tablename__ = "invoice_candidates"
    __table_args__ = (
        UniqueConstraint(
            "find_run_id", "mailbox", "message_id", name="uq_invoice_candidates_run_mailbox_msg"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    find_run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("invoice_find_runs.id"), nullable=False, index=True
    )
    mailbox: Mapped[str] = mapped_column(String(320), nullable=False)
    message_id: Mapped[str] = mapped_column(String(64), nullable=False)
    thread_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    email_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    from_addr: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    to_addrs: Mapped[str] = mapped_column(Text, nullable=False, default="")
    subject: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    direction_hint: Mapped[str] = mapped_column(String(16), nullable=False, default="received")
    tier: Mapped[str] = mapped_column(String(16), nullable=False, default="unscreened")
    attachments_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    body_candidate: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa_false()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, nullable=False, index=True
    )


class DocumentFetch(Base):
    """Audit of one ``get_invoice_document`` attempt — size + SHA-256, never bytes."""

    __tablename__ = "document_fetches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    mailbox: Mapped[str] = mapped_column(String(320), nullable=False)
    message_id: Mapped[str] = mapped_column(String(64), nullable=False)
    part: Mapped[str] = mapped_column(String(64), nullable=False)  # attachment part id | body
    caller: Mapped[str] = mapped_column(String(16), nullable=False)
    act_sub: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mime: Mapped[str | None] = mapped_column(String(200), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)  # ok|refused|error
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    # attachment | hosted_link | body_render (ok rows); link_host = host only, never a URL
    source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    link_host: Mapped[str | None] = mapped_column(String(255), nullable=True)



class MailAccess(Base):
    """Audit of one ``search_mail`` / ``read_mail`` MCP call (spec/data.md › mail_accesses) — never a body."""

    __tablename__ = "mail_accesses"
    __table_args__ = (Index("ix_mail_accesses_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    tool: Mapped[str] = mapped_column(String(16), nullable=False)  # search_mail | read_mail
    caller: Mapped[str] = mapped_column(String(16), nullable=False)
    act_sub: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mailboxes: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    query: Mapped[str | None] = mapped_column(String(500), nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(300), nullable=True)
    result_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    body_chars: Mapped[int | None] = mapped_column(Integer, nullable=True)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=sa_false())
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)  # ok | refused | error
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

# --- Free-text length safety (Phase 5 / P15: Postgres enforces VARCHAR(n)) ---------

#: Columns holding text copied from mail headers / Gmail / profiles. SQLite never
#: enforced their declared length; Postgres rejects an over-long value (a 500 on a
#: long Subject). These — and only these — are clipped to their length on write.
#: Identifier columns are deliberately absent: an over-long id is a bug and must fail.
_FREE_TEXT_COLUMNS: dict[str, tuple[str, ...]] = {
    "users": ("name",),
    "thread_decisions": ("sender", "subject", "snippet"),
    "mutations": ("label_name",),
    "invoice_candidates": ("from_addr", "subject"),
    "document_fetches": ("mime", "link_host"),
    "mail_accesses": ("mailboxes", "query", "subject"),
}


def truncate_free_text_columns() -> set[tuple[str, str]]:
    """``{(table, column)}`` clipped to their declared length on insert/update."""
    return {(t, c) for t, cols in _FREE_TEXT_COLUMNS.items() for c in cols}


def _clip_free_text(_mapper, _connection, target) -> None:
    table = target.__table__
    for name in _FREE_TEXT_COLUMNS.get(table.name, ()):
        value = getattr(target, name, None)
        limit = getattr(table.c[name].type, "length", None)
        if isinstance(value, str) and limit and len(value) > limit:
            setattr(target, name, value[:limit])


def _install_free_text_clipping() -> None:
    from sqlalchemy import event

    for mapper in Base.registry.mappers:
        if mapper.local_table.name in _FREE_TEXT_COLUMNS:
            event.listen(mapper, "before_insert", _clip_free_text)
            event.listen(mapper, "before_update", _clip_free_text)


_install_free_text_clipping()
