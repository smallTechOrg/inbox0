"""Shared test support for the invoice finder / documents slices.

* :data:`FIXTURE_DIR` — the committed fake Gmail mailboxes (``tests/fixtures/fake_gmail``).
* :class:`StubProvider` — a deterministic stand-in for router0 used by the unit
  / integration suites (the real router0 gate is tests/integration/p13/
  test_router0_live.py). It is also the payload spy: every prompt + system
  string the finder sends is kept on ``.prompts``.
* :func:`install_stub_llm`, :func:`use_fake_gmail`, :func:`seed_invoice_user`.
"""

from __future__ import annotations

import json
import hashlib
from pathlib import Path

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "fake_gmail"
TOOLS = "tools@acme.test"
ADMIN = "admin@acme.test"
USER_ID = "test-user-invoices"
MARKER = b"ZIFIXTURE-7Q9X2-NOT-PERSISTED"
BODY_MARKER = "ZIFIXTURE-BODY-RECEIPT-55120"


def expected() -> dict:
    return json.loads((FIXTURE_DIR / "expected_2026-11.json").read_text(encoding="utf-8"))


def expected_hashes() -> dict:
    return json.loads((FIXTURE_DIR / "expected_2026-11.sha256.json").read_text(encoding="utf-8"))


def _verdict_for(item: dict) -> tuple[str, float]:
    subject = (item.get("subject") or "").lower()
    if "brochure" in subject or item.get("has_list_unsubscribe"):
        return "other", 0.95
    if "payment received" in subject or "receipt" in subject:
        return "receipt", 0.95
    if "charges" in subject or "invoice" in subject:
        return "invoice", 0.9
    return "other", 0.7


def prompt_items(prompt: str) -> list[dict]:
    """The JSON items array the finder embedded under ``## Messages``."""
    tail = prompt.split("## Messages", 1)[1]
    start, end = tail.find("["), tail.rfind("]")
    return json.loads(tail[start : end + 1])


class StubProvider:
    """Deterministic router0 stand-in + payload spy.

    ``mode``: ``ok`` (verdicts by subject), ``garbage`` (non-JSON reply),
    ``error`` (provider failure), ``partial`` (omits every other item).
    """

    name = "router0"
    default_model = "stub-model"

    def __init__(self, mode: str = "ok", overrides: dict | None = None) -> None:
        self.mode = mode
        self.overrides = overrides or {}
        self.prompts: list[str] = []
        self.systems: list[str] = []

    async def call_model(self, prompt, *, system=None, model=None, json_schema=None,
                         temperature=0.0, max_tokens=4096, disable_thinking=False):
        from llm.providers.base import LLMError, LLMResult

        self.prompts.append(prompt)
        self.systems.append(system or "")
        if self.mode == "error":
            raise LLMError("stub provider failure")
        if self.mode == "garbage":
            text = "I think these are mostly invoices, probably."
        else:
            items = prompt_items(prompt)
            if self.mode == "partial":
                items = items[::2]
            out = []
            for item in items:
                kind, conf = self.overrides.get(item["thread_id"], _verdict_for(item))
                out.append({"thread_id": item["thread_id"], "kind": kind, "confidence": conf})
            text = json.dumps(out)
        return LLMResult(text=text, model=model or self.default_model, provider="router0",
                         tokens_in=100, tokens_out=20, latency_ms=5, routed_provider="stub")


def install_stub_llm(monkeypatch, provider: StubProvider | None = None) -> StubProvider:
    import llm.client as client_module
    from llm.client import LLMClient

    provider = provider or StubProvider()
    monkeypatch.setattr(client_module, "_client", LLMClient(provider=provider))
    return provider


def use_fake_gmail(monkeypatch, root: Path | str = FIXTURE_DIR) -> None:
    from config.settings import reset_settings

    monkeypatch.setenv("INBOX0_GMAIL_FAKE_DIR", str(root))
    monkeypatch.setenv("INBOX0_PUBLIC_URL", "http://localhost:3000")
    reset_settings()


def seed_invoice_user(db, *, user_id: str = USER_ID, mailboxes=(TOOLS, ADMIN), status="connected"):
    """A user with one ``invoices`` mailbox per address (placeholder token)."""
    from db import models

    if db.get(models.User, user_id) is None:
        db.add(models.User(id=user_id, email=f"{user_id}@example.com", name="Invoice Tester",
                           zer0_tenant="acme", zer0_sub=f"sub-{user_id}"))
        db.flush()  # parent row first: Postgres enforces gmail_accounts.user_id → users.id
    for address in mailboxes:
        # ids are String(36) — Postgres enforces the length (SQLite never did).
        digest = hashlib.sha1(f"{user_id}|{address}".encode()).hexdigest()[:16]
        db.add(models.GmailAccount(
            id=f"test-gma-{digest}",
            user_id=user_id, google_email=address, refresh_token_encrypted="test-encrypted-token",
            status=status, purpose="invoices", scopes="",
        ))
    db.commit()
    return user_id
