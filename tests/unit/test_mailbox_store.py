"""Multi-mailbox data-access contract (src/channels/gmail/store.py, Phase 4).

Real ORM on the isolated SQLite DB; Google token refresh is the only seam faked
(``store._refresh_credentials``).
"""

from __future__ import annotations

from datetime import datetime

import pytest

from channels.base import ReauthRequired
from channels.gmail import store

ALICE = "test-user-mbx-alice"
BOB = "test-user-mbx-bob"


@pytest.fixture
def users(db_session, monkeypatch):
    from db import models

    monkeypatch.setenv("INBOX0_SECRET_KEY", "unit-test-secret-for-mailboxes")
    monkeypatch.setenv("INBOX0_GOOGLE_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("INBOX0_GOOGLE_CLIENT_SECRET", "test-client-secret")
    import config.settings as m

    m.reset_settings()
    db_session.add_all([
        models.User(id=ALICE, email="alice-mbx@example.com"),
        models.User(id=BOB, email="bob-mbx@example.com"),
    ])
    db_session.commit()
    return db_session


def _connect(db, user_id, address, purpose="invoices", token="rt-1"):
    return store.upsert_mailbox(
        db, user_id=user_id, address=address, refresh_token=token, purpose=purpose,
        scopes="openid email https://www.googleapis.com/auth/gmail.readonly",
    )


def test_two_invoices_mailboxes_connect_and_list_primary_first(users):
    db = users
    _connect(db, ALICE, "tools@example.com")
    _connect(db, ALICE, "admin@example.com")
    primary = _connect(db, ALICE, "alice-mbx@example.com", purpose="primary")
    db.commit()
    rows = store.list_user_mailboxes(db, ALICE)
    assert [r.google_email for r in rows][0] == "alice-mbx@example.com"
    assert rows[0].id == primary.id and rows[0].purpose == "primary"
    assert [r.google_email for r in rows[1:]] == ["tools@example.com", "admin@example.com"]
    assert all(r.status == "connected" for r in rows)
    # token is encrypted at rest
    assert all(r.refresh_token_encrypted != "rt-1" for r in rows)


def test_reconnecting_the_same_address_replaces_the_token_without_a_duplicate(users):
    db = users
    first = _connect(db, ALICE, "tools@example.com", token="rt-old")
    first.status = "needs_reconnect"
    db.commit()
    again = _connect(db, ALICE, "TOOLS@example.com", token="rt-new")
    db.commit()
    assert again.id == first.id
    assert len(store.list_user_mailboxes(db, ALICE)) == 1
    assert again.status == "connected"
    from security.crypto import TokenCipher

    assert TokenCipher().decrypt(again.refresh_token_encrypted) == "rt-new"


def test_at_most_one_primary_and_primary_is_never_downgraded(users):
    db = users
    p = _connect(db, ALICE, "alice-mbx@example.com", purpose="primary")
    second = _connect(db, ALICE, "other@example.com", purpose="primary")
    assert second.purpose == "invoices", "a second primary request is stored as invoices"
    again = _connect(db, ALICE, "alice-mbx@example.com", purpose="invoices")
    assert again.id == p.id and again.purpose == "primary"
    db.commit()
    assert [r.purpose for r in store.list_user_mailboxes(db, ALICE)].count("primary") == 1


def test_lookup_is_case_insensitive_and_user_scoped(users):
    db = users
    mb = _connect(db, ALICE, "Tools@Example.com")
    db.commit()
    assert store.get_user_mailbox(db, ALICE, "tools@example.COM").id == mb.id
    assert store.get_user_mailbox(db, BOB, "tools@example.com") is None
    assert store.get_user_mailbox_by_id(db, ALICE, mb.id).id == mb.id
    assert store.get_user_mailbox_by_id(db, BOB, mb.id) is None
    assert store.list_user_mailboxes(db, BOB) == []


def test_same_address_may_be_connected_by_two_people(users):
    db = users
    a = _connect(db, ALICE, "shared@example.com")
    b = _connect(db, BOB, "shared@example.com")
    db.commit()
    assert a.id != b.id


def test_invalid_purpose_and_empty_inputs_are_refused(users):
    db = users
    with pytest.raises(ValueError, match="purpose"):
        _connect(db, ALICE, "x@example.com", purpose="admin")
    with pytest.raises(ValueError):
        _connect(db, ALICE, "  ")
    with pytest.raises(ValueError):
        _connect(db, ALICE, "x@example.com", token="")


def test_delete_mailbox_removes_its_candidates_only(users):
    from db import models

    db = users
    tools = _connect(db, ALICE, "tools@example.com")
    _connect(db, ALICE, "admin@example.com")
    now = datetime(2026, 12, 1)
    run = models.InvoiceFindRun(
        user_id=ALICE, month="2026-11", window_from=now, window_to=now, caller="dashboard",
    )
    db.add(run)
    db.flush()
    for mailbox in ("Tools@example.com", "admin@example.com"):
        db.add(models.InvoiceCandidate(
            user_id=ALICE, find_run_id=run.id, mailbox=mailbox, message_id="m1",
        ))
    db.commit()
    store.delete_mailbox(db, tools)
    db.commit()
    assert [m.google_email for m in store.list_user_mailboxes(db, ALICE)] == ["admin@example.com"]
    left = db.query(models.InvoiceCandidate).filter_by(user_id=ALICE).all()
    assert [c.mailbox for c in left] == ["admin@example.com"]


def test_refresh_failure_marks_only_that_mailbox_needs_reconnect(users, monkeypatch):
    from google.auth.exceptions import RefreshError

    db = users
    bad = _connect(db, ALICE, "tools@example.com")
    good = _connect(db, ALICE, "admin@example.com")
    db.commit()

    def boom(_credentials):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")

    monkeypatch.setattr(store, "_refresh_credentials", boom)
    with pytest.raises(ReauthRequired):
        store.mailbox_credentials(db, bad)
    db.expire_all()
    assert store.get_user_mailbox_by_id(db, ALICE, bad.id).status == "needs_reconnect"
    assert store.get_user_mailbox_by_id(db, ALICE, good.id).status == "connected"


def test_mailbox_credentials_returns_refreshed_credentials(users, monkeypatch):
    db = users
    mb = _connect(db, ALICE, "tools@example.com", token="rt-good")
    db.commit()
    seen = {}

    def ok(credentials):
        seen["refresh_token"] = credentials.refresh_token
        credentials.token = "access-token"

    monkeypatch.setattr(store, "_refresh_credentials", ok)
    creds = store.mailbox_credentials(db, mb)
    assert creds.token == "access-token"
    assert seen["refresh_token"] == "rt-good"
    assert "https://www.googleapis.com/auth/gmail.readonly" in creds.scopes


def test_undecryptable_token_is_reauth(users):
    db = users
    mb = _connect(db, ALICE, "tools@example.com")
    mb.refresh_token_encrypted = "garbage"
    db.commit()
    with pytest.raises(ReauthRequired):
        store.mailbox_credentials(db, mb)
    db.expire_all()
    assert store.get_user_mailbox_by_id(db, ALICE, mb.id).status == "needs_reconnect"


def test_touch_and_mark_helpers(users):
    db = users
    mb = _connect(db, ALICE, "tools@example.com")
    db.commit()
    assert mb.last_used_at is None
    store.touch_mailbox_used(db, mb.id)
    db.expire_all()
    assert store.get_user_mailbox_by_id(db, ALICE, mb.id).last_used_at is not None
    store.mark_mailbox_needs_reconnect(db, mb.id)
    db.expire_all()
    assert store.get_user_mailbox_by_id(db, ALICE, mb.id).status == "needs_reconnect"


def test_sql_connection_store_works_on_the_primary_only(users, monkeypatch):
    """Triage/legacy sign-in: the primary is used even when invoices mailboxes exist."""

    db = users
    _connect(db, ALICE, "tools@example.com", token="rt-tools")
    db.commit()
    conn_store = store.SqlConnectionStore()
    user_id, account_id = conn_store.upsert_user_and_connection(
        email="alice-mbx@example.com",
        refresh_token_encrypted=conn_store.encrypt("rt-primary"),
    )
    assert user_id == ALICE
    assert conn_store.load_refresh_token(user_id=ALICE) == "rt-primary"
    assert conn_store.connection_for(ALICE)["google_email"] == "alice-mbx@example.com"
    db.expire_all()
    purposes = {m.google_email: m.purpose for m in store.list_user_mailboxes(db, ALICE)}
    assert purposes == {"alice-mbx@example.com": "primary", "tools@example.com": "invoices"}
    assert conn_store.mark_needs_reconnect(ALICE) is True
    db.expire_all()
    assert store.get_user_mailbox(db, ALICE, "tools@example.com").status == "connected"


def test_legacy_signin_promotes_an_existing_invoices_row_for_the_same_address(users):
    db = users
    row = _connect(db, ALICE, "alice-mbx@example.com", purpose="invoices")
    db.commit()
    conn_store = store.SqlConnectionStore()
    _, account_id = conn_store.upsert_user_and_connection(
        email="alice-mbx@example.com",
        refresh_token_encrypted=conn_store.encrypt("rt-primary"),
    )
    assert account_id == row.id
    db.expire_all()
    assert store.get_user_mailbox_by_id(db, ALICE, row.id).purpose == "primary"
