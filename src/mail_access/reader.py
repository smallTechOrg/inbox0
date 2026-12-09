"""``read_mail`` — one message's text for Zer0 (spec/capabilities/mail-access.md).

spec/architecture.md › Privacy Boundary › Amendment 2: besides ``invoices/documents.py`` this is the ONLY module
that reads an email body. The text lives in this call's memory and goes straight into the MCP response; no DB
column, file, cache or log line holds it (``mail_accesses`` records ``body_chars`` only). This module never
imports ``llm`` — an import-lint test enforces it.
"""

from __future__ import annotations

import base64
import re
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any

from channels.base import ChannelError
from invoices.mail_source import MailSourceError, _attachment_parts, execute_with_backoff, gmail_service_for
from mail_access.audit import TOOL_READ, MailAccessFailed, MailAccessRefused, record

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

__all__ = ["read_mail", "html_to_text", "DEFAULT_MAX_CHARS", "MIN_MAX_CHARS", "MAX_MAX_CHARS"]

DEFAULT_MAX_CHARS = 20_000
MIN_MAX_CHARS = 1_000
MAX_MAX_CHARS = 100_000
_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


# ---------------------------------------------------------------------------- HTML → text
class _TextExtractor(HTMLParser):
    _SKIP = {"script", "style", "head", "title", "noscript", "template"}
    _BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section",
              "article", "header", "footer", "blockquote", "hr", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in self._SKIP:
            self._skip += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")
        elif tag == "td":
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    """Visible text of an HTML email: scripts/styles dropped, link text kept, whitespace collapsed."""
    parser = _TextExtractor()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:  # noqa: BLE001 — malformed HTML still yields what was parsed
        pass
    return _tidy("".join(parser.parts))


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ---------------------------------------------------------------------------- content readers
def _b64url(data: str) -> bytes:
    return base64.urlsafe_b64decode((data or "").encode("ascii") + b"=" * (-len(data or "") % 4))


def _walk(part: dict):
    yield part
    for child in part.get("parts") or []:
        yield from _walk(child)


def _gmail_part_text(service, message_id: str, part: dict) -> str:
    body = part.get("body") or {}
    if body.get("data"):
        data = _b64url(body["data"])
    elif body.get("attachmentId"):  # a large text part is served like an attachment
        raw = execute_with_backoff(
            service.users().messages().attachments().get(userId="me", messageId=message_id,
                                                         id=body["attachmentId"])
        )
        data = _b64url((raw or {}).get("data") or "")
    else:
        return ""
    return data.decode("utf-8", "replace")


def _read_gmail(db, account, message_id: str) -> dict[str, Any]:
    service = gmail_service_for(db, account)
    message = execute_with_backoff(
        service.users().messages().get(userId="me", id=message_id, format="full")
    ) or {}
    payload = message.get("payload") or {}
    headers = {(h.get("name") or "").lower(): h.get("value") or "" for h in payload.get("headers") or []}
    html = text = None
    for part in _walk(payload):
        mime = (part.get("mimeType") or "").lower()
        if (part.get("filename") or "").strip():
            continue
        if mime == "text/plain" and text is None:
            text = _gmail_part_text(service, message_id, part)
        elif mime == "text/html" and html is None:
            html = _gmail_part_text(service, message_id, part)
    try:
        from datetime import datetime, timezone

        date = datetime.fromtimestamp(int(message.get("internalDate")) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError):
        date = headers.get("date") or None
    return {
        "thread_id": str(message.get("threadId") or message_id),
        "date": date,
        "from": headers.get("from", ""),
        "to": headers.get("to", ""),
        "cc": headers.get("cc", ""),
        "subject": headers.get("subject", ""),
        "labels": list(message.get("labelIds") or []),
        "attachments": [{"filename": a.filename, "mime": a.mime, "size": a.size}
                        for a in _attachment_parts(payload)],
        "html": html,
        "text": text,
    }


