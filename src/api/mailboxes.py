"""`/api/mailboxes*` routes (spec/capabilities/multi-mailbox.md, spec/api.md Phase 4).

Skeleton: mounted by `api.app` with NO prefix; the mailboxes slice declares full
paths (e.g. `/api/mailboxes`, `/api/mailboxes/connect`). Data access lives in
`channels.gmail.store` (list_user_mailboxes, upsert_mailbox, ...).
"""

from fastapi import APIRouter

router = APIRouter()
