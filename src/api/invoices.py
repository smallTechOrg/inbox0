"""`/api/invoices/*` dashboard routes (spec/capabilities/invoice-finder.md).

Skeleton: mounted by `api.app` with NO prefix; the finder slice declares full
paths (e.g. `/api/invoices/find`, `/api/invoices/fetch-log`).
"""

from fastapi import APIRouter

router = APIRouter()
