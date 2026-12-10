"""The three tools end to end over POST /mcp: fake Zer0 + fake Gmail (2 mailboxes) + stub router0."""

from __future__ import annotations

import base64
import hashlib
import io
import json

import pytest

from tests.integration.invoices.support import ADMIN, TOOLS, USER_ID, expected, expected_hashes
from tests.integration.mcp.conftest import (
    ACCOUNT0_TOKEN,
    SUB,
    TENANT,
    ZER0_TOKEN,
    call,
    delegated,
    error_text,
    ok,
    plain,
)

MONTH = {"month": "2026-11"}


def _fetch_rows(db):
    from db.models import DocumentFetch

    db.expire_all()
    return db.query(DocumentFetch).order_by(DocumentFetch.fetched_at, DocumentFetch.id).all()


def _assert_expected_candidates(data):
    exp = expected()
    got = {(c["mailbox"], c["message_id"]) for c in data["candidates"]}
    assert got == {(mb, mid) for mb, ids in exp["message_ids"].items() for mid in ids}
    assert sorted(c["subject"] for c in data["candidates"]) == sorted(exp["subjects"])
    assert {s["address"]: s["candidates"] for s in data["mailboxes"]} == exp["mailboxes"]
    assert data["month"] == "2026-11" and data["find_id"] and data["window"]["from"] and data["window"]["to"]
    assert data["url"].startswith("http://localhost:3000")


# ---------------------------------------------------------------------------- account0 (delegated)
def test_account0_finds_and_fetches_every_document_with_exact_bytes(client, mcp_env, db_session):
    from db.models import InvoiceFindRun

    found = ok(call(client, "find_invoices", MONTH, bearer=ACCOUNT0_TOKEN, identity=delegated(mcp_env)))
    _assert_expected_candidates(found)
    run = db_session.query(InvoiceFindRun).one()
    assert (run.user_id, run.caller, run.act_sub) == (USER_ID, "account0", "account0")

    hashes = expected_hashes()
    fetched = 0
    for cand in found["candidates"]:
        for att in cand["attachments"]:
            result = call(client, "get_invoice_document",
                          {"mailbox": cand["mailbox"], "message_id": cand["message_id"],
                           "attachment_id": att["attachment_id"]},
                          bearer=ACCOUNT0_TOKEN, identity=delegated(mcp_env))
            doc = ok(result)
            raw = base64.b64decode(doc["data_base64"])
            assert hashlib.sha256(raw).hexdigest() == doc["sha256"] == hashes[f"{cand['mailbox']}/{doc['filename']}"]
            assert doc["size"] == len(raw) and doc["rendered_from_body"] is False
            assert doc["mime"] in {"application/pdf", "image/png", "image/jpeg"}
            fetched += 1
    assert fetched >= 5

    rows = _fetch_rows(db_session)
    assert len(rows) == fetched
    assert {(r.outcome, r.caller, r.act_sub) for r in rows} == {("ok", "account0", "account0")}


def test_account0_body_receipt_is_rendered_to_pdf(client, mcp_env, db_session):
    from pypdf import PdfReader

    found = ok(call(client, "find_invoices", MONTH, bearer=ACCOUNT0_TOKEN, identity=delegated(mcp_env)))
    receipt = next(c for c in found["candidates"] if c["message_id"] == "t-002-swiftpay-receipt")
    assert receipt["body_candidate"] is True and receipt["attachments"] == []

    doc = ok(call(client, "get_invoice_document",
                  {"mailbox": TOOLS, "message_id": "t-002-swiftpay-receipt", "body": True},
                  bearer=ACCOUNT0_TOKEN, identity=delegated(mcp_env)))
    pdf = base64.b64decode(doc["data_base64"])
    assert pdf.startswith(b"%PDF") and doc["mime"] == "application/pdf"
    assert doc["rendered_from_body"] is True
    assert (doc["source"], doc["link_host"]) == ("body_render", None)
    assert doc["sha256"] == hashlib.sha256(pdf).hexdigest()
    text = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)
    assert "1,180.00" in text
    row = _fetch_rows(db_session)[-1]
    assert (row.outcome, row.part, row.caller) == ("ok", "body", "account0")


