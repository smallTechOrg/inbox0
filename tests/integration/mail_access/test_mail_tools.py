"""search_mail / read_mail end to end over POST /mcp (spec/capabilities/mail-access.md; SMA-175).

Fake Zer0 issuer + fake Gmail (tools@acme.test, admin@acme.test). Live Gmail is never reached.
"""

from __future__ import annotations

import pytest

from tests.integration.invoices.support import ADMIN, TOOLS, USER_ID
from tests.integration.mcp.conftest import ACCOUNT0_TOKEN, SUB, TENANT, call, delegated, error_text, ok, plain

T001_TEXT = "Invoice INV-7781 attached. Amount due INR 23,600.00."


def _rows(db):
    from db.models import MailAccess

    db.expire_all()
    return db.query(MailAccess).order_by(MailAccess.created_at, MailAccess.id).all()


def _search(client, fake, **args):
    return call(client, "search_mail", args, identity=plain(fake))


def _read(client, fake, **args):
    return call(client, "read_mail", args, identity=plain(fake))


# ---------------------------------------------------------------------------- tools/list
def test_tools_are_listed_read_only(client):
    from tests.integration.mcp.conftest import rpc

    tools = {t["name"]: t for t in rpc(client, "tools/list").json()["result"]["tools"]}
    for name in ("search_mail", "read_mail"):
        assert tools[name]["annotations"] == {"readOnlyHint": True}
    assert tools["search_mail"]["inputSchema"]["required"] == ["query"]
    assert tools["read_mail"]["inputSchema"]["required"] == ["mailbox", "message_id"]


# ---------------------------------------------------------------------------- search_mail
def test_search_by_sender_returns_metadata_newest_first(client, mcp_env, db_session):
    data = ok(_search(client, mcp_env, query="from:billing@cloudnine.test"))
    assert [m["message_id"] for m in data["messages"]] == [
        "t-009-cloudnine-late-invoice", "t-001-cloudnine-invoice", "t-005-old-invoice"]
    assert {s["address"]: (s["searched"], s["results"], s["error"]) for s in data["mailboxes"]} == {
        TOOLS: (True, 3, None), ADMIN: (True, 0, None)}
    first = data["messages"][1]
    assert first["mailbox"] == TOOLS and first["subject"] == "Invoice INV-7781 for November 2026"
    assert first["attachments"] and set(first["attachments"][0]) == {"filename", "mime", "size"}
    assert set(first) == {"mailbox", "message_id", "thread_id", "date", "from", "to", "subject", "snippet",
                          "labels", "attachments", "url"}  # no body field at all
    assert first["url"].startswith("https://mail.google.com/")
    assert data["truncated"] is False and data["total"] == len(data["messages"])
    assert data["next_page_token"] is None and data["url"].endswith("/#mail-access")

    (row,) = _rows(db_session)
    assert (row.user_id, row.tool, row.caller, row.outcome) == (USER_ID, "search_mail", "zer0", "ok")
    assert row.query == "from:billing@cloudnine.test" and row.result_count == 3
    assert set(row.mailboxes.split(",")) == {TOOLS, ADMIN}


def test_search_sent_and_spam_trash_excluded(client, mcp_env):
    sent = ok(_search(client, mcp_env, query="in:sent"))
    assert [(m["mailbox"], m["message_id"]) for m in sent["messages"]] == [(ADMIN, "a-001-sales-invoice-sent")]
    found = ok(_search(client, mcp_env, query="invoice", max_results=25))
    ids = {m["message_id"] for m in found["messages"]}
    assert "t-006-spam-invoice" not in ids and "a-003-trashed-invoice" not in ids
    assert {"t-001-cloudnine-invoice", "a-001-sales-invoice-sent"} <= ids


