"""Unit tests for the per-mailbox OAuth client (channels.gmail.oauth)."""

from __future__ import annotations

import base64
import hashlib
import json

import pytest

from tests.fakes.fake_google_oauth import FakeGoogleOAuth


def _client(fake):
    return fake.client(redirect_uri="http://localhost:3000/api/mailboxes/oauth/callback")


def test_pkce_pair_is_s256():
    from channels.gmail.oauth import pkce_pair

    verifier, challenge = pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    assert challenge == expected.decode()
    assert pkce_pair()[0] != verifier


def test_unknown_purpose_rejected():
    from channels.gmail.oauth import pkce_pair

    with pytest.raises(ValueError):
        _client(FakeGoogleOAuth()).authorization_url(
            purpose="spam", state="s", code_challenge=pkce_pair()[1]
        )


def test_exchange_with_wrong_verifier_fails():
    from channels.gmail.oauth import MAILBOX_SCOPES, OAuthExchangeError, pkce_pair

    fake = FakeGoogleOAuth()
    client = _client(fake)
    _, challenge = pkce_pair()
    url = client.authorization_url(purpose="invoices", state="s", code_challenge=challenge)
    code, _ = fake.consent(url, email="tools@example.com")
    with pytest.raises(OAuthExchangeError):
        client.exchange_code(
            code=code, code_verifier=pkce_pair()[0], requested_scopes=MAILBOX_SCOPES["invoices"]
        )


def test_exchange_reads_email_and_scopes():
    from channels.gmail.oauth import MAILBOX_SCOPES, pkce_pair

    fake = FakeGoogleOAuth()
    client = _client(fake)
    verifier, challenge = pkce_pair()
    url = client.authorization_url(purpose="primary", state="s", code_challenge=challenge)
    code, _ = fake.consent(url, email="admin@example.com")
    tokens = client.exchange_code(
        code=code, code_verifier=verifier, requested_scopes=MAILBOX_SCOPES["primary"]
    )
    assert tokens.email == "admin@example.com"
    assert "https://www.googleapis.com/auth/gmail.modify" in tokens.scopes
    assert tokens.refresh_token in fake.refresh_tokens
    # the code is single-use at the fake, as at Google
    from channels.gmail.oauth import OAuthExchangeError

    with pytest.raises(OAuthExchangeError):
        client.exchange_code(code=code, code_verifier=verifier, requested_scopes=[])


def test_id_token_email_fallback():
    from channels.gmail.oauth import _id_token_email

    claims = base64.urlsafe_b64encode(json.dumps({"email": "x@example.com"}).encode()).rstrip(b"=")
    assert _id_token_email(f"h.{claims.decode()}.sig") == "x@example.com"
    assert _id_token_email("garbage") == ""
    assert _id_token_email("") == ""


def test_revoke_never_raises():
    from channels.gmail.oauth import MailboxOAuthClient

    class Boom:
        def post(self, *a, **k):
            raise ConnectionError("down")

    client = MailboxOAuthClient(client_id="c", client_secret="s", redirect_uri="r", http=Boom())
    assert client.revoke("test-refresh-x") is False
    assert client.revoke("") is False


def test_network_failure_on_exchange_is_exchange_error():
    from channels.gmail.oauth import MailboxOAuthClient, OAuthExchangeError

    class Boom:
        def post(self, *a, **k):
            raise ConnectionError("down")

    client = MailboxOAuthClient(client_id="c", client_secret="s", redirect_uri="r", http=Boom())
    with pytest.raises(OAuthExchangeError):
        client.exchange_code(code="c", code_verifier="v", requested_scopes=[])


def test_missing_scope_field_is_not_filled_from_the_request():
    from channels.gmail.oauth import MAILBOX_SCOPES, grant_serves, pkce_pair

    fake = FakeGoogleOAuth(omit_scope=True)
    client = _client(fake)
    verifier, challenge = pkce_pair()
    url = client.authorization_url(purpose="invoices", state="s", code_challenge=challenge)
    code, _ = fake.consent(url, email="tools@example.com")
    tokens = client.exchange_code(code=code, code_verifier=verifier, requested_scopes=MAILBOX_SCOPES["invoices"])
    assert tokens.scopes == []
    assert grant_serves("invoices", tokens.scopes) is False


def test_grant_serves_per_purpose():
    from channels.gmail.oauth import GMAIL_MODIFY_SCOPE, GMAIL_READONLY_SCOPE, grant_serves

    assert grant_serves("primary", ["openid", GMAIL_MODIFY_SCOPE])
    assert not grant_serves("primary", ["openid", GMAIL_READONLY_SCOPE])
    assert grant_serves("invoices", [GMAIL_READONLY_SCOPE])
    assert grant_serves("invoices", [GMAIL_MODIFY_SCOPE])
    assert not grant_serves("invoices", ["openid", "email"])
    assert not grant_serves("invoices", [])
    assert not grant_serves("other", [GMAIL_MODIFY_SCOPE])
