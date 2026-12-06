"""The invoice finder's search window + Gmail query (spec/capabilities/invoice-finder.md).

Pure functions, no I/O:

* :func:`month_window` — ``YYYY-MM`` + ``days_before``/``days_after`` + IANA
  timezone → ``[from, to)`` as aware datetimes (``to`` exclusive).
* :class:`SearchQuery` — the per-mailbox query. :meth:`SearchQuery.to_gmail_q`
  renders the Gmail ``q`` string the spec fixes; :meth:`SearchQuery.matches` is
  the same predicate evaluated locally (used by the fake mail source so the
  fixture mailboxes obey exactly the rules real Gmail applies).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = [
    "WindowError",
    "SUBJECT_KEYWORDS",
    "SearchQuery",
    "month_window",
    "subject_matches_keywords",
    "EXCLUDED_LABELS",
]

#: Subject keywords of the search query (and the body-candidate gate).
SUBJECT_KEYWORDS = ("invoice", "receipt", "bill", "tax invoice", "payment received")

#: Gmail's ``includeSpamTrash=false`` — these labels never reach the finder.
EXCLUDED_LABELS = frozenset({"SPAM", "TRASH"})

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
# Word-boundary match; a trailing "s" covers "invoices"/"receipts"/"bills"
# (Gmail's subject: operator matches word forms the same way in practice).
_SUBJECT_RE = re.compile(
    r"\b(tax\s+invoices?|payment\s+received|invoices?|receipts?|bills?)\b",
    re.IGNORECASE,
)

MAX_DAYS = 31


class WindowError(ValueError):
    """Bad month / day offsets / timezone — the message is user-facing."""


def subject_matches_keywords(subject: str | None) -> bool:
    """True when the subject carries one of the search keywords."""
    return bool(_SUBJECT_RE.search(subject or ""))


def _check_days(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WindowError(f"{name} must be a whole number of days between 0 and {MAX_DAYS}")
    if not 0 <= value <= MAX_DAYS:
        raise WindowError(f"{name} must be between 0 and {MAX_DAYS} (got {value})")
    return value


def month_window(
    month: str, *, days_before: int = 5, days_after: int = 15, timezone_name: str = "Asia/Kolkata"
) -> tuple[datetime, datetime]:
    """``[month start − days_before, month end + 1 day + days_after)`` in ``timezone_name``."""
    match = _MONTH_RE.match(month or "") if isinstance(month, str) else None
    if not match:
        raise WindowError(f"month must look like YYYY-MM (got {month!r})")
    before = _check_days("days_before", days_before)
    after = _check_days("days_after", days_after)
    if not isinstance(timezone_name, str) or not timezone_name.strip():
        raise WindowError("timezone must be an IANA name such as Asia/Kolkata")
    try:
        tz = ZoneInfo(timezone_name.strip())
    except (ZoneInfoNotFoundError, ValueError):
        raise WindowError(f"unknown timezone {timezone_name!r}") from None
    year, mon = int(match.group(1)), int(match.group(2))
    start = datetime(year, mon, 1, tzinfo=tz)
    next_month = datetime(year + (mon == 12), 1 if mon == 12 else mon + 1, 1, tzinfo=tz)
    return start - timedelta(days=before), next_month + timedelta(days=after)


@dataclass(frozen=True)
class SearchQuery:
    """One mailbox search: ``after``/``before`` (aware datetimes, ``before`` exclusive)."""

    after: datetime
    before: datetime

    @property
    def after_epoch(self) -> int:
        return int(self.after.timestamp())

    @property
    def before_epoch(self) -> int:
        return int(self.before.timestamp())

    def to_gmail_q(self) -> str:
        """The exact Gmail ``q`` from the spec (Spam/Trash excluded by the list call)."""
        return (
            f"after:{self.after_epoch} before:{self.before_epoch} "
            '(has:attachment OR subject:(invoice OR receipt OR bill OR "tax invoice" '
            'OR "payment received"))'
        )

    def matches(self, *, date: datetime, labels, has_attachment: bool, subject: str) -> bool:
        """Local evaluation of :meth:`to_gmail_q` + ``includeSpamTrash=false``."""
        if EXCLUDED_LABELS.intersection(labels or ()):
            return False
        when = date if date.tzinfo else date.replace(tzinfo=timezone.utc)
        if not (self.after_epoch <= when.timestamp() < self.before_epoch):
            return False
        return bool(has_attachment) or subject_matches_keywords(subject)
