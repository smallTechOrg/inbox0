"""Read-only mode (INBOX0_GMAIL_READ_ONLY): gmail.readonly for every mailbox, no Gmail writes."""

from __future__ import annotations

import pytest


@pytest.fixture
def read_only(monkeypatch):
    import config.settings as m
    from config.settings import Settings

    monkeypatch.setattr(m, "_settings", Settings(_env_file=None, secret_key="unit-test-secret", gmail_read_only=True))
    # Make sure the test-isolation env is not what switches writes off in these tests.
    from channels.gmail import mutations

    monkeypatch.delenv(mutations.WRITE_DISABLED_ENV, raising=False)
    monkeypatch.delenv(mutations.TEST_ISOLATION_ENV, raising=False)


@pytest.fixture
def read_write(monkeypatch):
    import config.settings as m
    from config.settings import Settings

    monkeypatch.setattr(m, "_settings", Settings(_env_file=None, secret_key="unit-test-secret", gmail_read_only=False))


def test_every_purpose_asks_only_readonly(read_only):
    from channels.gmail.oauth import GMAIL_MODIFY_SCOPE, GMAIL_READONLY_SCOPE, mailbox_scopes

    for purpose in ("primary", "invoices"):
        scopes = mailbox_scopes(purpose)
        assert GMAIL_READONLY_SCOPE in scopes
        assert GMAIL_MODIFY_SCOPE not in scopes


def test_readonly_grant_serves_primary_in_read_only_mode(read_only):
    from channels.gmail.oauth import GMAIL_READONLY_SCOPE, grant_serves

    assert grant_serves("primary", ["openid", GMAIL_READONLY_SCOPE])


def test_default_mode_unchanged(read_write):
    from channels.gmail.oauth import GMAIL_MODIFY_SCOPE, GMAIL_READONLY_SCOPE, grant_serves, mailbox_scopes

    assert GMAIL_MODIFY_SCOPE in mailbox_scopes("primary")
    assert not grant_serves("primary", ["openid", GMAIL_READONLY_SCOPE])


def test_writes_disabled_and_nothing_goes_live(read_only):
    from channels.gmail.mutations import gmail_writes_disabled, live_write_allowed

    assert gmail_writes_disabled()
    # Short-circuits before touching the DB: no category can make a write live.
    assert live_write_allowed(None, user_id="u", action="add_label", label_name="Finance/Invoices") is False


def test_mutator_never_calls_gmail(read_only):
    from channels.gmail.mutations import GmailMutator

    class Exploding:
        def users(self):  # any Gmail API use fails the test
            raise AssertionError("Gmail write API was called in read-only mode")

    result = GmailMutator(Exploding()).apply("add_label", "thread-1", label_id="Label_1")
    assert result["simulated"] is True


def test_primary_refresh_asks_only_readonly(read_only):
    """A read-only primary must not refresh with gmail.modify (Google: invalid_scope -> reconnect loop)."""
    from channels.gmail.oauth import (
        GMAIL_MODIFY_SCOPE,
        GMAIL_READONLY_SCOPE,
        GoogleOAuthConfig,
        credentials_from_refresh_token,
    )

    creds = credentials_from_refresh_token(GoogleOAuthConfig(client_id="c", client_secret="s", redirect_uri="http://localhost/cb"), "rt")
    assert GMAIL_READONLY_SCOPE in creds.scopes
    assert GMAIL_MODIFY_SCOPE not in creds.scopes
