"""Deterministic Invoices tier (spec/capabilities/finance-invoices-label.md).

Pure functions over a :class:`ClassifierView` — no I/O, no LLM. Decides whether a
thread carries an invoice/bill/receipt/tax-document attachment so it can be filed
into Finance › Invoices (Gmail label ``Finance/Invoices``, read by account0).

Inputs are header-level only: attachment filename + mime type, subject, sender
address and the ~90-char snippet. Attachment *contents* and bodies are never seen.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

#: The fixed Gmail label — the account0 interface. Never rename.
INVOICES_LABEL = "Finance/Invoices"
INVOICES_PARENT_LABEL = "Finance"
INVOICES_NAME = "Invoices"

#: Senders with >= this many prior non-undone Invoices decisions skip the keyword check.
SENDER_HISTORY_THRESHOLD = 2

_DOC_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".heic", ".webp", ".tif", ".tiff")

_KEYWORDS = re.compile(
    r"(invoice|inv[-_ ]?\d|\bbill\b|billing|bill[-_ ]?\d|receipt|\brcpt|"
    r"tax[-_ ]?invoice|gst|gstin|gstr|\btds\b|form[-_ ]?16a?\b|form[-_ ]?26as|"
    r"\b26as\b|\bais\b|challan|credit[-_ ]?note|debit[-_ ]?note|payment[-_ ]?advice|"
    r"remittance)",
    re.IGNORECASE,
)


def split_attachment(entry: str) -> tuple[str, str]:
    """``"name.pdf|application/pdf"`` → ``("name.pdf", "application/pdf")``."""
    name, _, mime = (entry or "").rpartition("|")
    if not _:
        return entry or "", ""
    return name, mime


def is_document_attachment(filename: str, mime: str) -> bool:
    mime = (mime or "").lower()
    name = (filename or "").lower().strip()
    if not name:
        return False  # inline parts without a filename are not attachments
    return (
        mime == "application/pdf"
        or mime.startswith("image/")
        or name.endswith(_DOC_EXTENSIONS)
    )


def qualifying_attachments(attachments: Iterable[str]) -> list[str]:
    """Filenames of PDF/image attachments (the only kind that can qualify)."""
    out: list[str] = []
    for entry in attachments or ():
        name, mime = split_attachment(entry)
        if is_document_attachment(name, mime):
            out.append(name)
    return out


def invoice_keyword_hit(view) -> str | None:
    """Where an invoice keyword appears (``filename``/``subject``/``sender``/``snippet``)."""
    for name in qualifying_attachments(getattr(view, "attachments", ()) or ()):
        if _KEYWORDS.search(name):
            return f"attachment '{name}'"
    if _KEYWORDS.search(getattr(view, "subject", "") or ""):
        return "subject"
    local = (getattr(view, "sender_address", "") or "").split("@")[0]
    if _KEYWORDS.search(local):
        return "sender address"
    if _KEYWORDS.search(getattr(view, "snippet", "") or ""):
        return "snippet"
    return None


def rule_match(view) -> str | None:
    """Tier 1: qualifying attachment + invoice keyword → a one-line reason, else None."""
    if not qualifying_attachments(getattr(view, "attachments", ()) or ()):
        return None
    where = invoice_keyword_hit(view)
    if where is None:
        return None
    return f"PDF/image attachment and invoice keyword in {where} (rule — no LLM call)"


def history_match(view, invoice_senders: set[str]) -> str | None:
    """Tier 2: qualifying attachment from a sender already filed as Invoices."""
    sender = (getattr(view, "sender_address", "") or "").lower()
    if not sender or sender not in invoice_senders:
        return None
    if not qualifying_attachments(getattr(view, "attachments", ()) or ()):
        return None
    return "PDF/image attachment from a known invoice sender (sender history — no LLM call)"


def qualifies(view) -> bool:
    """Contract gate: only threads with a PDF/image attachment may carry the label."""
    return bool(qualifying_attachments(getattr(view, "attachments", ()) or ()))