def test_account0_body_receipt_with_stripe_link_returns_hosted_pdf(client, mcp_env, db_session, monkeypatch,
                                                                    tmp_path):
    import invoices.hosted_link as hosted_link
    from tests.integration.invoices.test_documents import STRIPE_PDF, _with_receipt_link, stripe_fetcher

    _with_receipt_link(monkeypatch, tmp_path)
    fetcher = stripe_fetcher()
    monkeypatch.setattr(hosted_link, "FETCHER", fetcher)
    found = ok(call(client, "find_invoices", MONTH, bearer=ACCOUNT0_TOKEN, identity=delegated(mcp_env)))
    receipt = next(c for c in found["candidates"] if c["message_id"] == "t-002-swiftpay-receipt")
    assert receipt["body_candidate"] is True and fetcher.calls == []  # finding never follows links

    doc = ok(call(client, "get_invoice_document",
                  {"mailbox": TOOLS, "message_id": "t-002-swiftpay-receipt", "body": True},
                  bearer=ACCOUNT0_TOKEN, identity=delegated(mcp_env)))
    assert base64.b64decode(doc["data_base64"]) == STRIPE_PDF
    assert (doc["source"], doc["link_host"], doc["rendered_from_body"]) == ("hosted_link", "pay.stripe.com", False)
    assert doc["mime"] == "application/pdf" and doc["sha256"] == hashlib.sha256(STRIPE_PDF).hexdigest()
    row = _fetch_rows(db_session)[-1]
    assert (row.outcome, row.caller, row.source, row.link_host) == ("ok", "account0", "hosted_link",
                                                                     "pay.stripe.com")