def test_search_pages_through_every_hit_without_duplicates(client, mcp_env):
    seen, token, pages = [], None, 0
    while True:
        args = {"query": "from:billing@cloudnine.test", "max_results": 1}
        if token:
            args["page_token"] = token
        data = ok(_search(client, mcp_env, **args))
        seen += [m["message_id"] for m in data["messages"]]
        pages += 1
        token = data["next_page_token"]
        if not token:
            break
        assert pages < 10
    assert pages == 3
    assert seen == ["t-009-cloudnine-late-invoice", "t-001-cloudnine-invoice", "t-005-old-invoice"]


def test_search_one_mailbox_and_token_bound_to_query(client, mcp_env):
    data = ok(_search(client, mcp_env, query="invoice", mailboxes=[ADMIN.upper()]))
    assert [s["address"] for s in data["mailboxes"]] == [ADMIN]
    first = ok(_search(client, mcp_env, query="from:billing@cloudnine.test", max_results=1))
    assert "different query" in error_text(
        _search(client, mcp_env, query="invoice", page_token=first["next_page_token"]))
    assert "not valid" in error_text(_search(client, mcp_env, query="invoice", page_token="!!garbage"))


@pytest.mark.parametrize("args, reason", [
    ({"query": "  "}, "query is required"),
    ({"query": "x" * 501}, "longer than 500"),
    ({"query": "x", "max_results": 26}, "max_results"),
    ({"query": "x", "max_results": True}, "max_results"),
    ({"query": "x", "mailboxes": ["someone@else.test"]}, "not one of your connected mailboxes"),
])
def test_search_bad_arguments_are_refused_and_audited(client, mcp_env, db_session, args, reason):
    assert reason in error_text(_search(client, mcp_env, **args))
    (row,) = _rows(db_session)
    assert row.outcome == "refused" and reason in row.reason


# ---------------------------------------------------------------------------- read_mail
def test_read_plain_text_message(client, mcp_env, db_session):
    data = ok(_read(client, mcp_env, mailbox=TOOLS, message_id="t-001-cloudnine-invoice"))
    assert data["body_text"] == T001_TEXT and data["body_format"] == "text"
    assert data["truncated"] is False and data["body_chars"] == len(T001_TEXT)
    assert data["subject"] == "Invoice INV-7781 for November 2026" and data["from"].endswith("<billing@cloudnine.test>")
    assert data["attachments"] and "data" not in str(data["attachments"][0].keys())
    (row,) = _rows(db_session)
    assert (row.tool, row.outcome, row.message_id, row.mailboxes) == (
        "read_mail", "ok", "t-001-cloudnine-invoice", TOOLS)
    assert row.subject == data["subject"] and row.body_chars == len(T001_TEXT)


def test_read_html_only_message_comes_back_as_text(client, mcp_env):
    data = ok(_read(client, mcp_env, mailbox=TOOLS, message_id="t-003-widgetworld-brochure"))
    assert data["body_format"] == "html_as_text"
    assert "Our November product brochure is attached." in data["body_text"]
    assert "<" not in data["body_text"]


def test_read_clips_to_max_chars(client, mcp_env, monkeypatch):
    import mail_access.reader as reader

    monkeypatch.setattr(reader, "MIN_MAX_CHARS", 10)
    data = ok(_read(client, mcp_env, mailbox=TOOLS, message_id="t-001-cloudnine-invoice", max_chars=10))
    assert data["body_text"] == T001_TEXT[:10] and data["truncated"] is True
    assert data["body_chars"] == len(T001_TEXT)