def _read_fake(root: str, address: str, message_id: str) -> dict[str, Any]:
    from channels.gmail.adapter import FakeGmailAdapter

    adapter = FakeGmailAdapter(root, address)
    meta = adapter.message_metadata(message_id)
    content = adapter.read_body(message_id)
    return {
        "thread_id": meta["thread_id"],
        "date": meta["date"] or None,
        "from": meta["from"],
        "to": meta["to"],
        "cc": "",
        "subject": meta["subject"],
        "labels": meta["labels"],
        "attachments": [{"filename": a["filename"], "mime": a["mime"], "size": a["size"]}
                        for a in meta["attachments"]],
        "html": content.get("html"),
        "text": content.get("text"),
    }


# ---------------------------------------------------------------------------- the tool
def read_mail(
    db: "Session",
    user_id: str,
    *,
    mailbox: Any,
    message_id: Any,
    max_chars: Any = None,
    caller: str,
    act_sub: str | None,
) -> dict[str, Any]:
    """The mail-access.md ``read_mail`` result. Writes exactly one ``mail_accesses`` row (never the text).

    Raises :class:`MailAccessRefused` / :class:`MailAccessFailed` with a plain reason (already audited).
    """
    from channels.gmail.store import get_user_mailbox, touch_mailbox_used
    from config.settings import get_settings

    address = mailbox.strip() if isinstance(mailbox, str) else ""
    mid = message_id.strip() if isinstance(message_id, str) else ""
    audit: dict[str, Any] = dict(user_id=user_id, tool=TOOL_READ, caller=caller, act_sub=act_sub,
                                 mailboxes=[address[:320]] if address else [], message_id=mid[:64] or None)

    def refuse(reason: str, cls=MailAccessRefused, **extra: Any) -> None:
        record(db, outcome=cls.outcome, reason=reason, **audit, **extra)
        raise cls(reason)

    if not address or not mid:
        refuse("mailbox and message_id are required (from search_mail)")
    if not _ID_RE.match(mid):
        refuse("message_id is not a valid Gmail message id")
    if max_chars is None:
        max_chars = DEFAULT_MAX_CHARS
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not (
        MIN_MAX_CHARS <= max_chars <= MAX_MAX_CHARS
    ):
        refuse(f"max_chars must be a whole number from {MIN_MAX_CHARS} to {MAX_MAX_CHARS}")

    account = get_user_mailbox(db, user_id, address)
    if account is None:
        refuse(f"{address} is not one of your connected mailboxes")
    address = account.google_email
    audit["mailboxes"] = [address]

    not_found = f"That message was not found in {address}"
    root = (get_settings().gmail_fake_dir or "").strip()
    try:
        message = _read_fake(root, address, mid) if root else _read_gmail(db, account, mid)
    except MailSourceError as exc:
        if exc.reason == "needs_reconnect":
            refuse("Reconnect this mailbox in inbox0 to read its mail", MailAccessFailed)
        if exc.reason == "oauth_unconfigured":
            refuse("inbox0's Google sign-in is not configured on this server — ask the inbox0 admin",
                   MailAccessFailed)
        if "HTTP 404" in str(exc) or "HTTP 400" in str(exc):
            refuse(not_found)
        refuse(f"Gmail could not return the message ({exc.reason})", MailAccessFailed)
    except ChannelError as exc:
        refuse(not_found if "not found" in str(exc) else f"The message could not be read: {exc}",
               MailAccessRefused if "not found" in str(exc) else MailAccessFailed)
    except Exception as exc:  # noqa: BLE001 — every read leaves an audit row
        refuse(f"The message could not be read ({type(exc).__name__})", MailAccessFailed)

    text, html = message.pop("text"), message.pop("html")
    if text and text.strip():
        body, body_format = _tidy(text), "text"
    elif html and html.strip():
        body, body_format = html_to_text(html), "html_as_text"
    else:
        body, body_format = "", "none"
    text = html = None  # drop the raw parts as soon as the text is built
    body_chars = len(body)
    truncated = body_chars > max_chars
    if truncated:
        body = body[:max_chars]

    touch_mailbox_used(db, account.id)
    record(db, outcome="ok", subject=message.get("subject") or None, body_chars=body_chars,
           truncated=truncated, **audit)
    return {
        "mailbox": address,
        "message_id": mid,
        **message,
        "body_text": body,
        "body_format": body_format,
        "body_chars": body_chars,
        "truncated": truncated,
    }
