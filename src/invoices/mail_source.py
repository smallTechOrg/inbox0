"""Where the invoice finder reads mail METADATA from (spec/capabilities/invoice-finder.md).

:class:`MailSource` is the small protocol the finder needs: run the month
search, then read one message's metadata (labels, From/To/Date/Subject,
snippet, attachment part metadata incl. size). Two implementations:

* :class:`GmailMailSource` — ``users.messages.list`` (``q``,
  ``includeSpamTrash=false``, paged) + ``users.messages.get`` ``format=full``
  **masked by ``fields``** so Gmail strips every body/attachment ``data`` member
  server-side (only part ids, filenames, mime types, sizes and headers arrive).
  429 backs off ≤ 3 tries then ``rate_limited``; a refused token →
  ``needs_reconnect``.
* :class:`FakeMailSource` — reads ``INBOX0_GMAIL_FAKE_DIR`` via
  :class:`channels.gmail.adapter.FakeGmailAdapter` (tests/gates only).

This module never reads a body or attachment bytes — that is
``invoices/documents.py``'s job alone (import-lint test).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parseaddr
from typing import TYPE_CHECKING, Protocol

from channels.base import ChannelError, ReauthRequired
from invoices.search_query import SearchQuery

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

    from db.models import GmailAccount

__all__ = [
    "AttachmentMeta",
    "MessageMeta",
    "MailSource",
    "MailSourceError",
    "GmailMailSource",
    "FakeMailSource",
    "mail_source_for",
    "gmail_service_for",
    "MAX_MESSAGES_PER_MAILBOX",
    "ERROR_NEEDS_RECONNECT",
    "ERROR_RATE_LIMITED",
    "ERROR_GMAIL",
    "ERROR_OAUTH_UNCONFIGURED",
]

ERROR_NEEDS_RECONNECT = "needs_reconnect"
ERROR_RATE_LIMITED = "rate_limited"
ERROR_GMAIL = "gmail_error"
#: inbox0's Google OAuth client (INBOX0_GOOGLE_CLIENT_ID/SECRET) is not configured on this deployment.
ERROR_OAUTH_UNCONFIGURED = "oauth_unconfigured"

#: Safety cap on messages scanned per mailbox per find.
MAX_MESSAGES_PER_MAILBOX = 2000
MAX_ATTEMPTS = 3
LIST_PAGE_SIZE = 500

#: Partial-response mask for the metadata read: headers + part tree with
#: ``partId``/``filename``/``mimeType``/``body.size`` only — never ``body.data``
#: nor ``body.attachmentId``.
_PART = "partId,filename,mimeType,body/size"
METADATA_FIELDS = (
    "id,threadId,labelIds,snippet,internalDate,"
    f"payload(headers,{_PART},parts({_PART},parts({_PART},parts({_PART},parts({_PART})))))"
)


class MailSourceError(Exception):
    """A mailbox could not be searched; ``reason`` is the stats ``error`` value."""

    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or reason)
        self.reason = reason


@dataclass(frozen=True)
class AttachmentMeta:
    attachment_id: str  # the stable MIME part id
    filename: str
    mime: str
    size: int

    def as_dict(self) -> dict:
        return {
            "attachment_id": self.attachment_id,
            "filename": self.filename,
            "mime": self.mime,
            "size": self.size,
        }


@dataclass(frozen=True)
class MessageMeta:
    """Privacy-bounded metadata of one message (no body, no bytes)."""

    message_id: str
    thread_id: str
    date: datetime | None
    from_header: str = ""
    to_header: str = ""
    subject: str = ""
    snippet: str = ""
    labels: tuple[str, ...] = ()
    attachments: tuple[AttachmentMeta, ...] = field(default_factory=tuple)
    has_list_unsubscribe: bool = False
    reply_to: str = ""

    @property
    def from_email(self) -> str:
        return parseaddr(self.from_header)[1].lower()

    @property
    def from_name(self) -> str:
        return parseaddr(self.from_header)[0]


class MailSource(Protocol):
    """What the finder needs from one mailbox."""

    address: str

    def search(self, query: SearchQuery) -> list[str]:
        """Message ids matching ``query`` (Spam/Trash excluded)."""

    def get_metadata(self, message_id: str) -> MessageMeta:
        """Metadata of one message."""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        try:
            from email.utils import parsedate_to_datetime

            parsed = parsedate_to_datetime(str(value))
        except (TypeError, ValueError):
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Fake (INBOX0_GMAIL_FAKE_DIR)
# ---------------------------------------------------------------------------


class FakeMailSource:
    """Metadata from the JSON fake mailbox, filtered exactly like the Gmail query."""

    def __init__(self, adapter) -> None:
        self._adapter = adapter
        self.address = adapter.mailbox

    def _meta(self, raw: dict) -> MessageMeta:
        return MessageMeta(
            message_id=raw["id"],
            thread_id=raw.get("thread_id") or raw["id"],
            date=_parse_date(raw.get("date")),
            from_header=raw.get("from") or "",
            to_header=raw.get("to") or "",
            subject=raw.get("subject") or "",
            snippet=raw.get("snippet") or "",
            labels=tuple(raw.get("labels") or ()),
            attachments=tuple(
                AttachmentMeta(a["part_id"], a["filename"], a["mime"], int(a["size"]))
                for a in raw.get("attachments") or []
            ),
        )

    def search(self, query: SearchQuery) -> list[str]:
        if not self._adapter.exists():
            raise MailSourceError(ERROR_GMAIL, f"no fake mailbox directory for {self.address}")
        out: list[str] = []
        for message_id in self._adapter.list_message_ids():
            meta = self._meta(self._adapter.message_metadata(message_id))
            if meta.date is None:
                continue
            if query.matches(
                date=meta.date,
                labels=meta.labels,
                has_attachment=bool(meta.attachments),
                subject=meta.subject,
            ):
                out.append(message_id)
        return out[:MAX_MESSAGES_PER_MAILBOX]

    def get_metadata(self, message_id: str) -> MessageMeta:
        return self._meta(self._adapter.message_metadata(message_id))


# ---------------------------------------------------------------------------
# Real Gmail
# ---------------------------------------------------------------------------


def execute_with_backoff(request, *, sleep: Callable[[float], None] = time.sleep, backoff: float = 1.0):
    """Run one googleapiclient request: 429 → back off ≤ 3 tries → ``rate_limited``.

    401 / a refused refresh → ``needs_reconnect``; anything else → ``gmail_error``.
    """
    from google.auth.exceptions import RefreshError
    from googleapiclient.errors import HttpError

    for attempt in range(MAX_ATTEMPTS):
        try:
            return request.execute()
        except RefreshError as exc:
            raise MailSourceError(ERROR_NEEDS_RECONNECT, "Google refused the stored token") from exc
        except HttpError as exc:
            status = getattr(getattr(exc, "resp", None), "status", None)
            try:
                status = int(status)
            except (TypeError, ValueError):
                status = None
            text = str(exc)
            if status == 401:
                raise MailSourceError(ERROR_NEEDS_RECONNECT, "Gmail rejected the credentials") from exc
            if status == 429 or (status == 403 and "ateLimitExceeded" in text):
                if attempt + 1 < MAX_ATTEMPTS:
                    sleep(backoff * (2**attempt))
                    continue
                raise MailSourceError(ERROR_RATE_LIMITED, "Gmail is rate limiting") from exc
            raise MailSourceError(ERROR_GMAIL, f"Gmail request failed with HTTP {status}") from exc
    raise MailSourceError(ERROR_RATE_LIMITED, "Gmail is rate limiting")  # pragma: no cover


def _attachment_parts(payload: dict) -> list[AttachmentMeta]:
    out: list[AttachmentMeta] = []

    def walk(part: dict) -> None:
        name = (part.get("filename") or "").strip()
        if name:
            out.append(
                AttachmentMeta(
                    attachment_id=str(part.get("partId") or ""),
                    filename=name,
                    mime=(part.get("mimeType") or "").lower(),
                    size=int((part.get("body") or {}).get("size") or 0),
                )
            )
        for child in part.get("parts") or []:
            walk(child)

    walk(payload or {})
    return out


class GmailMailSource:
    """Real Gmail metadata for one mailbox (read-only, metadata-only)."""

    def __init__(
        self,
        service,
        address: str,
        *,
        sleep: Callable[[float], None] = time.sleep,
        backoff: float = 1.0,
    ) -> None:
        self._service = service
        self.address = address
        self._sleep = sleep
        self._backoff = backoff

    def _exec(self, request):
        return execute_with_backoff(request, sleep=self._sleep, backoff=self._backoff)

    def search(self, query: SearchQuery) -> list[str]:
        ids: list[str] = []
        page_token: str | None = None
        while len(ids) < MAX_MESSAGES_PER_MAILBOX:
            kwargs = {
                "userId": "me",
                "q": query.to_gmail_q(),
                "includeSpamTrash": False,
                "maxResults": LIST_PAGE_SIZE,
            }
            if page_token:
                kwargs["pageToken"] = page_token
            page = self._exec(self._service.users().messages().list(**kwargs)) or {}
            ids.extend(m["id"] for m in page.get("messages") or [] if m.get("id"))
            page_token = page.get("nextPageToken")
            if not page_token:
                break
        return list(dict.fromkeys(ids))[:MAX_MESSAGES_PER_MAILBOX]

    def get_metadata(self, message_id: str) -> MessageMeta:
        raw = (
            self._exec(
                self._service.users()
                .messages()
                .get(userId="me", id=message_id, format="full", fields=METADATA_FIELDS)
            )
            or {}
        )
        payload = raw.get("payload") or {}
        headers = {
            (h.get("name") or "").lower(): h.get("value") or ""
            for h in payload.get("headers") or []
        }
        try:
            date = datetime.fromtimestamp(int(raw.get("internalDate")) / 1000, tz=timezone.utc)
        except (TypeError, ValueError):
            date = _parse_date(headers.get("date"))
        return MessageMeta(
            message_id=str(raw.get("id") or message_id),
            thread_id=str(raw.get("threadId") or message_id),
            date=date,
            from_header=headers.get("from", ""),
            to_header=headers.get("to", ""),
            subject=headers.get("subject", ""),
            snippet=raw.get("snippet") or "",
            labels=tuple(raw.get("labelIds") or ()),
            attachments=tuple(_attachment_parts(payload)),
            has_list_unsubscribe=bool(headers.get("list-unsubscribe")),
            reply_to=headers.get("reply-to", ""),
        )


# ---------------------------------------------------------------------------
# factory
# ---------------------------------------------------------------------------


def _fake_dir() -> str:
    from config.settings import get_settings

    return (get_settings().gmail_fake_dir or "").strip()


def gmail_service_for(db: "Session", account: "GmailAccount"):
    """A googleapiclient Gmail service for one mailbox (raises ``MailSourceError``)."""
    from googleapiclient.discovery import build

    from channels.gmail.oauth import OAuthConfigError
    from channels.gmail.store import mailbox_credentials

    try:
        credentials = mailbox_credentials(db, account)
    except ReauthRequired as exc:
        raise MailSourceError(ERROR_NEEDS_RECONNECT, str(exc)) from exc
    except OAuthConfigError as exc:  # deploy misconfiguration: a plain per-mailbox error, never a crash
        raise MailSourceError(ERROR_OAUTH_UNCONFIGURED, str(exc)) from exc
    return build("gmail", "v1", credentials=credentials, cache_discovery=False)


def mail_source_for(db: "Session", account: "GmailAccount") -> MailSource:
    """The fake source when ``INBOX0_GMAIL_FAKE_DIR`` is set, else real Gmail."""
    root = _fake_dir()
    if root:
        from channels.gmail.adapter import FakeGmailAdapter

        try:
            return FakeMailSource(FakeGmailAdapter(root, account.google_email))
        except ChannelError as exc:
            raise MailSourceError(ERROR_GMAIL, str(exc)) from exc
    return GmailMailSource(gmail_service_for(db, account), account.google_email)
