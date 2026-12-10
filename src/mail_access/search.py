"""``search_mail`` — Gmail search across the person's connected mailboxes, metadata only.

spec/capabilities/mail-access.md. The query goes to Gmail unchanged (``users.messages.list q=…``,
``includeSpamTrash=false``); each hit's metadata is read with the same ``fields``-masked request as the invoice
finder (:meth:`invoices.mail_source.GmailMailSource.get_metadata`) — no body ever arrives here. Each mailbox
pages independently; the opaque ``page_token`` carries every mailbox's Gmail page token.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from channels.base import ChannelError
from invoices.mail_source import (
    ERROR_GMAIL,
    MailSourceError,
    MessageMeta,
    execute_with_backoff,
    gmail_service_for,
)
from mail_access.audit import TOOL_SEARCH, MailAccessRefused, record

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

    from db.models import GmailAccount

__all__ = ["search_mail", "MAX_QUERY_CHARS", "DEFAULT_MAX_RESULTS", "MAX_RESULTS", "DEFAULT_LIMIT", "MAX_LIMIT"]

MAX_QUERY_CHARS = 500
#: Legacy per-mailbox ``max_results`` (still accepted when ``limit`` is not given).
DEFAULT_MAX_RESULTS = 10
MAX_RESULTS = 25
#: Agent standard § MCP: ``limit`` (messages per page, over all mailboxes) default 20, maximum 50.
DEFAULT_LIMIT = 20
MAX_LIMIT = 50


# ---------------------------------------------------------------------------- per-mailbox searchers
class _GmailSearcher:
    def __init__(self, service, address: str, *, sleep: Callable[[float], None] = time.sleep) -> None:
        from invoices.mail_source import GmailMailSource

        self._service = service
        self._sleep = sleep
        self._meta = GmailMailSource(service, address, sleep=sleep)
        self.address = address

    def page(self, query: str, max_results: int, token: str | None) -> tuple[list[str], str | None, int]:
        """``(ids, next_token, estimated_total)`` — Gmail's ``resultSizeEstimate`` is an estimate."""
        kwargs: dict[str, Any] = {"userId": "me", "q": query, "includeSpamTrash": False, "maxResults": max_results}
        if token:
            kwargs["pageToken"] = token
        page = execute_with_backoff(self._service.users().messages().list(**kwargs), sleep=self._sleep) or {}
        ids = [m["id"] for m in page.get("messages") or [] if m.get("id")]
        try:
            estimate = int(page.get("resultSizeEstimate") or 0)
        except (TypeError, ValueError):
            estimate = 0
        return ids, page.get("nextPageToken") or None, max(estimate, len(ids))

    def metadata(self, message_id: str) -> MessageMeta:
        return self._meta.get_metadata(message_id)


class _FakeSearcher:
    """``INBOX0_GMAIL_FAKE_DIR`` mailbox: :mod:`mail_access.fake_query`, newest first, offset paging."""

    def __init__(self, adapter) -> None:
        from invoices.mail_source import FakeMailSource

        self._adapter = adapter
        self._source = FakeMailSource(adapter)
        self.address = adapter.mailbox

    def page(self, query: str, max_results: int, token: str | None) -> tuple[list[str], str | None, int]:
        from mail_access.fake_query import matches

        if not self._adapter.exists():
            raise MailSourceError(ERROR_GMAIL, f"no fake mailbox directory for {self.address}")
        hits: list[MessageMeta] = []
        for message_id in self._adapter.list_message_ids():
            raw = self._adapter.message_metadata(message_id)
            meta = self._source.get_metadata(message_id)
            if matches(query, raw, meta.date):
                hits.append(meta)
        hits.sort(key=lambda m: (m.date is not None, m.date), reverse=True)
        start = int(token) if token and token.isdigit() else 0
        chunk = hits[start : start + max_results]
        nxt = start + max_results
        return [m.message_id for m in chunk], (str(nxt) if nxt < len(hits) else None), len(hits)

    def metadata(self, message_id: str) -> MessageMeta:
        return self._source.get_metadata(message_id)


