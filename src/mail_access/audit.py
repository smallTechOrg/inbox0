"""``mail_accesses`` rows (spec/data.md › Phase 6) — what Zer0 searched/read, never body text."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

TOOL_SEARCH = "search_mail"
TOOL_READ = "read_mail"


class MailAccessRefused(Exception):
    """Refused (``outcome=refused``); ``reason`` is a plain sentence for the caller."""

    outcome = "refused"

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class MailAccessFailed(MailAccessRefused):
    """Gmail / read failure (``outcome=error``)."""

    outcome = "error"


def record(
    db: "Session",
    *,
    user_id: str,
    tool: str,
    caller: str,
    act_sub: str | None,
    outcome: str,
    mailboxes: list[str] | tuple[str, ...] = (),
    query: str | None = None,
    message_id: str | None = None,
    subject: str | None = None,
    result_count: int | None = None,
    body_chars: int | None = None,
    truncated: bool = False,
    reason: str | None = None,
) -> None:
    """Write and commit one audit row. Free-text columns are clipped by the model layer."""
    from db.models import MailAccess

    db.add(
        MailAccess(
            user_id=user_id,
            tool=tool,
            caller=(caller or "")[:16],
            act_sub=act_sub,
            mailboxes=",".join(mailboxes),
            query=query,
            message_id=(message_id or None) and message_id[:64],
            subject=subject,
            result_count=result_count,
            body_chars=body_chars,
            truncated=bool(truncated),
            outcome=outcome,
            reason=reason,
        )
    )
    db.commit()
