"""``find_invoices`` — the month's invoice candidates across a person's mailboxes.

spec/capabilities/invoice-finder.md (authoritative) + mcp-server.md (result
shape). Metadata only: the finder searches each connected mailbox, reads
message metadata through :mod:`invoices.mail_source`, screens it with the
tiers in :mod:`invoices.tiers` (rule → sender history → one batched
metadata-only LLM call per ≤ 25 leftovers, ≤ 8 per find → ``unscreened``),
writes ``invoice_find_runs`` + ``invoice_candidates`` (the allowlist
``get_invoice_document`` checks) and returns the first page (100).

Synchronous by design (it calls ``complete_json_sync``): async callers must run
it in a threadpool (``starlette.concurrency.run_in_threadpool``).
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from invoices import tiers
from invoices.mail_source import (
    ERROR_GMAIL,
    ERROR_NEEDS_RECONNECT,
    MailSourceError,
    MessageMeta,
    mail_source_for,
)
from invoices.search_query import (
    SearchQuery,
    WindowError,
    month_window,
    range_window,
    subject_matches_keywords,
)

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

__all__ = [
    "FinderInputError",
    "find_invoices",
    "PAGE_SIZE",
    "MAX_CANDIDATES",
    "VALID_CALLERS",
    "email_link",
]

#: Module-level alias: ``find_invoices`` has a ``timezone`` argument (the MCP name).
_UTC = timezone.utc

PAGE_SIZE = 100
MAX_CANDIDATES = 500
#: A page_token is only honoured for a find this recent (the candidate allowlist TTL).
PAGE_TOKEN_TTL = timedelta(hours=24)
VALID_CALLERS = frozenset({"zer0", "account0", "dashboard"})


class FinderInputError(ValueError):
    """Bad arguments (month, offsets, timezone, mailbox, page token). ``reason`` is user-facing."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def email_link(mailbox: str, thread_id: str) -> str:
    return f"https://mail.google.com/mail/u/?authuser={mailbox}#all/{thread_id}"


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _iso_utc(value: datetime | None) -> str | None:
    """Stored naive-UTC → RFC 3339 with an explicit offset."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _dashboard_url() -> str:
    from config.settings import get_settings

    return f"{get_settings().public_url.rstrip('/')}/#invoices"


# ---------------------------------------------------------------------------
# page tokens
# ---------------------------------------------------------------------------


def _encode_token(find_id: str, offset: int) -> str:
    raw = json.dumps({"f": find_id, "o": offset}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_token(token: str) -> tuple[str, int]:
    try:
        padded = token + "=" * (-len(token) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        find_id, offset = str(data["f"]), int(data["o"])
    except Exception:  # noqa: BLE001 — any malformed token is the same input error
        raise FinderInputError("page_token is not valid — start a new find") from None
    if offset < 0 or offset >= MAX_CANDIDATES:
        raise FinderInputError("page_token is not valid — start a new find")
    return find_id, offset


# ---------------------------------------------------------------------------
# serialisation
# ---------------------------------------------------------------------------


def _candidate_out(row) -> dict:
    return {
        "mailbox": row.mailbox,
        "message_id": row.message_id,
        "thread_id": row.thread_id,
        "date": _iso_utc(row.email_date),
        "from": row.from_addr,
        "to": row.to_addrs,
        "subject": row.subject,
        "direction_hint": row.direction_hint,
        "tier": row.tier,
        "attachments": list(row.attachments_json or []),
        "body_candidate": bool(row.body_candidate),
        "email_link": email_link(row.mailbox, row.thread_id),
        # agent standard § MCP: every item carries ``url`` (the email itself; inbox0 has no page per email).
        "url": email_link(row.mailbox, row.thread_id),
    }


def _page(db: "Session", run, offset: int, limit: int = PAGE_SIZE) -> dict:
    from db.models import InvoiceCandidate

    rows = (
        db.query(InvoiceCandidate)
        .filter(InvoiceCandidate.find_run_id == run.id, InvoiceCandidate.user_id == run.user_id)
        .order_by(
            InvoiceCandidate.email_date,
            InvoiceCandidate.mailbox,
            InvoiceCandidate.message_id,
        )
        .offset(offset)
        .limit(limit)
        .all()
    )
    end = offset + len(rows)
    total = int(run.candidates or 0)
    next_token = _encode_token(run.id, end) if end < total else None
    return {
        "find_id": run.id,
        "month": run.month,
        "window": {"from": _iso_utc(run.window_from), "to": _iso_utc(run.window_to)},
        "mailboxes": list(run.mailboxes_json or []),
        "candidates": [_candidate_out(r) for r in rows],
        "next_page_token": next_token,
        # agent standard § MCP: all matches, and whether more matched than this page returned.
        "total": total,
        "truncated": next_token is not None,
        "url": _dashboard_url(),
    }


# ---------------------------------------------------------------------------
# the find
# ---------------------------------------------------------------------------


def _validate(month, days_before, days_after, timezone_name, caller, mailboxes, date_from=None, date_to=None):
    if caller not in VALID_CALLERS:
        raise FinderInputError(f"caller must be one of {sorted(VALID_CALLERS)}")
    try:
        if date_from is not None or date_to is not None:
            start, end = range_window(date_from, date_to, timezone_name=timezone_name)
        elif month is None:
            raise WindowError("give from and to (ISO dates, to exclusive) or month (YYYY-MM)")
        else:
            start, end = month_window(
                month, days_before=days_before, days_after=days_after, timezone_name=timezone_name
            )
    except WindowError as exc:
        raise FinderInputError(str(exc)) from None
    if mailboxes is not None:
        if not isinstance(mailboxes, (list, tuple)) or not all(
            isinstance(m, str) and m.strip() for m in mailboxes
        ):
            raise FinderInputError("mailboxes must be a list of mailbox addresses")
    return start, end


def _resolve_mailboxes(db: "Session", user_id: str, mailboxes):
    from channels.gmail.store import get_user_mailbox, list_user_mailboxes

    if mailboxes is None:
        return list_user_mailboxes(db, user_id)
    out = []
    seen: set[str] = set()
    for address in mailboxes:
        account = get_user_mailbox(db, user_id, address)
        if account is None:
            raise FinderInputError(f"{address.strip()} is not one of your connected mailboxes")
        if account.id not in seen:
            seen.add(account.id)
            out.append(account)
    return out


def _search_mailbox(db: "Session", account, query: SearchQuery):
    """``(stats, [MessageMeta])`` for one mailbox; errors land in ``stats.error``."""
    from channels.gmail.store import STATUS_NEEDS_RECONNECT, touch_mailbox_used

    address = account.google_email
    stats = {
        "address": address,
        "searched": False,
        "messages_scanned": 0,
        "candidates": 0,
        "error": None,
    }
    if account.status == STATUS_NEEDS_RECONNECT:
        stats["error"] = ERROR_NEEDS_RECONNECT
        return stats, []
    try:
        source = mail_source_for(db, account)
        ids = source.search(query)
        metas = [source.get_metadata(mid) for mid in ids]
    except MailSourceError as exc:
        stats["error"] = exc.reason
        stats["searched"] = exc.reason != ERROR_NEEDS_RECONNECT
        return stats, []
    except Exception:  # noqa: BLE001 — one bad mailbox never fails the find
        stats["error"] = ERROR_GMAIL
        stats["searched"] = True
        return stats, []
    stats["searched"] = True
    stats["messages_scanned"] = len(metas)
    touch_mailbox_used(db, account.id)
    return stats, metas


def _screen(db: "Session", user_id: str, found: list[tuple[str, MessageMeta]]):
    """Apply the tiers. Returns ``([(mailbox, meta, tier, body_candidate)], llm_calls)``."""
    senders = tiers.invoice_senders(db, user_id)
    chosen: list[tuple[str, MessageMeta, str, bool]] = []
    leftovers: list[tuple[str, MessageMeta, bool]] = []  # (mailbox, meta, has_doc)
    for mailbox, meta in found:
        has_doc = bool(tiers.qualifying_attachments(meta))
        body_eligible = not has_doc and subject_matches_keywords(meta.subject)
        if not has_doc and not body_eligible:
            continue  # neither an attachment candidate nor a possible HTML receipt
        if has_doc and tiers.rule_tier(meta):
            chosen.append((mailbox, meta, tiers.TIER_RULE, False))
        elif tiers.history_tier(meta, senders):
            chosen.append((mailbox, meta, tiers.TIER_PROFILE, body_eligible))
        else:
            leftovers.append((mailbox, meta, has_doc))

    llm = tiers.screen_with_llm(
        [(meta, tiers.direction_hint(meta, mailbox)) for mailbox, meta, _ in leftovers],
        user_id=user_id,
        db=db,
    )
    for mailbox, meta, has_doc in leftovers:
        mid = meta.message_id
        if mid in llm.verdicts and mid not in llm.unscreened:
            if llm.accepted(mid):
                chosen.append((mailbox, meta, tiers.TIER_LLM, not has_doc))
        elif has_doc:
            # failed / unparseable / over budget: recall over precision.
            chosen.append((mailbox, meta, tiers.TIER_UNSCREENED, False))
    return chosen, llm.calls


def find_invoices(
    db: "Session",
    user_id: str,
    *,
    month: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = PAGE_SIZE,
    days_before: int = 5,
    days_after: int = 15,
    timezone: str = "Asia/Kolkata",  # noqa: A002 — the MCP argument name
    mailboxes: list[str] | None = None,
    page_token: str | None = None,
    caller: str,
    act_sub: str | None = None,
) -> dict:
    """Run (or page) a find; returns the mcp-server.md ``find_invoices`` result.

    Raises :class:`FinderInputError` for a bad month/offsets/timezone, an
    unknown mailbox or an invalid/expired ``page_token``.
    """
    from db.models import InvoiceCandidate, InvoiceFindRun

    start, end = _validate(month, days_before, days_after, timezone, caller, mailboxes, date_from, date_to)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= PAGE_SIZE:
        raise FinderInputError(f"limit must be a whole number from 1 to {PAGE_SIZE}")
    if month is None:
        # the run is labelled with the month the window starts in (invoice_find_runs.month)
        month = start.strftime("%Y-%m")

    if page_token:
        find_id, offset = _decode_token(page_token)
        run = (
            db.query(InvoiceFindRun)
            .filter(InvoiceFindRun.id == find_id, InvoiceFindRun.user_id == user_id)
            .one_or_none()
        )
        cutoff = _naive_utc(datetime.now(tz=_UTC) - PAGE_TOKEN_TTL)
        if run is None or _naive_utc(run.created_at) < cutoff:
            raise FinderInputError("page_token is not valid — start a new find")
        return _page(db, run, offset, limit)

    accounts = _resolve_mailboxes(db, user_id, mailboxes)
    query = SearchQuery(after=start, before=end)
    stats_list: list[dict] = []
    found: list[tuple[str, MessageMeta]] = []
    for account in accounts:
        stats, metas = _search_mailbox(db, account, query)
        stats_list.append(stats)
        found.extend((account.google_email, m) for m in metas)

    chosen, llm_calls = _screen(db, user_id, found)
    far_future = datetime.max.replace(tzinfo=_UTC)
    chosen.sort(key=lambda c: (c[1].date or far_future, c[0], c[1].message_id))
    chosen = chosen[:MAX_CANDIDATES]

    per_mailbox: dict[str, int] = {}
    for mailbox, *_ in chosen:
        per_mailbox[mailbox] = per_mailbox.get(mailbox, 0) + 1
    for stats in stats_list:
        stats["candidates"] = per_mailbox.get(stats["address"], 0)

    run = InvoiceFindRun(
        user_id=user_id,
        month=month,
        window_from=_naive_utc(start),
        window_to=_naive_utc(end),
        caller=caller,
        act_sub=act_sub,
        mailboxes_json=stats_list,
        candidates=len(chosen),
        llm_calls=llm_calls,
    )
    db.add(run)
    db.flush()
    seen: set[tuple[str, str]] = set()
    for mailbox, meta, tier, body_candidate in chosen:
        key = (mailbox.lower(), meta.message_id)
        if key in seen:
            continue
        seen.add(key)
        docs = [] if body_candidate else tiers.qualifying_attachments(meta)
        db.add(
            InvoiceCandidate(
                user_id=user_id,
                find_run_id=run.id,
                mailbox=mailbox,
                message_id=meta.message_id,
                thread_id=meta.thread_id,
                email_date=_naive_utc(meta.date),
                from_addr=meta.from_header[:500],
                to_addrs=meta.to_header,
                subject=meta.subject[:1000],
                direction_hint=tiers.direction_hint(meta, mailbox),
                tier=tier,
                attachments_json=[a.as_dict() for a in docs],
                body_candidate=body_candidate,
            )
        )
    db.commit()
    return _page(db, run, 0, limit)
