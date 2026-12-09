"""mail_accesses: audit of Zer0's search_mail / read_mail calls (spec/data.md › Phase 6)

Never a body: query, message id, subject, counts and outcome only.

Revision ID: 0005_mail_accesses
Revises: 0004_document_fetch_source
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005_mail_accesses"
down_revision: Union[str, None] = "0004_document_fetch_source"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "mail_accesses",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("tool", sa.String(length=16), nullable=False),
        sa.Column("caller", sa.String(length=16), nullable=False),
        sa.Column("act_sub", sa.String(length=255), nullable=True),
        sa.Column("mailboxes", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("query", sa.String(length=500), nullable=True),
        sa.Column("message_id", sa.String(length=64), nullable=True),
        sa.Column("subject", sa.String(length=300), nullable=True),
        sa.Column("result_count", sa.Integer(), nullable=True),
        sa.Column("body_chars", sa.Integer(), nullable=True),
        sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_mail_accesses_user_id", "mail_accesses", ["user_id"])
    op.create_index("ix_mail_accesses_user_created", "mail_accesses", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_mail_accesses_user_created", table_name="mail_accesses")
    op.drop_index("ix_mail_accesses_user_id", table_name="mail_accesses")
    op.drop_table("mail_accesses")
