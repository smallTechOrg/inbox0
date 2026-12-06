"""document_fetches: source + link_host (spec/data.md › document_fetches)

``source`` = attachment | hosted_link | body_render on ok rows; ``link_host`` = the
allowlisted host a hosted-invoice PDF came from (host only, never a URL). Both nullable;
existing rows stay NULL.

Revision ID: 0004_document_fetch_source
Revises: 0003_mailboxes_invoice_finder
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004_document_fetch_source"
down_revision: Union[str, None] = "0003_mailboxes_invoice_finder"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("document_fetches") as batch:
        batch.add_column(sa.Column("source", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("link_host", sa.String(length=255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("document_fetches") as batch:
        batch.drop_column("link_host")
        batch.drop_column("source")
