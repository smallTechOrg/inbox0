"""The ``llm_calls`` cost ledger writer (spec/data.md § llm_calls).

One row per router0 call. ``purpose`` is ``triage`` (graph runs, ``run_id`` set)
or ``invoice_finder`` (``run_id`` is ``None``); ``provider`` is always
``router0`` and ``routed_provider`` is the upstream router0 reported in its
``X-Router0-Provider`` header. Writing the ledger never fails the caller.
"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass

__all__ = ["LLMCallRecord", "record_llm_call", "PURPOSE_TRIAGE", "PURPOSE_INVOICE_FINDER"]

PURPOSE_TRIAGE = "triage"
PURPOSE_INVOICE_FINDER = "invoice_finder"
VALID_PURPOSES = frozenset({PURPOSE_TRIAGE, PURPOSE_INVOICE_FINDER})

_log = logging.getLogger("zero_inbox.llm.ledger")


@dataclass(frozen=True)
class LLMCallRecord:
    """Accounting for one LLM call (never the prompt or the reply)."""

    user_id: str
    run_id: str | None
    purpose: str
    provider: str
    model: str
    routed_provider: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    est_cost_usd: float = 0.0
    was_fallback: bool = False
    error: str | None = None
    #: The ``llm_calls`` row id once persisted, else ``None``.
    id: str | None = None


def record_llm_call(record: LLMCallRecord, db=None) -> LLMCallRecord:
    """Persist ``record`` as one ``llm_calls`` row; returns it with ``id`` set.

    Uses ``db`` (an open Session, flushed but not committed) when given,
    otherwise a short-lived session of its own. Never raises: a ledger failure
    is logged and the record comes back with ``id=None``.
    """
    if record.purpose not in VALID_PURPOSES:
        raise ValueError(f"unknown llm_calls.purpose {record.purpose!r}")
    from db.models import LlmCall

    def _row() -> LlmCall:
        return LlmCall(
            user_id=record.user_id,
            run_id=record.run_id,
            purpose=record.purpose,
            provider=(record.provider or "router0")[:16],
            routed_provider=(record.routed_provider or None),
            model=(record.model or "")[:120],
            tokens_in=int(record.tokens_in or 0),
            tokens_out=int(record.tokens_out or 0),
            latency_ms=int(record.latency_ms or 0),
            est_cost_usd=float(record.est_cost_usd or 0.0),
            was_fallback=bool(record.was_fallback),
            error=record.error,
        )

    try:
        if db is not None:
            row = _row()
            db.add(row)
            db.flush()
            return dataclasses.replace(record, id=row.id)
        from db.session import create_db_session

        with create_db_session() as session:
            row = _row()
            session.add(row)
            session.flush()
            row_id = row.id
        return dataclasses.replace(record, id=row_id)
    except Exception:  # noqa: BLE001 — the ledger never fails the caller
        _log.warning("llm_calls ledger write failed purpose=%s", record.purpose, exc_info=True)
        return record
