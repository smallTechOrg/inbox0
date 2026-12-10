"""A small Gmail-query matcher for the FAKE mailbox only (``INBOX0_GMAIL_FAKE_DIR``; tests/gates).

Real Gmail evaluates ``q`` itself. This approximates the operators Zer0 uses most so the fake answers like
Gmail would: ``from:`` ``to:`` ``subject:`` ``label:`` ``in:`` (inbox/sent/anywhere) ``has:attachment``
``filename:`` ``after:``/``before:`` (``YYYY/MM/DD`` or epoch seconds), ``-`` negation, ``"quoted phrases"`` and bare words
(matched case-insensitively against from/to/subject/snippet). Terms are ANDed; ``OR`` is not supported.
"""

from __future__ import annotations

import re
import shlex
from datetime import datetime, timezone
from typing import Any

_FIELDS = ("from", "to", "subject", "snippet")


def _terms(query: str) -> list[str]:
    try:
        return shlex.split(query)
    except ValueError:
        return query.split()


def _date(value: str) -> datetime | None:
    if value.isdigit():  # Gmail also takes epoch seconds: after:1730419200
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    m = re.fullmatch(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", value)
    if not m:
        return None
    return datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=timezone.utc)


def _term_matches(term: str, msg: dict[str, Any], date: datetime | None) -> bool:
    labels = {str(x).upper() for x in msg.get("labels") or []}
    op, sep, value = term.partition(":")
    op, value = op.lower(), value.lower()
    if sep and op in ("from", "to", "subject"):
        return value in str(msg.get(op) or "").lower()
    if sep and op == "label":
        return value.upper() in labels
    if sep and op == "in":
        return value == "anywhere" or value.upper() in labels
    if sep and op == "has":
        return value == "attachment" and bool(msg.get("attachments"))
    if sep and op == "filename":
        return any(value in str(a.get("filename") or "").lower() for a in msg.get("attachments") or [])
    if sep and op in ("after", "before"):
        bound = _date(value)
        if bound is None or date is None:
            return False
        return date >= bound if op == "after" else date < bound
    needle = term.lower()
    return any(needle in str(msg.get(f) or "").lower() for f in _FIELDS)


def matches(query: str, msg: dict[str, Any], date: datetime | None) -> bool:
    """``msg`` = :meth:`FakeGmailAdapter.message_metadata` output. Spam/Trash never match."""
    labels = {str(x).upper() for x in msg.get("labels") or []}
    if labels & {"SPAM", "TRASH"}:
        return False
    for term in _terms(query):
        negate = term.startswith("-") and len(term) > 1
        if negate:
            term = term[1:]
        if _term_matches(term, msg, date) == negate:
            return False
    return True
