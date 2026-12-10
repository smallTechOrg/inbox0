"""X-Zer0-Identity on every tools/call (contract A + v1.1) against the fake Zer0 issuer.

Every refusal is an ``isError: true`` tool result with a plain reason — never a JSON-RPC error.
"""

from __future__ import annotations

import time

import pytest

from tests.integration.mcp.conftest import (
    ACCOUNT0_TOKEN,
    SCOPE,
    SUB,
    TENANT,
    ZER0_TOKEN,
    call,
    delegated,
    error_text,
    ok,
    plain,
)


def test_bearer_caller_mapping(client):
    from mcp.server import bearer_caller

    assert bearer_caller(f"Bearer {ZER0_TOKEN}") == "zer0"
    assert bearer_caller(f"bearer {ACCOUNT0_TOKEN}") == "account0"
    assert bearer_caller(f"Bearer {ZER0_TOKEN[:-1]}") is None
    assert bearer_caller("") is None


def test_valid_plain_identity_lists_the_persons_mailboxes(client, mcp_env):
    data = ok(call(client, "list_mailboxes", identity=plain(mcp_env)))
    assert {m["address"] for m in data["mailboxes"]} == {"tools@acme.test", "admin@acme.test"}


def test_valid_delegated_identity(client, mcp_env):
    data = ok(call(client, "list_mailboxes", bearer=ACCOUNT0_TOKEN, identity=delegated(mcp_env)))
    assert len(data["mailboxes"]) == 2


def test_no_header_is_refused(client):
    assert "no Zer0 identity" in error_text(call(client, "list_mailboxes"))
    assert "no Zer0 identity" in error_text(call(client, "find_invoices", {"month": "2026-11"}))


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"aud": "sales0"}, "meant for another agent"),
        ({"iss": "https://evil.example"}, "not issued by this deployment"),
        ({"typ": "JWT"}, "not a Zer0 identity token"),
        ({"iat": int(time.time()) - 400, "exp": int(time.time()) - 100}, "expired"),
        ({"iat": int(time.time()) - 100, "exp": int(time.time()) + 400}, "lives longer"),
    ],
)
def test_invalid_claims_are_refused(client, mcp_env, overrides, reason):
    token = mcp_env.mint_identity(SUB, TENANT, linked=True, **overrides)
    assert reason in error_text(call(client, "list_mailboxes", identity=token))


def test_expired_within_60s_skew_is_accepted(client, mcp_env):
    now = int(time.time())
    token = mcp_env.mint_identity(SUB, TENANT, linked=True, iat=now - 290, exp=now - 30)
    ok(call(client, "list_mailboxes", identity=token))
    token = mcp_env.mint_identity(SUB, TENANT, linked=True, iat=now - 360, exp=now - 61)
    assert "expired" in error_text(call(client, "list_mailboxes", identity=token))


def test_bad_signature_is_refused(client, mcp_env):
    token = mcp_env.sign_with_foreign_key(sub=SUB, tenant=TENANT, linked=True)
    assert "signature is not valid" in error_text(call(client, "list_mailboxes", identity=token))


def test_garbage_token_is_refused(client):
    assert "not a valid JWT" in error_text(call(client, "list_mailboxes", identity="not.a.jwt"))


def test_unknown_kid_triggers_exactly_one_refetch(client, mcp_env):
    ok(call(client, "list_mailboxes", identity=plain(mcp_env)))  # warms discovery + JWKS
    fetches = mcp_env.jwks_fetches
    mcp_env.rotate_key("k2")  # published: a fresh kid the cache has not seen
    ok(call(client, "list_mailboxes", identity=plain(mcp_env)))
    assert mcp_env.jwks_fetches == fetches + 1
    ok(call(client, "list_mailboxes", identity=plain(mcp_env)))  # now cached
    assert mcp_env.jwks_fetches == fetches + 1

    mcp_env.rotate_key("k3", publish=False)  # never published: refused, and no refetch storm (≤ 1 per 10 s)
    for _ in range(3):
        assert error_text(call(client, "list_mailboxes", identity=plain(mcp_env)))
    assert mcp_env.jwks_fetches == fetches + 1


def test_tenant_not_allowed(client, mcp_env, monkeypatch):
    from config.settings import reset_settings

    monkeypatch.setenv("INBOX0_ZER0_TENANTS", "other-org, third")
    reset_settings()
    assert "does not serve the Zer0 tenant 'acme'" in error_text(
        call(client, "list_mailboxes", identity=plain(mcp_env)))
    monkeypatch.setenv("INBOX0_ZER0_TENANTS", "other-org,acme")
    reset_settings()
    ok(call(client, "list_mailboxes", identity=plain(mcp_env)))


@pytest.mark.parametrize("roles", [[], ["guest"]])
def test_no_role_is_refused(client, mcp_env, roles):
    reason = error_text(call(client, "list_mailboxes", identity=plain(mcp_env, roles=roles)))
    assert reason == "You don't have access to inbox0. Ask a Zer0 admin."


