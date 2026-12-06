"""mailboxes + invoice finder (cross-repo P13): spec/data.md "Phase 4 additions"

- users: zer0_tenant, zer0_sub, unique (zer0_tenant, zer0_sub)
- gmail_accounts: one row per mailbox — drop unique(user_id); unique (user_id,
  google_email); purpose (existing rows → 'primary'), scopes, last_used_at;
  partial unique index "at most one primary per user"
- invoice_find_runs, invoice_candidates, document_fetches (new; metadata only)
- llm_calls: purpose (default 'triage'), routed_provider, run_id nullable

SQLite-safe (batch_alter_table) and Postgres-compatible.

Revision ID: 0003_mailboxes_invoice_finder
Revises: 0002_finance_invoices
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_mailboxes_invoice_finder"
down_revision: Union[str, None] = "0002_finance_invoices"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PRIMARY_WHERE = sa.text("purpose = 'primary'")


def upgrade() -> None:
    # --- users ------------------------------------------------------------
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("zer0_tenant", sa.String(length=120), nullable=True))
        batch.add_column(sa.Column("zer0_sub", sa.String(length=255), nullable=True))
        batch.create_unique_constraint("uq_users_zer0_tenant_sub", ["zer0_tenant", "zer0_sub"])

    # --- gmail_accounts ---------------------------------------------------
    with op.batch_alter_table("gmail_accounts") as batch:
        batch.drop_index("ix_gmail_accounts_user_id")
        batch.create_index("ix_gmail_accounts_user_id", ["user_id"], unique=False)
        batch.add_column(
            sa.Column(
                "purpose", sa.String(length=16), nullable=False, server_default="primary"
            )
        )
        batch.add_column(sa.Column("scopes", sa.Text(), nullable=False, server_default=""))
        batch.add_column(sa.Column("last_used_at", sa.DateTime(), nullable=True))
        batch.create_unique_constraint(
            "uq_gmail_accounts_user_email", ["user_id", "google_email"]
        )
    # Every pre-existing row is the user's (single) primary mailbox.
    op.execute("UPDATE gmail_accounts SET purpose = 'primary'")
    op.create_index(
        "uq_gmail_accounts_one_primary",
        "gmail_accounts",
        ["user_id"],
        unique=True,
        sqlite_where=_PRIMARY_WHERE,
        postgresql_where=_PRIMARY_WHERE,
    )

    # --- llm_calls --------------------------------------------------------
    with op.batch_alter_table("llm_calls") as batch:
        batch.add_column(
            sa.Column("purpose", sa.String(length=32), nullable=False, server_default="triage")
        )
        batch.add_column(sa.Column("routed_provider", sa.String(length=64), nullable=True))
        batch.alter_column("run_id", existing_type=sa.String(length=36), nullable=True)

    # --- invoice finder (new tables) -------------------------------------
    op.create_table(
        "invoice_find_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("month", sa.String(length=7), nullable=False),
        sa.Column("window_from", sa.DateTime(), nullable=False),
        sa.Column("window_to", sa.DateTime(), nullable=False),
        sa.Column("caller", sa.String(length=16), nullable=False),
        sa.Column("act_sub", sa.String(length=255), nullable=True),
        sa.Column("mailboxes_json", sa.JSON(), nullable=False),
        sa.Column("candidates", sa.Integer(), nullable=False),
        sa.Column("llm_calls", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_invoice_find_runs_user_id", "invoice_find_runs", ["user_id"])

    op.create_table(
        "invoice_candidates",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("find_run_id", sa.String(length=36), nullable=False),
        sa.Column("mailbox", sa.String(length=320), nullable=False),
        sa.Column("message_id", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("email_date", sa.DateTime(), nullable=True),
        sa.Column("from_addr", sa.String(length=500), nullable=False),
        sa.Column("to_addrs", sa.Text(), nullable=False),
        sa.Column("subject", sa.String(length=1000), nullable=False),
        sa.Column("direction_hint", sa.String(length=16), nullable=False),
        sa.Column("tier", sa.String(length=16), nullable=False),
        sa.Column("attachments_json", sa.JSON(), nullable=False),
        sa.Column("body_candidate", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["find_run_id"], ["invoice_find_runs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "find_run_id", "mailbox", "message_id", name="uq_invoice_candidates_run_mailbox_msg"
        ),
    )
    op.create_index("ix_invoice_candidates_user_id", "invoice_candidates", ["user_id"])
    op.create_index("ix_invoice_candidates_find_run_id", "invoice_candidates", ["find_run_id"])
    op.create_index("ix_invoice_candidates_created_at", "invoice_candidates", ["created_at"])

    op.create_table(
        "document_fetches",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("mailbox", sa.String(length=320), nullable=False),
        sa.Column("message_id", sa.String(length=64), nullable=False),
        sa.Column("part", sa.String(length=64), nullable=False),
        sa.Column("caller", sa.String(length=16), nullable=False),
        sa.Column("act_sub", sa.String(length=255), nullable=True),
        sa.Column("mime", sa.String(length=200), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_document_fetches_user_id", "document_fetches", ["user_id"])


def downgrade() -> None:
    """Best effort: restoring unique(user_id) needs at most one mailbox per user,
    so non-primary mailboxes and finder-only ledger rows are deleted first."""
    op.drop_index("ix_document_fetches_user_id", table_name="document_fetches")
    op.drop_table("document_fetches")
    op.drop_index("ix_invoice_candidates_created_at", table_name="invoice_candidates")
    op.drop_index("ix_invoice_candidates_find_run_id", table_name="invoice_candidates")
    op.drop_index("ix_invoice_candidates_user_id", table_name="invoice_candidates")
    op.drop_table("invoice_candidates")
    op.drop_index("ix_invoice_find_runs_user_id", table_name="invoice_find_runs")
    op.drop_table("invoice_find_runs")

    op.execute("DELETE FROM llm_calls WHERE run_id IS NULL")
    with op.batch_alter_table("llm_calls") as batch:
        batch.alter_column("run_id", existing_type=sa.String(length=36), nullable=False)
        batch.drop_column("routed_provider")
        batch.drop_column("purpose")

    op.drop_index("uq_gmail_accounts_one_primary", table_name="gmail_accounts")
    op.execute("DELETE FROM gmail_accounts WHERE purpose <> 'primary'")
    with op.batch_alter_table("gmail_accounts") as batch:
        batch.drop_constraint("uq_gmail_accounts_user_email", type_="unique")
        batch.drop_column("last_used_at")
        batch.drop_column("scopes")
        batch.drop_column("purpose")
        batch.drop_index("ix_gmail_accounts_user_id")
        batch.create_index("ix_gmail_accounts_user_id", ["user_id"], unique=True)

    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("uq_users_zer0_tenant_sub", type_="unique")
        batch.drop_column("zer0_sub")
        batch.drop_column("zer0_tenant")
