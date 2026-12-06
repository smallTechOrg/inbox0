"""``get_invoice_document`` — the ONE module that reads email bodies / attachment bytes.

spec/architecture.md › Privacy Boundary › Amendment (Phase 4 / P13):

1. **Only invoice candidates** — the (mailbox, message, part) must be in an
   ``invoice_candidates`` row of a find made for the same person in the last
   24 h; ``body=true`` only for a ``body_candidate`` row.
2. **Only on account0's request** — enforced by the MCP layer (``act.sub``);
   this function records ``caller``/``act_sub`` in the audit.
3. **Streamed, never persisted** — the bytes live in this call's memory and are
   returned base64-encoded; no DB column, file, cache or log line holds them.
   One ``document_fetches`` row per attempt records size + SHA-256 only.
4. **HTML receipts** — rendered to PDF in memory (:mod:`invoices.render`).
4a. **Hosted invoice links** — before rendering, the already-read HTML is handed to
   :mod:`invoices.hosted_link`, which may return the PDF behind an allowlisted Stripe
   receipt/invoice link (host-only audit); any failure falls back to rule 4.
5. **Code-path isolation** — this module does not import ``llm``; an
   import-lint test enforces it and that nothing else calls ``attachments()``
   or reads a body.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from channels.base import ChannelError
from invoices.mail_source import MailSourceError, execute_with_backoff, gmail_service_for

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

__all__ = [
    "DocumentRefused",
    "DocumentFetchError",
    "get_invoice_document",
    "ALLOWED_MIMES",
    "MAX_BYTES",
    "CANDIDATE_TTL",
]

ALLOWED_MIMES = frozenset(
    {"application/pdf", "image/png", "image/jpeg", "image/webp", "image/heic", "image/tiff"}
)
_MIME_ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "image/tif": "image/tiff"}
MAX_BYTES = 15 * 1000 * 1000  # 15 MB raw (≤ 20 MiB base64)
CANDIDATE_TTL = timedelta(hours=24)
BODY_PART = "body"


class DocumentRefused(Exception):
    """The request is refused (or failed); ``reason`` is a plain sentence for the caller."""

    outcome = "refused"

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class DocumentFetchError(DocumentRefused):
    """The document could not be fetched (Gmail / render failure)."""

    outcome = "error"


def _norm_mime(mime: str | None) -> str:
    value = (mime or "").split(";")[0].strip().lower()
    return _MIME_ALIASES.get(value, value)


def _audit(
    db: "Session",
    *,
    user_id: str,
    mailbox: str,
    message_id: str,
    part: str,
    caller: str,
    act_sub: str | None,
    outcome: str,
    reason: str | None = None,
    mime: str | None = None,
    size: int | None = None,
    sha256: str | None = None,
    source: str | None = None,
    link_host: str | None = None,
) -> None:
    from db.models import DocumentFetch

    db.add(
        DocumentFetch(
            user_id=user_id,
            mailbox=(mailbox or "")[:320],
            message_id=(message_id or "")[:64],
            part=(part or "")[:64],
            caller=(caller or "")[:16],
            act_sub=act_sub,
            mime=mime,
            size_bytes=size,
            sha256=sha256,
            outcome=outcome,
            reason=reason,
            source=source,
            link_host=(link_host or None) and link_host[:255],
        )
    )
    db.commit()


def _candidate_row(db: "Session", user_id: str, mailbox: str, message_id: str):
    from sqlalchemy import func

    from db.models import InvoiceCandidate

    cutoff = (datetime.now(timezone.utc) - CANDIDATE_TTL).replace(tzinfo=None)
    return (
        db.query(InvoiceCandidate)
        .filter(
            InvoiceCandidate.user_id == user_id,
            func.lower(InvoiceCandidate.mailbox) == (mailbox or "").strip().lower(),
            InvoiceCandidate.message_id == message_id,
            InvoiceCandidate.created_at >= cutoff,
        )
        .order_by(InvoiceCandidate.created_at.desc())
        .first()
    )


# ---------------------------------------------------------------------------
# content readers (fake + Gmail) — the only body/attachment reads in src/
# ---------------------------------------------------------------------------


def _fake_root() -> str:
    from config.settings import get_settings

    return (get_settings().gmail_fake_dir or "").strip()


def _b64url(data: str) -> bytes:
    return base64.urlsafe_b64decode((data or "").encode("ascii") + b"=" * (-len(data or "") % 4))


def _walk(part: dict):
    yield part
    for child in part.get("parts") or []:
        yield from _walk(child)


def _gmail_part_bytes(service, message_id: str, part: dict) -> bytes:
    body = part.get("body") or {}
    if body.get("data"):
        return _b64url(body["data"])
    attachment_id = body.get("attachmentId")
    if not attachment_id:
        return b""
    raw = execute_with_backoff(
        service.users().messages().attachments().get(userId="me", messageId=message_id, id=attachment_id)
    )
    return _b64url((raw or {}).get("data") or "")


def _gmail_message(service, message_id: str) -> dict:
    return (
        execute_with_backoff(
            service.users().messages().get(userId="me", id=message_id, format="full")
        )
        or {}
    )


def _read_attachment(db, account, message_id: str, part_id: str) -> tuple[bytes, str, str]:
    root = _fake_root()
    if root:
        from channels.gmail.adapter import FakeGmailAdapter

        return FakeGmailAdapter(root, account.google_email).read_attachment_bytes(message_id, part_id)
    service = gmail_service_for(db, account)
    message = _gmail_message(service, message_id)
    for part in _walk(message.get("payload") or {}):
        if str(part.get("partId") or "") == str(part_id) and (part.get("filename") or "").strip():
            data = _gmail_part_bytes(service, message_id, part)
            return data, part.get("filename") or "", (part.get("mimeType") or "").lower()
    raise ChannelError(f"part {part_id} is no longer in message {message_id}")


def _read_body(db, account, message_id: str) -> dict:
    root = _fake_root()
    if root:
        from channels.gmail.adapter import FakeGmailAdapter

        return FakeGmailAdapter(root, account.google_email).read_body(message_id)
    service = gmail_service_for(db, account)
    message = _gmail_message(service, message_id)
    html = text = None
    inline: dict[str, tuple[str, bytes]] = {}
    for part in _walk(message.get("payload") or {}):
        mime = (part.get("mimeType") or "").lower()
        headers = {(h.get("name") or "").lower(): h.get("value") or "" for h in part.get("headers") or []}
        if mime == "text/html" and html is None and not (part.get("filename") or "").strip():
            html = _gmail_part_bytes(service, message_id, part).decode("utf-8", "replace")
        elif mime == "text/plain" and text is None and not (part.get("filename") or "").strip():
            text = _gmail_part_bytes(service, message_id, part).decode("utf-8", "replace")
        elif mime.startswith("image/") and headers.get("content-id"):
            cid = headers["content-id"].strip().strip("<>")
            inline[cid] = (mime, _gmail_part_bytes(service, message_id, part))
    return {"html": html, "text": text, "inline": inline}


# ---------------------------------------------------------------------------
# the tool
# ---------------------------------------------------------------------------


def get_invoice_document(
    db: "Session",
    user_id: str,
    *,
    mailbox: str,
    message_id: str,
    attachment_id: str | None = None,
    body: bool = False,
    caller: str,
    act_sub: str | None,
) -> dict:
    """One candidate document: ``{filename, mime, size, sha256, data_base64, rendered_from_body, source,
    link_host}`` — ``source`` is ``attachment`` | ``hosted_link`` | ``body_render``; ``link_host`` is the
    host a hosted PDF came from (never a URL), else ``None``.

    Raises :class:`DocumentRefused` (``outcome=refused``) or
    :class:`DocumentFetchError` (``outcome=error``) with a plain reason; every
    call writes exactly one ``document_fetches`` row.
    """
    from channels.gmail.store import get_user_mailbox

    part = BODY_PART if body is True and not attachment_id else str(attachment_id or "")
    audit = dict(
        user_id=user_id,
        mailbox=str(mailbox or ""),
        message_id=str(message_id or ""),
        part=part,
        caller=caller,
        act_sub=act_sub,
    )

    def refuse(reason: str, cls=DocumentRefused, **extra):
        _audit(db, outcome=cls.outcome, reason=reason, **audit, **extra)
        raise cls(reason)

    if bool(attachment_id) == bool(body):
        refuse("Give exactly one of attachment_id or body=true")
    if not mailbox or not message_id:
        refuse("mailbox and message_id are required")

    row = _candidate_row(db, user_id, mailbox, message_id)
    if row is None:
        refuse(
            "This message is not an invoice candidate from a find in the last 24 hours — "
            "run find_invoices first"
        )

    if attachment_id:
        listed = next(
            (a for a in row.attachments_json or [] if str(a.get("attachment_id")) == str(attachment_id)),
            None,
        )
        if listed is None:
            refuse("That attachment is not one of this candidate's invoice attachments")
        if _norm_mime(listed.get("mime")) not in ALLOWED_MIMES:
            refuse(f"Only PDF and image documents are returned (this is {listed.get('mime')})")
        if int(listed.get("size") or 0) > MAX_BYTES:
            refuse("The document is larger than 15 MB")
    elif not row.body_candidate:
        refuse("Only an email-body receipt candidate can be rendered from its body")

    account = get_user_mailbox(db, user_id, mailbox)
    if account is None:
        refuse("That mailbox is no longer connected")

    source, link_host = "attachment", None
    try:
        if attachment_id:
            data, filename, mime = _read_attachment(db, account, message_id, str(attachment_id))
            filename = filename or listed.get("filename") or "document"
            mime = _norm_mime(mime or listed.get("mime"))
        else:
            from invoices.hosted_link import fetch_hosted_pdf
            from invoices.render import RenderError, render_email_pdf

            content = _read_body(db, account, message_id)
            hosted = fetch_hosted_pdf(content.get("html")) if content.get("html") else None  # never raises
            if hosted is not None:
                content = None  # the body is not needed any more
                data, mime = hosted.data, "application/pdf"
                filename = hosted.filename or f"{message_id}.pdf"
                source, link_host = "hosted_link", hosted.host
                hosted = None
            else:
                source = "body_render"
                filename, mime = f"{message_id}.pdf", "application/pdf"
            try:
                if source == "body_render":
                    data = render_email_pdf(
                        html=content.get("html"),
                        text=content.get("text"),
                        headers={
                            "from": row.from_addr,
                            "to": row.to_addrs,
                            "date": row.email_date.isoformat() if row.email_date else "",
                            "subject": row.subject,
                        },
                        inline_images=content.get("inline") or {},
                    )
            except RenderError as exc:
                refuse(str(exc), DocumentFetchError)
            finally:
                content = None  # drop the body as soon as it is rendered
    except DocumentRefused:
        raise
    except MailSourceError as exc:
        refuse(
            "Reconnect this mailbox in inbox0 to fetch its documents"
            if exc.reason == "needs_reconnect"
            else f"Gmail could not return the document ({exc.reason})",
            DocumentFetchError,
        )
    except (ChannelError, OSError) as exc:
        refuse(f"The document could not be read: {exc}", DocumentFetchError)
    except Exception as exc:  # noqa: BLE001 — every fetch leaves an audit row, even an unexpected failure
        refuse(f"The document could not be fetched ({type(exc).__name__})", DocumentFetchError)

    if mime not in ALLOWED_MIMES:
        refuse(f"Only PDF and image documents are returned (this is {mime})", mime=mime)
    size = len(data)
    if size > MAX_BYTES:
        refuse("The document is larger than 15 MB", mime=mime, size=size)
    if size == 0:
        refuse("The document is empty", DocumentFetchError, mime=mime)
    digest = hashlib.sha256(data).hexdigest()
    _audit(db, outcome="ok", mime=mime, size=size, sha256=digest, source=source, link_host=link_host, **audit)
    return {
        "filename": filename,
        "mime": mime,
        "size": size,
        "sha256": digest,
        "data_base64": base64.b64encode(data).decode("ascii"),
        "rendered_from_body": source == "body_render",
        "source": source,
        "link_host": link_host,
    }
