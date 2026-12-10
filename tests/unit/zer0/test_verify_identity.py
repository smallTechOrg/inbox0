"""Contract A (+ v1.1) verification of ``X-Zer0-Identity`` against a real local fake issuer
(zer0 spec/identity.md › Testing without Zer0; spec/capabilities/mcp-server.md success criteria)."""

from __future__ import annotations

import time

import pytest

from tests.fakes.fake_zer0 import FakeZer0, configure_env
from zer0 import issuer as issuer_mod
from zer0.tokens import (
    Identity,
    IdentityError,
    IssuerUnavailable,
    highest_role,
    role_at_least,
    verify_identity,
)


def test_valid_identity_is_parsed(fake_zer0: FakeZer0):
    token = fake_zer0.mint_identity(sub="u_8f3a", tenant="acme", roles=("editor",), slack_user_id="U123")
    ident = verify_identity(token)
    assert isinstance(ident, Identity)
    assert ident.sub == "u_8f3a" and ident.tenant == "acme"
    assert ident.email == "u_8f3a@example.com" and ident.name == "Test u_8f3a"
    assert ident.roles == ("editor",)
    assert ident.act_sub is None and ident.scopes == frozenset() and ident.linked is None
    assert ident.slack_user_id == "U123" and ident.jti


def test_act_and_scope_are_parsed(fake_zer0: FakeZer0):
    token = fake_zer0.mint_identity(act_sub="account0", scope="inbox0:invoices.read inbox0:other.read",
                                    linked=True)
    ident = verify_identity(token)
    assert ident.act_sub == "account0"
    assert ident.scopes == frozenset({"inbox0:invoices.read", "inbox0:other.read"})
    assert ident.linked is True


def test_malformed_act_is_refused(fake_zer0: FakeZer0):
    with pytest.raises(IdentityError, match="actor"):
        verify_identity(fake_zer0.mint_identity(act="account0"))


def test_wrong_audience_is_refused(fake_zer0: FakeZer0):
    with pytest.raises(IdentityError, match="another agent") as exc:
        verify_identity(fake_zer0.mint_identity(aud="sales0"))
    assert not isinstance(exc.value, IssuerUnavailable)


def test_custom_audience_parameter(fake_zer0: FakeZer0):
    assert verify_identity(fake_zer0.mint_identity(aud="other0"), audience="other0").sub == "u_test"


def test_wrong_issuer_is_refused(fake_zer0: FakeZer0):
    with pytest.raises(IdentityError, match="not issued by"):
        verify_identity(fake_zer0.mint_identity(iss="https://evil.example.com"))


def test_expired_is_refused(fake_zer0: FakeZer0):
    now = int(time.time())
    with pytest.raises(IdentityError, match="expired"):
        verify_identity(fake_zer0.mint_identity(iat=now - 400, exp=now - 100))


def test_expired_within_60s_skew_is_accepted(fake_zer0: FakeZer0):
    now = int(time.time())
    assert verify_identity(fake_zer0.mint_identity(iat=now - 330, exp=now - 30)).sub == "u_test"


def test_iat_in_future_beyond_skew_is_refused(fake_zer0: FakeZer0):
    now = int(time.time())
    with pytest.raises(IdentityError, match="not valid yet"):
        verify_identity(fake_zer0.mint_identity(iat=now + 120, exp=now + 300))


def test_lifetime_over_300s_is_refused(fake_zer0: FakeZer0):
    now = int(time.time())
    with pytest.raises(IdentityError, match="lives longer"):
        verify_identity(fake_zer0.mint_identity(iat=now, exp=now + 301))


def test_bad_signature_is_refused(fake_zer0: FakeZer0):
    with pytest.raises(IdentityError, match="signature"):
        verify_identity(fake_zer0.sign_with_foreign_key())


def test_tampered_payload_is_refused(fake_zer0: FakeZer0):
    token = fake_zer0.mint_identity(roles=("viewer",))
    other = fake_zer0.mint_identity(roles=("admin",))
    forged = ".".join([token.split(".")[0], other.split(".")[1], token.split(".")[2]])
    with pytest.raises(IdentityError, match="signature"):
        verify_identity(forged)


