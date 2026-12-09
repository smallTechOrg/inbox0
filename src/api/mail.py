"""`/api/mail/*` dashboard routes (spec/api.md Phase 6, spec/ui.md §12).

* ``GET /api/mail/access-log?limit=50`` — recent ``mail_accesses`` rows (Zer0's ``search_mail`` /
  ``read_mail`` calls), newest first. Never body text — the table cannot hold it.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from api._common import iso, ok
from api.runs import require_current_user
from db.session import get_session

router = APIRouter()


@router.get("/api/mail/access-log")
def mail_access_log_route(
    limit: int = Query(default=50),
    user_id: str = Depends(require_current_user),
    db: Session = Depends(get_session),
) -> dict:
    from db.models import MailAccess

    limit = max(1, min(int(limit), 200))
    rows = (
        db.query(MailAccess)
        .filter(MailAccess.user_id == user_id)
        .order_by(MailAccess.created_at.desc(), MailAccess.id)
        .limit(limit)
        .all()
    )
    return ok([
        {
            "created_at": iso(row.created_at),
            "tool": row.tool,
            "caller": row.caller,
            "mailboxes": [m for m in (row.mailboxes or "").split(",") if m],
            "query": row.query,
            "message_id": row.message_id,
            "subject": row.subject,
            "result_count": row.result_count,
            "body_chars": row.body_chars,
            "truncated": bool(row.truncated),
            "outcome": row.outcome,
            "reason": row.reason,
        }
        for row in rows
    ])