@pytest.mark.parametrize("args, reason", [
    ({"mailbox": "someone@else.test", "message_id": "t-001-cloudnine-invoice"}, "not one of your connected"),
    ({"mailbox": TOOLS, "message_id": "does-not-exist"}, "not found"),
    ({"mailbox": TOOLS, "message_id": "../etc/passwd"}, "not a valid"),
    ({"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "max_chars": 5}, "max_chars"),
])
def test_read_refusals_are_audited(client, mcp_env, db_session, args, reason):
    assert reason in error_text(_read(client, mcp_env, **args))
    (row,) = _rows(db_session)
    assert row.tool == "read_mail" and row.outcome == "refused" and reason in row.reason


def test_body_text_never_persisted_or_logged(client, mcp_env, db_session, capsys, caplog):
    import sqlalchemy as sa

    ok(_read(client, mcp_env, mailbox=TOOLS, message_id="t-001-cloudnine-invoice"))
    ok(_read(client, mcp_env, mailbox=TOOLS, message_id="t-002-swiftpay-receipt"))
    needles = ("Amount due INR 23,600.00", "Receipt no. SP-55120.")
    engine = db_session.get_bind()
    with engine.connect() as conn:
        for table in sa.inspect(engine).get_table_names():
            for row in conn.execute(sa.text(f'SELECT * FROM "{table}"')):
                for needle in needles:
                    assert needle not in " ".join(str(v) for v in row), table
    out = capsys.readouterr()
    logged = out.out + out.err + caplog.text
    assert "mcp_tool_call" in logged  # the log stream really is captured (else this test proves nothing)
    for needle in needles:
        assert needle not in logged


# ---------------------------------------------------------------------------- Zer0-only policy
@pytest.mark.parametrize("tool, args", [
    ("search_mail", {"query": "invoice"}),
    ("read_mail", {"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice"}),
])
def test_account0_is_refused(client, mcp_env, db_session, tool, args):
    result = call(client, tool, args, bearer=ACCOUNT0_TOKEN, identity=delegated(mcp_env))
    assert error_text(result) == "Only Zer0 can search or read mail"
    (row,) = _rows(db_session)
    assert (row.tool, row.caller, row.outcome) == (tool, "account0", "refused")


@pytest.mark.parametrize("tool, args", [
    ("search_mail", {"query": "invoice"}),
    ("read_mail", {"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice"}),
])
def test_zer0_with_act_is_refused(client, mcp_env, tool, args):
    ident = mcp_env.mint_identity(SUB, TENANT, act_sub="zer0", scope="inbox0:mail.read", linked=True)
    assert error_text(call(client, tool, args, identity=ident)) == "Only Zer0 can search or read mail"


def test_no_identity_is_refused(client, mcp_env):
    assert "no Zer0 identity" in error_text(call(client, "search_mail", {"query": "invoice"}))


def test_unknown_person_gets_nothing(client, mcp_env, db_session):
    ident = mcp_env.mint_identity("sub-nobody", TENANT, linked=True)
    data = ok(call(client, "search_mail", {"query": "invoice"}, identity=ident))
    assert data["messages"] == [] and data["mailboxes"] == [] and "Sign in to inbox0" in data["message"]
    assert "Sign in to inbox0" in error_text(
        call(client, "read_mail", {"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice"}, identity=ident))
    assert _rows(db_session) == []


# ---------------------------------------------------------------------------- agent standard § MCP
def test_search_mail_limit_and_from_to(client, mcp_env, db_session):
    every = ok(_search(client, mcp_env, query="from:billing@cloudnine.test"))
    assert every["total"] == 3 and every["truncated"] is False
    page = ok(_search(client, mcp_env, query="from:billing@cloudnine.test", limit=2))
    # limit is spread over the two mailboxes: one message each per page
    assert len(page["messages"]) == 1 and page["truncated"] is True and page["total"] == 3
    dated = ok(_search(client, mcp_env, query="from:billing@cloudnine.test", **{"from": "2026-11-01"}))
    assert "t-005-old-invoice" not in [m["message_id"] for m in dated["messages"]]
    assert "after:" in dated["query"]


def test_search_mail_bad_limit_and_dates_are_refused(client, mcp_env, db_session):
    assert "limit must be" in error_text(_search(client, mcp_env, query="x", limit=51))
    assert "ISO 8601" in error_text(_search(client, mcp_env, query="x", **{"to": "soon"}))
