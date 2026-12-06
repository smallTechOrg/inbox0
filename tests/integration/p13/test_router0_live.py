"""Gate: ONE real router0 call of the invoice-candidate tier (spec/capabilities/invoice-finder.md).

Runs the real ``invoices.tiers.screen_with_llm`` on fixture METADATA (an obvious
invoice and an obvious newsletter brochure from the committed fake Gmail) and
asserts the verdicts. Fails — never skips — without the router0 key. The
payload capture proves the request carried metadata only.
"""

from __future__ import annotations

import pytest

from tests.integration.invoices.support import (
    BODY_MARKER,
    FIXTURE_DIR,
    MARKER,
    TOOLS,
    USER_ID,
    seed_invoice_user,
)

pytestmark = pytest.mark.integration


def test_router0_classifies_a_metadata_batch(_require_llm_key, db_session, llm_payload_capture,
                                             monkeypatch):
    from channels.gmail.adapter import FakeGmailAdapter
    from db.models import LlmCall
    from invoices import tiers
    from invoices.mail_source import FakeMailSource
    from llm.client import reset_llm_client

    reset_llm_client()
    seed_invoice_user(db_session, mailboxes=())
    source = FakeMailSource(FakeGmailAdapter(FIXTURE_DIR, TOOLS))
    invoice = source.get_metadata("t-004-hostly-charges")
    newsletter = source.get_metadata("t-003-widgetworld-brochure")

    result = tiers.screen_with_llm(
        [(invoice, "received"), (newsletter, "received")], user_id=USER_ID, db=db_session
    )
    db_session.commit()

    assert result.calls == 1
    assert result.unscreened == set(), f"router0 reply unusable: {result}"
    assert result.verdicts[invoice.message_id][0] == "invoice", result.verdicts
    assert result.accepted(invoice.message_id)
    assert not result.accepted(newsletter.message_id), result.verdicts

    call = db_session.query(LlmCall).one()
    assert call.purpose == "invoice_finder" and call.provider == "router0"
    assert call.run_id is None and call.error is None and call.tokens_in > 0

    sent = "\n".join(llm_payload_capture)
    assert "Hostly" in sent  # the capture saw the real request
    for needle in (BODY_MARKER, MARKER.decode(), "%PDF", "Our November product brochure is attached"):
        assert needle not in sent
    reset_llm_client()
