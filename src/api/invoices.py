"""`/api/invoices/*` dashboard routes (spec/api.md Phase 4, spec/ui.md §§10–11).

* ``GET /api/invoices/find?month=YYYY-MM&page_token=`` — the dashboard preview of
  ``find_invoices`` (metadata only, ``caller=dashboard``). Bad input → 400 with a
  plain message.
* ``GET /api/invoices/fetch-log?limit=50`` — recent ``document_fetches`` rows
  (never bytes), with the candidate's subject / filename when still known.

Both routes are plain ``def``: FastAPI runs them in its threadpool, which the
synchronous finder (``complete_json_sync``) requires.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from api._common import VALIDATION_ERROR, api_error, iso, ok
from api.runs import require_current_user
from db.session import get_session

router = APIRouter()


@router.get("/api/invoices/find")
def find_invoices_route(
    month: str | None = Query(default=None),
    page_token: str | None = Query(default=None),
    user_id: str = Depends(require_current_user),
    db: Session = Depends(get_session),
) -> dict:
    from invoices.finder import FinderInputError, find_invoices

    if not month:
        raise api_error(VALIDATION_ERROR, "month is required (YYYY-MM)", 400)
    try:
        result = find_invoices(
            db, user_id, month=month, page_token=page_token or None, caller="dashboard"
        )
    except FinderInputError as exc:
        raise api_error(VALIDATION_ERROR, exc.reason, 400) from None
    return ok(result)


@router.get("/api/invoices/fetch-log")
def fetch_log_route(
    limit: int = Query(default=50),
    user_id: str = Depends(require_current_user),
    db: Session = Depends(get_session),
) -> dict:
    from sqlalchemy import func

    from db.models import DocumentFetch, InvoiceCandidate

    limit = max(1, min(int(limit), 200))
    rows = (
        db.query(DocumentFetch)
        .filter(DocumentFetch.user_id == user_id)
        .order_by(DocumentFetch.fetched_at.desc(), DocumentFetch.id)
        .limit(limit)
        .all()
    )
    out = []
    cache: dict[tuple[str, str], object] = {}
    for row in rows:
        key = (row.mailbox.lower(), row.message_id)
        if key not in cache:
            cache[key] = (
                db.query(InvoiceCandidate)
                .filter(
                    InvoiceCandidate.user_id == user_id,
                    func.lower(InvoiceCandidate.mailbox) == key[0],
                    InvoiceCandidate.message_id == row.message_id,
                )
                .order_by(InvoiceCandidate.created_at.desc())
                .first()
            )
        candidate = cache[key]
        filename = None
        if candidate is not None:
            if row.part == "body":
                filename = f"{row.message_id}.pdf"
            else:
                filename = next(
                    (
                        a.get("filename")
                        for a in candidate.attachments_json or []
                        if str(a.get("attachment_id")) == row.part
                    ),
                    None,
                )
        out.append(
            {
                "fetched_at": iso(row.fetched_at),
                "caller": row.caller,
                "act_sub": row.act_sub,
                "mailbox": row.mailbox,
                "subject": candidate.subject if candidate is not None else "",
                "part": row.part,
                "filename": filename,
                "mime": row.mime,
                "size_bytes": row.size_bytes,
                "outcome": row.outcome,
                "reason": row.reason,
            }
        )
    return ok(out)
