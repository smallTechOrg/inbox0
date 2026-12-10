"""The inbox0 MCP tools (spec/capabilities/mcp-server.md › Tools; mail-access.md for the Zer0-only pair).

Each tool is a thin wrapper over an existing service:

* ``list_mailboxes``       → :func:`channels.gmail.store.list_user_mailboxes`
* ``find_invoices``        → :func:`invoices.finder.find_invoices` (metadata only)
* ``get_invoice_document`` → :func:`invoices.documents.get_invoice_document` (delegated-only: account0)
* ``search_mail``          → :func:`mail_access.search.search_mail` (Zer0 only; metadata)
* ``read_mail``            → :func:`mail_access.reader.read_mail` (Zer0 only; one message's text)

The person is ALWAYS the inbox0 user resolved from the verified ``X-Zer0-Identity`` (``zer0_tenant``,
``zer0_sub``) — never from arguments — so a call can only reach the asking person's own mailboxes. Who may call
which tool (roles, ``act``, ``scope``) is decided in ``mcp.server`` before :meth:`Tool.run` is reached.

Every tool is read-only (``readOnlyHint: true``); nothing here changes anything in Gmail.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

    from db.models import User

#: The delegated scope every inbox0 tool needs (zer0 spec/identity.md › C.4).
SCOPE_INVOICES_READ = "inbox0:invoices.read"
#: Scope name for the mail tools. They are Zer0-only (no ``act``), so no delegated identity reaches them today.
SCOPE_MAIL_READ = "inbox0:mail.read"

#: ``data_base64`` cap (mcp-server.md › Business Rules): 20 MiB encoded.
MAX_ENCODED_BYTES = 20 * 1024 * 1024


class ToolError(Exception):
    """Bad arguments / a tool-level failure: becomes an ``isError: true`` result with ``reason``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class CallContext:
    """Who is asking, after the server's identity gate."""

    user: "User | None"  # None = no inbox0 user for (tenant, sub)
    caller: str  # bearer caller: zer0 | account0
    act_sub: str | None


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    run: Callable[["Session", CallContext, dict[str, Any]], dict[str, Any]]
    #: Refused without ``act`` (mcp-server.md: get_invoice_document is account0-only).
    delegated_only: bool = False
    #: Refused unless the bearer is Zer0's and the identity has no ``act`` (mail-access.md).
    zer0_only: bool = False
    scope: str = SCOPE_INVOICES_READ


# ---------------------------------------------------------------------------- helpers
def public_url() -> str:
    from config.settings import get_settings

    return get_settings().public_url.rstrip("/")


def sign_in_message() -> str:
    return f"Sign in to inbox0 at {public_url()} and connect your mailboxes"


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _opt_str(args: dict[str, Any], key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ToolError(f"{key} must be a string")
    return value.strip() or None


def _opt_int(args: dict[str, Any], key: str) -> int | None:
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"{key} must be a whole number of days (0–31)")
    return value


#: Agent standard § MCP: list tools take ``limit`` (default 20, maximum 50) and answer ``total`` + ``truncated``.
DEFAULT_LIMIT = 20
MAX_LIMIT = 50
LIMIT_SCHEMA = {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "default": DEFAULT_LIMIT,
                "description": f"Most items to return (default {DEFAULT_LIMIT}, max {MAX_LIMIT})"}
FROM_SCHEMA = {"type": "string", "description": "ISO 8601 date (YYYY-MM-DD) or date-time; inclusive"}
TO_SCHEMA = {"type": "string", "description": "ISO 8601 date (YYYY-MM-DD) or date-time; exclusive"}


def _limit(args: dict[str, Any]) -> int:
    value = args.get("limit")
    if value is None:
        return DEFAULT_LIMIT
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_LIMIT:
        raise ToolError(f"limit must be a whole number from 1 to {MAX_LIMIT}")
    return value


