"""/api/invoices/find and /api/invoices/fetch-log (session-scoped dashboard routes)."""

from __future__ import annotations

import pytest

from tests.conftest import session_cookie_for
from tests.integration._helpers import envelope_error, envelope_ok
from tests.integration.invoices.support import (
    ADMIN,
    TOOLS,
    USER_ID,
    expected,
    install_stub_llm,
    seed_invoice_user,
    use_fake_gmail,
)


@pytest.fixture
def client(api_client, db_session, monkeypatch):
    use_fake_gmail(monkeypatch)
    install_stub_llm(monkeypatch)
    seed_invoice_user(db_session)
    name, value = session_cookie_for(USER_ID)
    api_client.cookies.set(name, value, domain="testserver.local")
    return api_client


def test_find_route_returns_the_finder_result(client, db_session):
    from db.models import InvoiceFindRun

    data = envelope_ok(client.get("/api/invoices/find", params={"month": "2026-11"}))
    exp = expected()
    assert {s["address"]: s["candidates"] for s in data["mailboxes"]} == exp["mailboxes"]
    assert sorted(c["subject"] for c in data["candidates"]) == sorted(exp["subjects"])
    run = db_session.query(InvoiceFindRun).one()
    assert run.caller == "dashboard" and run.act_sub is None


@pytest.mark.parametrize(
    "params, message",
    [({}, "month is required"), ({"month": "2026/11"}, "YYYY-MM"),
     ({"month": "2026-11", "page_token": "zzz"}, "page_token")],
)
def test_find_route_bad_input_is_400_plain_message(client, params, message):
    response = client.get("/api/invoices/find", params=params)
    assert response.status_code == 400
    error = envelope_error(response, "validation_error")
    assert message in error["message"] and "Traceback" not in error["message"]


def test_routes_require_a_session(api_client):
    assert api_client.get("/api/invoices/find", params={"month": "2026-11"}).status_code == 401
    assert api_client.get("/api/invoices/fetch-log").status_code == 401


def test_fetch_log_lists_rows_with_subject_and_filename(client, db_session):
    from invoices.documents import DocumentRefused, get_invoice_document

    assert envelope_ok(client.get("/api/invoices/fetch-log")) == []
    envelope_ok(client.get("/api/invoices/find", params={"month": "2026-11"}))
    get_invoice_document(db_session, USER_ID, mailbox=ADMIN, message_id="a-001-sales-invoice-sent",
                         attachment_id="2", caller="account0", act_sub="account0")
    with pytest.raises(DocumentRefused):
        get_invoice_document(db_session, USER_ID, mailbox=TOOLS,
                             message_id="t-003-widgetworld-brochure", attachment_id="2",
                             caller="account0", act_sub="account0")
    rows = envelope_ok(client.get("/api/invoices/fetch-log", params={"limit": 50}))
    assert len(rows) == 2
    by_outcome = {r["outcome"]: r for r in rows}
    ok = by_outcome["ok"]
    assert ok["subject"] == "Tax Invoice ACME/2026-27/118 — November supplies"
    assert ok["filename"] == "ACME-INV-118.pdf" and ok["part"] == "2"
    assert ok["mime"] == "application/pdf" and ok["size_bytes"] > 0
    assert ok["caller"] == "account0" and ok["act_sub"] == "account0" and ok["fetched_at"]
    refused = by_outcome["refused"]
    assert refused["subject"] == "" and refused["reason"]
    assert set(ok) == {"fetched_at", "caller", "act_sub", "mailbox", "subject", "part", "filename",
                       "mime", "size_bytes", "outcome", "reason"}
    assert len(envelope_ok(client.get("/api/invoices/fetch-log", params={"limit": 1}))) == 1


def test_fetch_log_is_per_user(client, db_session):
    from db.models import DocumentFetch

    seed_invoice_user(db_session, user_id="test-user-other", mailboxes=())
    db_session.add(DocumentFetch(user_id="test-user-other", mailbox="x@example.com", message_id="m",
                                 part="2", caller="account0", outcome="refused", reason="no"))
    db_session.commit()
    assert envelope_ok(client.get("/api/invoices/fetch-log")) == []