def test_malformed_token_is_refused(fake_zer0: FakeZer0):
    for junk in ("", "abc", "a.b", "a.b.c.d", "!!!.###.$$$"):
        with pytest.raises(IdentityError):
            verify_identity(junk)


def test_wrong_typ_is_refused(fake_zer0: FakeZer0):
    with pytest.raises(IdentityError, match="identity token"):
        verify_identity(fake_zer0.mint_identity(typ="id_token"))
    with pytest.raises(IdentityError, match="identity token"):
        verify_identity(fake_zer0.mint_identity(typ=None))


def test_tenant_not_allowed_is_refused(fake_zer0: FakeZer0, monkeypatch):
    configure_env(monkeypatch, fake_zer0, INBOX0_ZER0_TENANTS="smalltech, other")
    with pytest.raises(IdentityError, match="tenant"):
        verify_identity(fake_zer0.mint_identity(tenant="acme"))
    assert verify_identity(fake_zer0.mint_identity(tenant="smalltech")).tenant == "smalltech"


def test_empty_tenant_list_allows_any_tenant(fake_zer0: FakeZer0):
    assert verify_identity(fake_zer0.mint_identity(tenant="whoever")).tenant == "whoever"


def test_unknown_kid_triggers_one_refetch_then_ok(fake_zer0: FakeZer0):
    verify_identity(fake_zer0.mint_identity())
    assert fake_zer0.jwks_fetches == 1
    fake_zer0.rotate_key("k2")  # Zer0 rotated: the new key is published
    assert verify_identity(fake_zer0.mint_identity()).sub == "u_test"
    assert fake_zer0.jwks_fetches == 2
    verify_identity(fake_zer0.mint_identity())  # cached now
    assert fake_zer0.jwks_fetches == 2


def test_unknown_kid_twice_within_10s_refetches_only_once(fake_zer0: FakeZer0):
    clock = {"t": 1000.0}
    issuer = issuer_mod.get_issuer()
    issuer._clock = lambda: clock["t"]
    verify_identity(fake_zer0.mint_identity())
    assert fake_zer0.jwks_fetches == 1

    fake_zer0.rotate_key("ghost", publish=False)
    with pytest.raises(IdentityError, match="does not publish"):
        verify_identity(fake_zer0.mint_identity())
    assert fake_zer0.jwks_fetches == 2

    fake_zer0.publish_current_key()  # published now, but the refetch budget is spent
    clock["t"] += 5
    with pytest.raises(IdentityError, match="does not publish"):
        verify_identity(fake_zer0.mint_identity())
    assert fake_zer0.jwks_fetches == 2

    clock["t"] += 6  # >10 s since the last unknown-kid refetch
    assert verify_identity(fake_zer0.mint_identity()).sub == "u_test"
    assert fake_zer0.jwks_fetches == 3


def test_keys_are_cached_for_at_most_an_hour(fake_zer0: FakeZer0):
    clock = {"t": 1000.0}
    issuer_mod.get_issuer()._clock = lambda: clock["t"]
    verify_identity(fake_zer0.mint_identity())
    clock["t"] += 3599
    verify_identity(fake_zer0.mint_identity())
    assert fake_zer0.jwks_fetches == 1
    clock["t"] += 2
    verify_identity(fake_zer0.mint_identity())
    assert fake_zer0.jwks_fetches == 2


def test_issuer_down_is_issuer_unavailable(fake_zer0: FakeZer0):
    token = fake_zer0.mint_identity()
    fake_zer0.stop()
    with pytest.raises(IssuerUnavailable) as exc:
        verify_identity(token)
    assert exc.value.reason == "inbox0 cannot verify Zer0 identity right now"


def test_no_issuer_configured_is_issuer_unavailable(monkeypatch):
    from config.settings import reset_settings

    monkeypatch.setenv("INBOX0_ZER0_ISSUER", "")
    reset_settings()
    issuer_mod.reset_issuer_cache()
    with pytest.raises(IssuerUnavailable):
        verify_identity("a.b.c")


def test_role_helpers():
    assert highest_role(["viewer", "admin", "junk"]) == "admin"
    assert highest_role([]) is None and highest_role(["owner"]) is None
    assert role_at_least(("editor",), "viewer") and role_at_least(("editor",), "editor")
    assert not role_at_least(("editor",), "admin")
    assert not role_at_least((), "viewer")