# ---------------------------------------------------------------------------- list_mailboxes
def _list_mailboxes(db: "Session", ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
    from channels.gmail.store import list_user_mailboxes

    url = f"{public_url()}/#mailboxes"
    limit = _limit(args)
    if ctx.user is None:
        return {"mailboxes": [], "total": 0, "truncated": False, "url": url, "message": sign_in_message()}
    rows = list_user_mailboxes(db, ctx.user.id)
    out: dict[str, Any] = {
        "mailboxes": [
            {
                "address": row.google_email,
                "purpose": row.purpose,
                "status": row.status,
                "connected_at": _iso(row.connected_at),
                "last_used_at": _iso(row.last_used_at),
                "url": url,
            }
            for row in rows[:limit]
        ],
        "total": len(rows),
        "truncated": len(rows) > limit,
        "url": url,
    }
    if not rows:
        out["message"] = sign_in_message()
    return out


# ---------------------------------------------------------------------------- find_invoices
def _find_invoices(db: "Session", ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
    from channels.gmail.store import list_user_mailboxes
    from invoices.finder import FinderInputError, find_invoices

    # Agent standard: ``from``/``to`` (to exclusive). ``month`` (+ days_before/days_after) stays accepted.
    date_from, date_to = _opt_str(args, "from"), _opt_str(args, "to")
    month = _opt_str(args, "month")
    if date_from is None and date_to is None and month is None:
        raise ToolError("from and to are required (ISO dates, to exclusive), or month (YYYY-MM)")
    if (date_from is None) != (date_to is None):
        raise ToolError("give both from and to (ISO dates, to exclusive)")
    kwargs: dict[str, Any] = {"limit": _limit(args)}
    if date_from is not None:
        kwargs["date_from"], kwargs["date_to"] = date_from, date_to
    else:
        kwargs["month"] = month
    for key in ("days_before", "days_after"):
        value = _opt_int(args, key)
        if value is not None:
            kwargs[key] = value
    tz = _opt_str(args, "timezone")
    if tz is not None:
        kwargs["timezone"] = tz
    mailboxes = args.get("mailboxes")
    if mailboxes is not None:
        if not isinstance(mailboxes, list) or not all(isinstance(m, str) and m.strip() for m in mailboxes):
            raise ToolError("mailboxes must be a list of mailbox addresses")
        kwargs["mailboxes"] = mailboxes or None
    page_token = _opt_str(args, "page_token")

    if ctx.user is None:
        return {
            "find_id": None,
            "month": month,
            "window": None,
            "mailboxes": [],
            "candidates": [],
            "next_page_token": None,
            "total": 0,
            "truncated": False,
            "url": f"{public_url()}/#invoices",
            "message": sign_in_message(),
        }
    try:
        result = find_invoices(
            db,
            ctx.user.id,
            page_token=page_token,
            caller=ctx.caller,
            act_sub=ctx.act_sub,
            **kwargs,
        )
    except FinderInputError as exc:
        raise ToolError(exc.reason) from None
    if not page_token and not list_user_mailboxes(db, ctx.user.id):
        result["message"] = sign_in_message()
    return result


# ---------------------------------------------------------------------------- get_invoice_document
def document_args(args: dict[str, Any]) -> dict[str, Any]:
    """Type-check ``get_invoice_document`` arguments (the exactly-one rule is the service's)."""
    out: dict[str, Any] = {}
    for key in ("mailbox", "message_id"):
        value = args.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ToolError("mailbox and message_id are required")
        out[key] = value.strip()
    attachment_id = args.get("attachment_id")
    if attachment_id is not None and not isinstance(attachment_id, str):
        raise ToolError("attachment_id must be a string (the attachment_id from find_invoices)")
    out["attachment_id"] = (attachment_id or "").strip() or None
    body = args.get("body", False)
    if body is None:
        body = False
    if not isinstance(body, bool):
        raise ToolError("body must be true or false")
    out["body"] = body
    return out


def audit_refusal(db: "Session", ctx: CallContext, args: dict[str, Any], reason: str) -> None:
    """A ``document_fetches`` row (outcome ``refused``) for an MCP-level refusal of a known person."""
    from db.models import DocumentFetch

    if ctx.user is None:
        return
    raw = args if isinstance(args, dict) else {}
    attachment_id = raw.get("attachment_id")
    part = str(attachment_id) if attachment_id not in (None, "") else ("body" if raw.get("body") is True else "")
    db.add(
        DocumentFetch(
            user_id=ctx.user.id,
            mailbox=str(raw.get("mailbox") or "")[:320],
            message_id=str(raw.get("message_id") or "")[:64],
            part=part[:64],
            caller=ctx.caller[:16],
            act_sub=ctx.act_sub,
            outcome="refused",
            reason=reason,
        )
    )
    db.commit()


def _get_invoice_document(db: "Session", ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
    from invoices.documents import DocumentRefused, get_invoice_document

    if ctx.user is None:
        raise ToolError(sign_in_message())
    try:
        clean = document_args(args)
    except ToolError as exc:
        audit_refusal(db, ctx, args, exc.reason)
        raise
    try:
        result = get_invoice_document(db, ctx.user.id, caller=ctx.caller, act_sub=ctx.act_sub, **clean)
    except DocumentRefused as exc:  # the service already wrote its document_fetches row
        raise ToolError(exc.reason) from None
    if len(result.get("data_base64") or "") > MAX_ENCODED_BYTES:
        raise ToolError("The document is larger than 15 MB")
    return result


# ---------------------------------------------------------------------------- search_mail / read_mail
def audit_mail_refusal(db: "Session", ctx: CallContext, tool: str, args: dict[str, Any], reason: str) -> None:
    """A ``mail_accesses`` row (outcome ``refused``) for an MCP-level refusal of a known person."""
    from mail_access.audit import record

    if ctx.user is None:
        return
    raw = args if isinstance(args, dict) else {}
    query = raw.get("query") if isinstance(raw.get("query"), str) else None
    mailbox = raw.get("mailbox") if isinstance(raw.get("mailbox"), str) else None
    message_id = raw.get("message_id") if isinstance(raw.get("message_id"), str) else None
    record(db, user_id=ctx.user.id, tool=tool, caller=ctx.caller, act_sub=ctx.act_sub, outcome="refused",
           reason=reason, query=(query or "")[:500] or None, mailboxes=[mailbox[:320]] if mailbox else [],
           message_id=(message_id or "")[:64] or None)


def _search_mail(db: "Session", ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
    from mail_access.audit import MailAccessRefused
    from mail_access.search import search_mail

    url = f"{public_url()}/#mail-access"
    if ctx.user is None:
        return {"query": args.get("query"), "mailboxes": [], "messages": [], "next_page_token": None,
                "total": 0, "truncated": False, "url": url, "message": sign_in_message()}
    try:
        result = search_mail(db, ctx.user.id, query=args.get("query"), mailboxes=args.get("mailboxes"),
                             max_results=args.get("max_results"), page_token=args.get("page_token"),
                             limit=args.get("limit"), date_from=args.get("from"), date_to=args.get("to"),
                             timezone=args.get("timezone") or "Asia/Kolkata",
                             caller=ctx.caller, act_sub=ctx.act_sub)
    except MailAccessRefused as exc:  # already audited
        raise ToolError(exc.reason) from None
    result["url"] = url
    if not result["mailboxes"]:
        result["message"] = sign_in_message()
    return result


def _read_mail(db: "Session", ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
    from mail_access.audit import MailAccessRefused
    from mail_access.reader import read_mail

    if ctx.user is None:
        raise ToolError(sign_in_message())
    from invoices.finder import email_link

    try:
        result = read_mail(db, ctx.user.id, mailbox=args.get("mailbox"), message_id=args.get("message_id"),
                           max_chars=args.get("max_chars"), caller=ctx.caller, act_sub=ctx.act_sub)
    except MailAccessRefused as exc:  # already audited
        raise ToolError(exc.reason) from None
    if isinstance(result, dict) and result.get("mailbox") and not result.get("url"):
        result["url"] = email_link(result["mailbox"], result.get("thread_id") or result.get("message_id") or "")
    return result


# ---------------------------------------------------------------------------- registry
TOOLS: list[Tool] = [
    Tool(
        name="list_mailboxes",
        description=(
            "List the asking person's mailboxes connected to inbox0 (address, purpose primary/invoices, status, "
            "connected_at, last_used_at) and the dashboard link to connect more."
        ),
        input_schema={"type": "object", "properties": {"limit": LIMIT_SCHEMA}, "additionalProperties": False},
        run=_list_mailboxes,
    ),
    Tool(
        name="find_invoices",
        description=(
            "Find the asking person's invoice and receipt emails in a date window (from/to, to exclusive, at most 92 "
            "days) across their connected mailboxes (metadata only: sender, subject, date, attachment names; never "
            "bodies or file contents). Instead of from/to, month (YYYY-MM) searches that month widened by "
            "days_before/days_after. Up to limit candidates per call; total is all matches, truncated=true means "
            "more: pass next_page_token back as page_token."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "from": FROM_SCHEMA,
                "to": TO_SCHEMA,
                "limit": LIMIT_SCHEMA,
                "month": {"type": "string", "pattern": r"^\d{4}-\d{2}$",
                          "description": "YYYY-MM (alternative to from/to)"},
                "days_before": {"type": "integer", "minimum": 0, "maximum": 31, "default": 5},
                "days_after": {"type": "integer", "minimum": 0, "maximum": 31, "default": 15},
                "timezone": {"type": "string", "default": "Asia/Kolkata", "description": "IANA time zone"},
                "mailboxes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Mailbox addresses to search (default: all connected)",
                },
                "page_token": {"type": "string", "description": "next_page_token from a previous call"},
            },
            "additionalProperties": False,
        },
        run=_find_invoices,
    ),
    Tool(
        name="get_invoice_document",
        description=(
            "Return one invoice document (PDF or image, base64) of a candidate from a find_invoices call in the "
            "last 24 hours: give mailbox, message_id and exactly one of attachment_id or body=true (an email-body "
            "receipt rendered to PDF). Only account0, acting for the person, may call this."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "mailbox": {"type": "string"},
                "message_id": {"type": "string"},
                "attachment_id": {"type": "string", "description": "attachment_id from find_invoices"},
                "body": {"type": "boolean", "description": "true = render the email-body receipt to PDF"},
            },
            "required": ["mailbox", "message_id"],
            "additionalProperties": False,
        },
        run=_get_invoice_document,
        delegated_only=True,
    ),
    Tool(
        name="search_mail",
        description=(
            "Search the asking person's connected mailboxes (all mail incl. archived and Sent; never Spam/Trash) "
            "with Gmail search syntax, e.g. 'from:billing@aws.com after:2026/11/01 has:attachment' or "
            "'subject:(offer letter)'. Returns metadata only (mailbox, message_id, date, from, to, subject, "
            "snippet, labels, attachment names, url) newest first, up to limit per page; from/to narrow the dates "
            "(to exclusive). total is Gmail's estimate of all matches; truncated=true means more: pass "
            "next_page_token back as page_token (with the same query and dates). Use read_mail for an email's text."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 500,
                          "description": "Gmail search query (same syntax as the Gmail search box)"},
                "mailboxes": {"type": "array", "items": {"type": "string"},
                              "description": "Mailbox addresses to search (default: all connected)"},
                "from": FROM_SCHEMA,
                "to": TO_SCHEMA,
                "timezone": {"type": "string", "default": "Asia/Kolkata",
                             "description": "IANA time zone for from/to given as dates"},
                "limit": LIMIT_SCHEMA,
                "max_results": {"type": "integer", "minimum": 1, "maximum": 25,
                                "description": "Deprecated: results per mailbox per page (use limit)"},
                "page_token": {"type": "string", "description": "next_page_token from a previous call"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        run=_search_mail,
        zer0_only=True,
        scope=SCOPE_MAIL_READ,
    ),
    Tool(
        name="read_mail",
        description=(
            "Read one email's text (mailbox + message_id from search_mail): headers (from, to, cc, date, subject), "
            "labels, attachment names and body_text (the plain-text part, or the HTML part as text), clipped to "
            "max_chars with truncated=true. Attachment contents are never returned."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "mailbox": {"type": "string"},
                "message_id": {"type": "string"},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 100000, "default": 20000},
            },
            "required": ["mailbox", "message_id"],
            "additionalProperties": False,
        },
        run=_read_mail,
        zer0_only=True,
        scope=SCOPE_MAIL_READ,
    ),
]

BY_NAME: dict[str, Tool] = {t.name: t for t in TOOLS}
