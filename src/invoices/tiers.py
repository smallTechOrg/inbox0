"""Invoice candidate tiers for the finder (spec/capabilities/invoice-finder.md, agent.md).

Cheapest first, reusing the finance-invoices-label code (``tools.invoices``):

1. **rule** — qualifying (PDF/image) attachment + invoice keyword in filename /
   subject / sender / snippet (:func:`tools.invoices.rule_match`);
2. **profile** (sender history) — the sender has ≥ 2 non-undone Invoices
   decisions in ``thread_decisions``;
3. **llm** — ONE metadata-only router0 call per ≤ 25 leftover messages, ≤ 8
   calls per find. The prompt is built from :class:`llm.views.ClassifierView`
   (the privacy-bounded type) + ``direction_hint`` — nothing else can reach it.

Every function here sees metadata only (:class:`invoices.mail_source.MessageMeta`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from email.utils import parseaddr
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

from invoices.mail_source import MessageMeta
from llm.views import ClassifierView
from tools.invoices import (
    INVOICES_LABEL,
    SENDER_HISTORY_THRESHOLD,
    is_document_attachment,
    rule_match,
)

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

__all__ = [
    "TIER_RULE",
    "TIER_PROFILE",
    "TIER_LLM",
    "TIER_UNSCREENED",
    "LLM_BATCH_SIZE",
    "LLM_MAX_CALLS",
    "LLM_ACCEPT_KINDS",
    "LLM_MIN_CONFIDENCE",
    "PROMPT_PATH",
    "LlmScreenResult",
    "to_view",
    "direction_hint",
    "qualifying_attachments",
    "invoice_senders",
    "rule_tier",
    "history_tier",
    "build_prompt",
    "parse_verdicts",
    "screen_with_llm",
]

TIER_RULE = "rule"
TIER_PROFILE = "profile"
TIER_LLM = "llm"
TIER_UNSCREENED = "unscreened"

LLM_BATCH_SIZE = 25
LLM_MAX_CALLS = 8
LLM_ACCEPT_KINDS = frozenset({"invoice", "receipt"})
LLM_KINDS = frozenset({"invoice", "receipt", "proforma", "quote", "statement", "other"})
LLM_MIN_CONFIDENCE = 0.5

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "invoice_candidate.md"

#: Mime types ``get_invoice_document`` will return (the rest are not candidates' docs).
DOCUMENT_MIMES = frozenset(
    {"application/pdf", "image/png", "image/jpeg", "image/webp", "image/heic", "image/tiff"}
)


def qualifying_attachments(meta: MessageMeta):
    """The message's PDF/image attachments (finance-invoices-label's definition)."""
    return [a for a in meta.attachments if is_document_attachment(a.filename, a.mime)]


def to_view(meta: MessageMeta) -> ClassifierView:
    """Metadata → the privacy-bounded view (keyed by message id)."""
    return ClassifierView(
        thread_id=meta.message_id,
        sender_address=meta.from_email,
        sender_name=meta.from_name,
        subject=meta.subject,
        has_list_unsubscribe=meta.has_list_unsubscribe,
        reply_to=parseaddr(meta.reply_to)[1].lower() if meta.reply_to else "",
        snippet=meta.snippet,
        attachments=tuple(f"{a.filename}|{a.mime}" for a in meta.attachments),
    )


def direction_hint(meta: MessageMeta, mailbox: str) -> str:
    """``sent`` when the message has the SENT label or From = the mailbox address."""
    if "SENT" in meta.labels:
        return "sent"
    if meta.from_email and meta.from_email == (mailbox or "").strip().lower():
        return "sent"
    return "received"


def invoice_senders(db: "Session", user_id: str) -> set[str]:
    """Sender addresses with ≥ 2 non-undone Invoices decisions for ``user_id``."""
    from sqlalchemy import func

    from db.models import Category, ThreadDecision

    rows = (
        db.query(func.lower(ThreadDecision.sender), func.count(ThreadDecision.id))
        .join(Category, ThreadDecision.category_id == Category.id)
        .filter(
            ThreadDecision.user_id == user_id,
            ThreadDecision.undone == False,  # noqa: E712
            Category.gmail_label_name == INVOICES_LABEL,
        )
        .group_by(func.lower(ThreadDecision.sender))
        .all()
    )
    counts: dict[str, int] = {}
    for sender, count in rows:
        address = parseaddr(sender or "")[1].lower() or (sender or "").lower()
        if address:
            counts[address] = counts.get(address, 0) + int(count)
    return {s for s, n in counts.items() if n >= SENDER_HISTORY_THRESHOLD}


def rule_tier(meta: MessageMeta) -> bool:
    return rule_match(to_view(meta)) is not None


def history_tier(meta: MessageMeta, senders: set[str]) -> bool:
    """Sender-history hit. Attachments are checked by the caller (body candidates too)."""
    return bool(meta.from_email) and meta.from_email in senders


# ---------------------------------------------------------------------------
# LLM tier
# ---------------------------------------------------------------------------


@dataclass
class LlmScreenResult:
    #: message id → (kind, confidence) for every verdict the model returned.
    verdicts: dict[str, tuple[str, float]] = field(default_factory=dict)
    #: ids whose batch failed / was unparseable / was missing from the reply.
    unscreened: set[str] = field(default_factory=set)
    #: ids never sent because the per-find call budget ran out.
    over_budget: set[str] = field(default_factory=set)
    calls: int = 0

    def accepted(self, message_id: str) -> bool:
        kind, confidence = self.verdicts.get(message_id, ("", 0.0))
        return kind in LLM_ACCEPT_KINDS and confidence >= LLM_MIN_CONFIDENCE


def build_prompt(entries: Iterable[tuple[MessageMeta, str]]) -> str:
    """The batch prompt: ClassifierView fields + ``direction_hint`` per message.

    ``MessageMeta`` carries no body by construction; only ``to_view`` output
    (the closed ALLOWED_PROMPT_FIELDS set) plus the direction string is serialized.
    """
    items = []
    for meta, direction in entries:
        item = to_view(meta).to_prompt_dict()
        item["direction_hint"] = direction
        items.append(item)
    template = PROMPT_PATH.read_text(encoding="utf-8")
    return template.replace("{{ITEMS}}", json.dumps(items, ensure_ascii=False, indent=1))


def parse_verdicts(parsed, keys: set[str]) -> dict[str, tuple[str, float]] | None:
    """Model JSON → ``{id: (kind, confidence)}``; ``None`` when unusable."""
    if isinstance(parsed, dict):
        for name in ("results", "items", "messages", "verdicts", "data"):
            if isinstance(parsed.get(name), list):
                parsed = parsed[name]
                break
    if not isinstance(parsed, list):
        return None
    out: dict[str, tuple[str, float]] = {}
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("thread_id") or entry.get("id") or "").strip()
        if key not in keys:
            continue
        kind = str(entry.get("kind") or "").strip().lower()
        if kind not in LLM_KINDS:
            kind = "other"
        try:
            confidence = float(entry.get("confidence"))
        except (TypeError, ValueError):
            confidence = 0.0
        out[key] = (kind, max(0.0, min(1.0, confidence)))
    return out


def screen_with_llm(
    entries: list[tuple[MessageMeta, str]],
    *,
    user_id: str,
    db: "Session | None" = None,
    client=None,
    batch_size: int = LLM_BATCH_SIZE,
    max_calls: int = LLM_MAX_CALLS,
) -> LlmScreenResult:
    """ONE router0 call per ≤ ``batch_size`` messages, ≤ ``max_calls`` calls.

    Never raises on provider/parse failure: that batch becomes ``unscreened``.
    Each call is recorded in ``llm_calls`` with ``purpose=invoice_finder``
    (on ``db`` when given, so the caller's transaction is not contended).
    """
    from llm import get_llm_client, record_llm_call

    result = LlmScreenResult()
    if not entries:
        return result
    llm = client or get_llm_client()
    batches = [entries[i : i + batch_size] for i in range(0, len(entries), batch_size)]
    for index, batch in enumerate(batches):
        keys = {meta.message_id for meta, _ in batch}
        if index >= max_calls:
            result.over_budget.update(keys)
            continue
        parsed, record = llm.complete_json_sync(
            build_prompt(batch),
            purpose="invoice_finder",
            user_id=user_id,
            run_id=None,
            record=False,
        )
        record_llm_call(record, db=db)
        result.calls += 1
        verdicts = parse_verdicts(parsed, keys) if record.error is None else None
        if verdicts is None:
            result.unscreened.update(keys)
            continue
        result.verdicts.update(verdicts)
        result.unscreened.update(keys - set(verdicts))
    return result
