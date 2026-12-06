"""Retention of invoice-candidate metadata (spec/data.md § invoice_candidates).

Rows older than 7 days are deleted on startup (`api.app` lifespan).
TODO(P13): a daily purge is specified too; the single-process server restarts
often enough today that startup is the only trigger — add a daily task if the
Cloud Run instance (Phase 5) stays up for days.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

RETENTION = timedelta(days=7)


def purge_expired_candidates(db: Session, now: datetime | None = None) -> int:
    """Delete invoice_candidates created more than 7 days before ``now``.

    Returns the number of rows deleted; flushes and commits on ``db``.
    """
    from db.models import InvoiceCandidate

    current = now or datetime.now(timezone.utc)
    # created_at is stored naive-UTC (SQLite drops tzinfo); compare naive.
    cutoff = (current.astimezone(timezone.utc) if current.tzinfo else current).replace(
        tzinfo=None
    ) - RETENTION
    deleted = (
        db.query(InvoiceCandidate)
        .filter(InvoiceCandidate.created_at < cutoff)
        .delete(synchronize_session=False)
    )
    db.commit()
    return int(deleted or 0)