def test_higher_roles_pass(client, mcp_env):
    ok(call(client, "list_mailboxes", identity=plain(mcp_env, roles=["admin"])))


def test_act_sub_must_equal_bearer_caller(client, mcp_env):
    # account0's identity replayed with Zer0's bearer
    reason = error_text(call(client, "find_invoices", {"month": "2026-11"}, bearer=ZER0_TOKEN,
                             identity=delegated(mcp_env)))
    assert reason == "The Zer0 identity was issued for account0, but this call was made by zer0."
    # an identity naming another agent, on account0's bearer
    reason = error_text(call(client, "list_mailboxes", bearer=ACCOUNT0_TOKEN,
                             identity=delegated(mcp_env, act_sub="sales0")))
    assert "issued for sales0" in reason


def test_missing_scope_is_refused(client, mcp_env):
    for scope in ("inbox0:mailboxes.write", "", "sales0:invoices.read"):
        token = delegated(mcp_env, scope=scope) if scope else delegated(mcp_env, scope=None)
        reason = error_text(call(client, "find_invoices", {"month": "2026-11"}, bearer=ACCOUNT0_TOKEN,
                                 identity=token))
        assert SCOPE in reason


def test_scope_among_others_is_accepted(client, mcp_env):
    token = delegated(mcp_env, scope=f"inbox0:other.read {SCOPE}")
    ok(call(client, "list_mailboxes", bearer=ACCOUNT0_TOKEN, identity=token))


def test_no_act_on_get_invoice_document_is_refused(client, mcp_env):
    args = {"mailbox": "tools@acme.test", "message_id": "t-001-cloudnine-invoice", "attachment_id": "2"}
    assert error_text(call(client, "get_invoice_document", args, identity=plain(mcp_env))) == (
        "Only account0 can fetch invoice documents")
    assert error_text(call(client, "get_invoice_document", args, bearer=ACCOUNT0_TOKEN,
                           identity=plain(mcp_env))) == "Only account0 can fetch invoice documents"


def test_account0_without_act_is_refused_on_every_tool(client, mcp_env):
    reason = error_text(call(client, "list_mailboxes", bearer=ACCOUNT0_TOKEN, identity=plain(mcp_env)))
    assert "account0 must call inbox0 with a delegated Zer0 identity" in reason


def test_linked_false_is_refused(client, mcp_env):
    token = mcp_env.mint_identity("slack:U123", TENANT, linked=False)
    assert "Link your Slack account" in error_text(call(client, "list_mailboxes", identity=token))
    token = delegated(mcp_env, linked=False)
    assert "Link your Slack account" in error_text(
        call(client, "find_invoices", {"month": "2026-11"}, bearer=ACCOUNT0_TOKEN, identity=token))


def test_issuer_unreachable_is_refused_plainly(client, mcp_env, monkeypatch):
    from config.settings import reset_settings
    from zer0.issuer import reset_issuer_cache

    token = plain(mcp_env)
    monkeypatch.setenv("INBOX0_ZER0_ISSUER", "http://127.0.0.1:9")  # nothing listens on the discard port
    reset_settings()
    reset_issuer_cache()
    reason = error_text(call(client, "list_mailboxes", identity=token))
    assert reason == "inbox0 cannot verify Zer0 identity right now"


def _refused_fetch_rows(db):
    from db.models import DocumentFetch

    db.expire_all()
    return db.query(DocumentFetch).filter(DocumentFetch.outcome == "refused").all()


DOC_ARGS = {"mailbox": "tools@acme.test", "message_id": "t-001-cloudnine-invoice", "attachment_id": "2"}


def test_zer0_delegating_to_itself_cannot_fetch_documents(client, mcp_env, db_session):
    """act.sub must be account0 (not merely equal to the caller) for get_invoice_document."""
    token = delegated(mcp_env, act_sub="zer0")
    result = call(client, "get_invoice_document", DOC_ARGS, bearer=ZER0_TOKEN, identity=token)
    assert error_text(result) == "Only account0 can fetch invoice documents"
    assert "data_base64" not in result["structuredContent"]
    rows = _refused_fetch_rows(db_session)
    assert len(rows) == 1
    assert rows[0].caller == "zer0" and rows[0].act_sub == "zer0"
    assert rows[0].reason == "Only account0 can fetch invoice documents"
    assert rows[0].message_id == "t-001-cloudnine-invoice" and rows[0].part == "2"
    # the same self-delegation still works for the non-document tools
    ok(call(client, "list_mailboxes", bearer=ZER0_TOKEN, identity=token))


def test_account0_bearer_without_act_cannot_fetch_documents(client, mcp_env, db_session):
    result = call(client, "get_invoice_document", DOC_ARGS, bearer=ACCOUNT0_TOKEN, identity=plain(mcp_env))
    assert error_text(result) == "Only account0 can fetch invoice documents"
    rows = _refused_fetch_rows(db_session)
    assert len(rows) == 1 and rows[0].caller == "account0" and rows[0].act_sub is None