def test_document_refusals_from_the_service_are_tool_errors(client, mcp_env, db_session):
    ok(call(client, "find_invoices", MONTH, bearer=ACCOUNT0_TOKEN, identity=delegated(mcp_env)))
    cases = [
        ({"mailbox": TOOLS, "message_id": "t-003-widgetworld-brochure", "attachment_id": "2"},
         "not an invoice candidate"),
        ({"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice"}, "exactly one"),
        ({"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "attachment_id": "2", "body": True},
         "exactly one"),
        ({"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "attachment_id": "9"},
         "not one of this candidate's"),
    ]
    for args, reason in cases:
        assert reason in error_text(call(client, "get_invoice_document", args, bearer=ACCOUNT0_TOKEN,
                                         identity=delegated(mcp_env)))
    rows = _fetch_rows(db_session)
    assert len(rows) == len(cases) and {r.outcome for r in rows} == {"refused"}


@pytest.mark.parametrize(
    "args, reason",
    [
        ({"message_id": "t-001-cloudnine-invoice", "attachment_id": "2"}, "mailbox and message_id are required"),
        ({"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "attachment_id": 2}, "attachment_id must be"),
        ({"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "body": "yes"}, "body must be true or false"),
    ],
)
def test_document_bad_params_are_tool_errors_and_audited(client, mcp_env, db_session, args, reason):
    assert reason in error_text(call(client, "get_invoice_document", args, bearer=ACCOUNT0_TOKEN,
                                     identity=delegated(mcp_env)))
    rows = _fetch_rows(db_session)
    assert len(rows) == 1 and rows[0].outcome == "refused" and reason in rows[0].reason


# ---------------------------------------------------------------------------- Zer0 (plain identity)
def test_zer0_finds_metadata_but_cannot_fetch_documents(client, mcp_env, db_session):
    from db.models import InvoiceFindRun

    found = ok(call(client, "find_invoices", MONTH, bearer=ZER0_TOKEN, identity=plain(mcp_env)))
    _assert_expected_candidates(found)
    assert "data_base64" not in json.dumps(found)
    run = db_session.query(InvoiceFindRun).one()
    assert (run.caller, run.act_sub) == ("zer0", None)

    args = {"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "attachment_id": "2"}
    result = call(client, "get_invoice_document", args, bearer=ZER0_TOKEN, identity=plain(mcp_env))
    assert error_text(result) == "Only account0 can fetch invoice documents"
    # the refusal is in the person's access log
    rows = _fetch_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert (row.user_id, row.outcome, row.caller, row.act_sub) == (USER_ID, "refused", "zer0", None)
    assert (row.mailbox, row.message_id, row.part) == (TOOLS, "t-001-cloudnine-invoice", "2")
    assert row.reason == "Only account0 can fetch invoice documents"


def test_mcp_level_document_refusals_are_audited_for_known_people(client, mcp_env, db_session):
    args = {"mailbox": ADMIN, "message_id": "a-002-cleaning-bill", "body": True}
    error_text(call(client, "get_invoice_document", args, bearer=ACCOUNT0_TOKEN,
                    identity=delegated(mcp_env, scope="inbox0:other.read")))
    error_text(call(client, "get_invoice_document", args, bearer=ZER0_TOKEN, identity=delegated(mcp_env)))
    rows = _fetch_rows(db_session)
    assert [r.outcome for r in rows] == ["refused", "refused"]
    assert {r.part for r in rows} == {"body"}
    assert "inbox0:invoices.read" in rows[0].reason and "issued for account0" in rows[1].reason
    # unverifiable identity → no row (the person is not known)
    error_text(call(client, "get_invoice_document", args, bearer=ACCOUNT0_TOKEN, identity="x.y.z"))
    assert len(_fetch_rows(db_session)) == 2


# ---------------------------------------------------------------------------- list_mailboxes
def test_list_mailboxes_shape(client, mcp_env):
    data = ok(call(client, "list_mailboxes", identity=plain(mcp_env)))
    assert data["url"] == "http://localhost:3000/#mailboxes"
    assert "message" not in data
    for mb in data["mailboxes"]:
        assert set(mb) == {"address", "purpose", "status", "connected_at", "last_used_at", "url"}
        assert mb["purpose"] == "invoices" and mb["status"] == "connected" and mb["connected_at"]
    assert data["total"] == len(data["mailboxes"]) and data["truncated"] is False


def test_list_mailboxes_reports_last_used_after_a_find(client, mcp_env):
    before = ok(call(client, "list_mailboxes", identity=plain(mcp_env)))
    assert all(m["last_used_at"] is None for m in before["mailboxes"])
    ok(call(client, "find_invoices", MONTH, identity=plain(mcp_env)))
    after = ok(call(client, "list_mailboxes", identity=plain(mcp_env)))
    assert all(m["last_used_at"] for m in after["mailboxes"])


# ---------------------------------------------------------------------------- person unknown
def test_unknown_person_gets_zero_mailboxes_and_the_sign_in_message(client, mcp_env, db_session):
    from db.models import DocumentFetch, InvoiceFindRun

    message = "Sign in to inbox0 at http://localhost:3000 and connect your mailboxes"
    stranger = mcp_env.mint_identity("u_stranger", TENANT, linked=True)
    data = ok(call(client, "list_mailboxes", identity=stranger))
    assert data["mailboxes"] == [] and data["message"] == message

    data = ok(call(client, "find_invoices", MONTH, identity=mcp_env.mint_identity("u_stranger", TENANT)))
    assert data["mailboxes"] == [] and data["candidates"] == [] and data["message"] == message
    assert data["next_page_token"] is None

    token = mcp_env.mint_identity("u_stranger", TENANT, act_sub="account0", scope="inbox0:invoices.read")
    assert error_text(call(client, "get_invoice_document",
                           {"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "attachment_id": "2"},
                           bearer=ACCOUNT0_TOKEN, identity=token)) == message
    # same sub in another tenant is a different person
    other = mcp_env.mint_identity(SUB, "other-tenant", linked=True)
    assert ok(call(client, "list_mailboxes", identity=other))["mailboxes"] == []
    db_session.expire_all()
    assert db_session.query(InvoiceFindRun).count() == 0
    assert db_session.query(DocumentFetch).count() == 0


def test_known_person_without_mailboxes_gets_the_message(client, mcp_env, db_session):
    from db import models

    db_session.add(models.User(id="test-user-empty", email="empty@example.com", name="Empty",
                               zer0_tenant=TENANT, zer0_sub="sub-empty"))
    db_session.commit()
    token = mcp_env.mint_identity("sub-empty", TENANT, linked=True)
    data = ok(call(client, "list_mailboxes", identity=token))
    assert data["mailboxes"] == [] and "Sign in to inbox0" in data["message"]
    data = ok(call(client, "find_invoices", MONTH, identity=mcp_env.mint_identity("sub-empty", TENANT)))
    assert data["candidates"] == [] and "connect your mailboxes" in data["message"]


# ---------------------------------------------------------------------------- bad params / unknown tool
@pytest.mark.parametrize(
    "name, args, reason",
    [
        ("find_invoices", {}, "from and to are required"),
        ("find_invoices", {"from": "2026-11-01"}, "both from and to"),
        ("find_invoices", {"from": "2026-11-01", "to": "2026-10-01"}, "to must be after from"),
        ("find_invoices", {"from": "2026-01-01", "to": "2026-12-01"}, "at most 92 days"),
        ("find_invoices", {"from": "Nov 1", "to": "2026-12-01"}, "ISO 8601"),
        ("find_invoices", {"month": "2026-11", "limit": 51}, "limit must be"),
        ("list_mailboxes", {"limit": 0}, "limit must be"),
        ("find_invoices", {"month": "2026/11"}, "YYYY-MM"),
        ("find_invoices", {"month": "2026-11", "days_before": "5"}, "whole number"),
        ("find_invoices", {"month": "2026-11", "days_after": 99}, None),
        ("find_invoices", {"month": "2026-11", "timezone": "Mars/Olympus"}, None),
        ("find_invoices", {"month": "2026-11", "mailboxes": "tools@acme.test"}, "list of mailbox"),
        ("find_invoices", {"month": "2026-11", "mailboxes": ["nobody@acme.test"]}, "not one of your connected"),
        ("find_invoices", {"month": "2026-11", "page_token": "zzz"}, "page_token"),
        ("delete_mail", {}, "Unknown tool"),
    ],
)
def test_bad_params_are_tool_errors(client, mcp_env, name, args, reason):
    result = call(client, name, args, identity=plain(mcp_env))
    text = error_text(result)
    assert text and "Traceback" not in text
    if reason:
        assert reason in text
    assert json.loads(result["content"][0]["text"]) == {"error": text}


def test_arguments_must_be_an_object(client, mcp_env):
    from tests.integration.mcp.conftest import rpc

    r = rpc(client, "tools/call", {"name": "list_mailboxes", "arguments": [1]}, identity=plain(mcp_env))
    assert "arguments must be an object" in error_text(r.json()["result"])


# ---------------------------------------------------------------------------- log line
class _Recorder:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def info(self, event, **kw):
        self.events.append((event, kw))

    warning = info
    exception = info


def test_one_log_line_per_call_without_token_or_bytes(client, mcp_env, monkeypatch):
    import mcp.server as server

    recorder = _Recorder()
    monkeypatch.setattr(server, "log", recorder)
    identity = delegated(mcp_env)
    ok(call(client, "find_invoices", MONTH, bearer=ACCOUNT0_TOKEN, identity=identity))
    doc = ok(call(client, "get_invoice_document",
                  {"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "attachment_id": "2"},
                  bearer=ACCOUNT0_TOKEN, identity=delegated(mcp_env)))
    error_text(call(client, "get_invoice_document",
                    {"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "attachment_id": "2"},
                    bearer=ZER0_TOKEN, identity=plain(mcp_env)))
    calls = [kw for event, kw in recorder.events if event == "mcp_tool_call"]
    assert len(calls) == 3
    for kw in calls:
        assert {"sub", "tenant", "caller", "act", "tool", "decision", "latency_ms"} <= set(kw)
        assert kw["sub"] == SUB and kw["tenant"] == TENANT
    assert [(k["tool"], k["caller"], k["act"], k["decision"]) for k in calls] == [
        ("find_invoices", "account0", "account0", "allowed"),
        ("get_invoice_document", "account0", "account0", "allowed"),
        ("get_invoice_document", "zer0", None, "refused_delegated_only"),
    ]
    assert calls[1]["sha256"] == doc["sha256"] and calls[1]["size"] == doc["size"]
    blob = repr(recorder.events)
    for secret in (ACCOUNT0_TOKEN, ZER0_TOKEN, identity, doc["data_base64"][:40]):
        assert secret not in blob


# ---------------------------------------------------------------------------- agent standard § MCP
def test_find_invoices_from_to_matches_the_month_window_and_pages_by_limit(client, mcp_env):
    by_month = ok(call(client, "find_invoices", {**MONTH, "limit": 50}, identity=plain(mcp_env)))
    # month 2026-11 with the default 5/15 days = [2026-10-27, 2026-12-16) in Asia/Kolkata
    window = {"from": "2026-10-27", "to": "2026-12-16"}
    first = ok(call(client, "find_invoices", {**window, "limit": 2}, identity=plain(mcp_env)))
    assert first["window"] == by_month["window"] and first["month"] == "2026-10"
    assert len(first["candidates"]) == 2
    assert first["total"] == by_month["total"] == len(by_month["candidates"]) > 2
    assert first["truncated"] is True and first["next_page_token"]
    seen = [(c["mailbox"], c["message_id"]) for c in first["candidates"]]
    token = first["next_page_token"]
    while token:
        page = ok(call(client, "find_invoices", {**window, "limit": 2, "page_token": token}, identity=plain(mcp_env)))
        seen += [(c["mailbox"], c["message_id"]) for c in page["candidates"]]
        token = page["next_page_token"]
        assert page["truncated"] is bool(token)
    assert sorted(seen) == sorted((c["mailbox"], c["message_id"]) for c in by_month["candidates"])
    assert all(c["url"].startswith("https://mail.google.com/") for c in by_month["candidates"])


def test_find_invoices_default_limit_is_20(client, mcp_env):
    data = ok(call(client, "find_invoices", MONTH, identity=plain(mcp_env)))
    assert len(data["candidates"]) == min(20, data["total"])
