"""finance-invoices-label: sub-categories, fixed label names, auto_apply, simulated

Adds the Invoices sub-category (Gmail label ``Finance/Invoices``) under Finance for
every existing user (spec/capabilities/finance-invoices-label.md).

Revision ID: 0002_finance_invoices
Revises: 0001_rebuild_initial
"""
from datetime import datetime, timezone
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa

revision: str = "0002_finance_invoices"
down_revision: Union[str, None] = "0001_rebuild_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INVOICES_NAME = "Invoices"
INVOICES_LABEL = "Finance/Invoices"
INVOICES_DESCRIPTION = (
    "Threads carrying an invoice, bill, receipt or tax-document attachment "
    "(PDF/image): vendor invoices, SaaS receipts, GST invoices, TDS certificates. "
    "Label only — read by account0."
)


def upgrade() -> None:
    with op.batch_alter_table("categories") as batch:
        batch.add_column(sa.Column("parent_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("gmail_label_name", sa.String(length=200), nullable=True))
        batch.add_column(
            sa.Column("auto_apply", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.create_foreign_key(
            "fk_categories_parent_id", "categories", ["parent_id"], ["id"]
        )
    with op.batch_alter_table("mutations") as batch:
        # Rows written before this revision were live Gmail writes.
        batch.add_column(
            sa.Column("simulated", sa.Boolean(), nullable=False, server_default=sa.false())
        )

    bind = op.get_bind()
    users = [r[0] for r in bind.execute(sa.text("SELECT DISTINCT user_id FROM categories"))]
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for user_id in users:
        rows = bind.execute(
            sa.text(
                "SELECT id, name, position, gmail_label_name FROM categories "
                "WHERE user_id = :u"
            ),
            {"u": user_id},
        ).all()
        if any(
            (r.gmail_label_name or "") == INVOICES_LABEL
            or r.name.lower() == INVOICES_NAME.lower()
            for r in rows
        ):
            continue
        finance = next((r for r in rows if r.name.lower() == "finance"), None)
        if finance is not None:
            position = finance.position + 1
            bind.execute(
                sa.text(
                    "UPDATE categories SET position = position + 1 "
                    "WHERE user_id = :u AND position >= :p"
                ),
                {"u": user_id, "p": position},
            )
        else:
            position = max((r.position for r in rows), default=-1) + 1
        bind.execute(
            sa.text(
                "INSERT INTO categories (id, user_id, name, description, rule, "
                "gmail_label_id, is_needs_review, position, created_at, parent_id, "
                "gmail_label_name, auto_apply) VALUES (:id, :u, :n, :d, 'label_only', "
                "NULL, :f, :p, :c, :parent, :label, :f)"
            ),
            {
                "id": str(uuid.uuid4()),
                "u": user_id,
                "n": INVOICES_NAME,
                "d": INVOICES_DESCRIPTION,
                "f": False,
                "p": position,
                "c": now,
                "parent": finance.id if finance is not None else None,
                "label": INVOICES_LABEL,
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    # Only drop Invoices rows nothing references.
    bind.execute(
        sa.text(
            "DELETE FROM categories WHERE gmail_label_name = :l AND id NOT IN "
            "(SELECT category_id FROM thread_decisions)"
        ),
        {"l": INVOICES_LABEL},
    )
    with op.batch_alter_table("mutations") as batch:
        batch.drop_column("simulated")
    with op.batch_alter_table("categories") as batch:
        batch.drop_constraint("fk_categories_parent_id", type_="foreignkey")
        batch.drop_column("auto_apply")
        batch.drop_column("gmail_label_name")
        batch.drop_column("parent_id")
