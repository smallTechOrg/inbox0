"""Section-B ID token verification (nonce, aud = client id, email_verified, tenant pin) and the
fake issuer's v1.1 token exchange (identity with ``act`` + ``scope``) end to end through ``verify_identity``."""

from __future__ import annotations

import base64
import time

import httpx
import pytest

from tests.fakes.fake_zer0 import CLIENT_SECRET, TT_DELEGATION, TT_JWT, FakeZer0, configure_env
from zer0.tokens import IdentityError, verify_id_token, verify_identity


def test_valid_id_token_returns_claims(fake_zer0: FakeZer0):
    claims = verify_id_token(fake_zer0.mint_id_token(nonce="n1", sub="u_1", email="P@Example.com"), nonce="n1")
    assert claims["sub"] == "u_1" and claims["aud"] == "inbox0" and claims["tenant"] == "acme"


def test_nonce_mismatch_is_refused(fake_zer0: FakeZer0):
    with pytest.raises(IdentityError, match="nonce"):
        verify_id_token(fake_zer0.mint_id_token(nonce="n1"), nonce="n2")


def test_unverified_email_is_refused(fake_zer0: FakeZer0):
    with pytest.raises(IdentityError, match="verified"):
        verify_id_token(fake_zer0.mint_id_token(nonce="n", email_verified=False), nonce="n")


def test_id_token_aud_must_be_client_id(fake_zer0: FakeZer0):
    with pytest.raises(IdentityError, match="another agent"):
        verify_id_token(fake_zer0.mint_id_token(nonce="n", aud="sales0"), nonce="n")


def test_id_token_lifetime_over_600s_is_refused(fake_zer0: FakeZer0):
    now = int(time.time())
    with pytest.raises(IdentityError, match="lives longer"):
        verify_id_token(fake_zer0.mint_id_token(nonce="n", iat=now, exp=now + 601), nonce="n")


def test_pinned_tenant_must_match(fake_zer0: FakeZer0, monkeypatch):
    configure_env(monkeypatch, fake_zer0, INBOX0_ZER0_TENANT="smalltech")
    with pytest.raises(IdentityError, match="different organisation"):
        verify_id_token(fake_zer0.mint_id_token(nonce="n", tenant="acme"), nonce="n")
    assert verify_id_token(fake_zer0.mint_id_token(nonce="n", tenant="smalltech"), nonce="n")["tenant"] == "smalltech"


def _basic(client: str, secret: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{client}:{secret}".encode()).decode()}


def test_fake_token_exchange_yields_identity_with_act_and_scope(fake_zer0: FakeZer0):
    """account0 exchanges its sign-in ID token for a delegation, then for an inbox0 identity (C.1)."""
    secret = fake_zer0.clients["account0"]
    id_token = fake_zer0.mint_id_token(nonce="n", aud="account0", sub="u_priya")
    token_url = f"{fake_zer0.issuer}/token"
    grant = "urn:ietf:params:oauth:grant-type:token-exchange"
    r = httpx.post(token_url, headers=_basic("account0", secret), data={
        "grant_type": grant, "subject_token": id_token, "subject_token_type": TT_JWT,
        "requested_token_type": TT_DELEGATION})
    assert r.status_code == 200, r.text
    delegation = r.json()["access_token"]
    assert delegation.startswith("z0d_") and r.json()["expires_in"] == 12 * 3600

    reuse = httpx.post(token_url, headers=_basic("account0", secret), data={
        "grant_type": grant, "subject_token": id_token, "subject_token_type": TT_JWT,
        "requested_token_type": TT_DELEGATION})
    assert reuse.status_code == 400 and reuse.json()["error"] == "invalid_grant"

    r = httpx.post(token_url, headers=_basic("account0", secret), data={
        "grant_type": grant, "subject_token": delegation, "subject_token_type": TT_DELEGATION,
        "audience": "inbox0", "scope": "inbox0:invoices.read"})
    assert r.status_code == 200, r.text
    ident = verify_identity(r.json()["access_token"])
    assert ident.sub == "u_priya" and ident.act_sub == "account0"
    assert ident.scopes == frozenset({"inbox0:invoices.read"})

    fake_zer0.agent_links = {("acme", "account0", "inbox0"): {"inbox0:invoices.read"}}
    bad = httpx.post(token_url, headers=_basic("account0", secret), data={
        "grant_type": grant, "subject_token": delegation, "subject_token_type": TT_DELEGATION,
        "audience": "inbox0", "scope": "inbox0:invoices.write"})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_scope"

    assert httpx.post(f"{fake_zer0.issuer}/revoke", headers=_basic("account0", secret),
                      data={"token": delegation}).status_code == 200
    gone = httpx.post(token_url, headers=_basic("account0", secret), data={
        "grant_type": grant, "subject_token": delegation, "subject_token_type": TT_DELEGATION,
        "audience": "inbox0", "scope": "inbox0:invoices.read"})
    assert gone.status_code == 400


def test_fake_token_endpoint_rejects_wrong_client_secret(fake_zer0: FakeZer0):
    r = httpx.post(f"{fake_zer0.issuer}/token", headers=_basic("inbox0", CLIENT_SECRET + "x"),
                   data={"grant_type": "authorization_code", "code": "x"})
    assert r.status_code == 401