def _searcher_for(db: "Session", account: "GmailAccount"):
    from config.settings import get_settings

    root = (get_settings().gmail_fake_dir or "").strip()
    if root:
        from channels.gmail.adapter import FakeGmailAdapter

        try:
            return _FakeSearcher(FakeGmailAdapter(root, account.google_email))
        except ChannelError as exc:
            raise MailSourceError(ERROR_GMAIL, str(exc)) from exc
    return _GmailSearcher(gmail_service_for(db, account), account.google_email)


# ---------------------------------------------------------------------------- page token
def _query_key(query: str) -> str:
    return hashlib.sha256(query.encode("utf-8")).hexdigest()[:16]


def _encode_token(query: str, state: dict[str, str | None]) -> str:
    raw = json.dumps({"q": _query_key(query), "m": state}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_token(token: str, query: str) -> dict[str, str | None]:
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii") + b"=" * (-len(token) % 4))
        data = json.loads(raw)
        state = data["m"]
        if not isinstance(state, dict) or not all(
            isinstance(k, str) and (v is None or isinstance(v, str)) for k, v in state.items()
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError, UnicodeEncodeError):
        raise MailAccessRefused("page_token is not valid — pass next_page_token from search_mail") from None
    if data.get("q") != _query_key(query):
        raise MailAccessRefused("page_token belongs to a different query — repeat the same query to page")
    return state


# ---------------------------------------------------------------------------- the tool
def _iso(meta: MessageMeta) -> str | None:
    return meta.date.isoformat() if meta.date else None


def _message_dict(address: str, meta: MessageMeta) -> dict[str, Any]:
    from invoices.finder import email_link

    return {
        "mailbox": address,
        "message_id": meta.message_id,
        "thread_id": meta.thread_id,
        "date": _iso(meta),
        "from": meta.from_header,
        "to": meta.to_header,
        "subject": meta.subject,
        "snippet": meta.snippet,
        "labels": list(meta.labels),
        "attachments": [{"filename": a.filename, "mime": a.mime, "size": a.size} for a in meta.attachments],
        # agent standard § MCP: ``url`` — the email itself (inbox0 has no page per email).
        "url": email_link(address, meta.thread_id or meta.message_id),
    }


def search_mail(
    db: "Session",
    user_id: str,
    *,
    query: Any,
    mailboxes: Any = None,
    max_results: Any = None,
    page_token: Any = None,
    limit: Any = None,
    date_from: Any = None,
    date_to: Any = None,
    timezone: Any = "Asia/Kolkata",  # noqa: A002 — the MCP argument name
    caller: str,
    act_sub: str | None,
) -> dict[str, Any]:
    """The mail-access.md ``search_mail`` result. Writes exactly one ``mail_accesses`` row.

    Raises :class:`MailAccessRefused` (bad arguments; audited) — per-mailbox Gmail failures are reported in the
    result's ``mailboxes`` stats, never raised.
    """
    from channels.gmail.store import list_user_mailboxes, touch_mailbox_used

    q = query.strip() if isinstance(query, str) else ""
    audit: dict[str, Any] = dict(user_id=user_id, tool=TOOL_SEARCH, caller=caller, act_sub=act_sub,
                                 query=q[:MAX_QUERY_CHARS] or None)

    def refuse(reason: str) -> None:
        record(db, outcome="refused", reason=reason, **audit)
        raise MailAccessRefused(reason)

    if not q:
        refuse("query is required (Gmail search syntax, e.g. from:billing@aws.com after:2026/11/01)")
    if len(q) > MAX_QUERY_CHARS:
        refuse(f"query is longer than {MAX_QUERY_CHARS} characters")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT):
        refuse(f"limit must be a whole number from 1 to {MAX_LIMIT}")
    if max_results is not None and (
        isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= MAX_RESULTS
    ):
        refuse(f"max_results must be a whole number from 1 to {MAX_RESULTS}")
    if limit is None and max_results is None:
        limit = DEFAULT_LIMIT
    if date_from is not None or date_to is not None:
        from invoices.search_query import WindowError, parse_bound

        try:
            bounds = []
            if date_from is not None:
                bounds.append(f"after:{int(parse_bound('from', date_from, timezone or 'Asia/Kolkata').timestamp())}")
            if date_to is not None:
                bounds.append(f"before:{int(parse_bound('to', date_to, timezone or 'Asia/Kolkata').timestamp())}")
        except WindowError as exc:
            refuse(str(exc))
        q = f"{q} {' '.join(bounds)}"
        audit["query"] = q[:MAX_QUERY_CHARS]
    if mailboxes is not None and (
        not isinstance(mailboxes, list) or not all(isinstance(m, str) and m.strip() for m in mailboxes)
    ):
        refuse("mailboxes must be a list of mailbox addresses")
    if page_token is not None and not isinstance(page_token, str):
        refuse("page_token must be a string")

    accounts = list_user_mailboxes(db, user_id)
    if mailboxes:
        by_addr = {a.google_email.lower(): a for a in accounts}
        unknown = [m.strip() for m in mailboxes if m.strip().lower() not in by_addr]
        if unknown:
            refuse(f"{', '.join(unknown)} is not one of your connected mailboxes")
        wanted = list(dict.fromkeys(m.strip().lower() for m in mailboxes))
        accounts = [by_addr[m] for m in wanted]

    state: dict[str, str | None] | None = None
    if page_token and page_token.strip():
        try:
            state = _decode_token(page_token.strip(), q)
        except MailAccessRefused as exc:
            refuse(exc.reason)

    # ``limit`` is spread over the mailboxes so a page never drops a fetched message (each mailbox pages on).
    per_mailbox = max(1, limit // max(1, len(accounts))) if limit is not None else max_results
    stats: list[dict[str, Any]] = []
    found: list[tuple[Any, dict[str, Any]]] = []
    next_state: dict[str, str | None] = {}
    total = 0
    for account in accounts:
        address = account.google_email
        key = address.lower()
        if state is not None and state.get(key) is None:  # exhausted (or not in the first page's set)
            stats.append({"address": address, "searched": False, "results": 0, "error": None})
            continue
        token = state.get(key) if state is not None else None
        try:
            searcher = _searcher_for(db, account)
            ids, nxt, estimate = searcher.page(q, per_mailbox, token)
            metas = [searcher.metadata(mid) for mid in ids]
        except MailSourceError as exc:
            stats.append({"address": address, "searched": False, "results": 0, "error": exc.reason})
            continue
        except ChannelError:
            stats.append({"address": address, "searched": False, "results": 0, "error": ERROR_GMAIL})
            continue
        touch_mailbox_used(db, account.id)
        total += estimate
        found.extend((m.date, _message_dict(address, m)) for m in metas)
        stats.append({"address": address, "searched": True, "results": len(metas), "error": None})
        if nxt:
            next_state[key] = nxt

    found.sort(key=lambda pair: (pair[0] is not None, pair[0].timestamp() if pair[0] else 0), reverse=True)
    messages = [d for _, d in found]
    record(db, outcome="ok", mailboxes=[s["address"] for s in stats if s["searched"]],
           result_count=len(messages), **audit)
    next_token = _encode_token(q, next_state) if next_state else None
    return {
        "query": q,
        "mailboxes": stats,
        "messages": messages,
        "next_page_token": next_token,
        # agent standard § MCP. Gmail only estimates its match count, so ``total`` is Gmail's estimate.
        "total": max(total, len(messages)),
        "truncated": next_token is not None,
    }
