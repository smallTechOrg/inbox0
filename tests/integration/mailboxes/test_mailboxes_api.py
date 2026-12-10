"""Multi-mailbox connect/list/disconnect (spec/capabilities/multi-mailbox.md).

Google is the in-process fake (tests/fakes/fake_google_oauth.py) mounted on the
production ``MailboxOAuthClient`` and on google-auth's token refresh.
"""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from tests.conftest import seed_user, session_cookie_for
from tests.fakes import fake_google_oauth
from tests.integration._helpers import envelope_error, envelope_ok

ALICE = "test-user-alice"
TOOLS = "tools@example.com"
ADMIN = "admin@example.com"


@pytest.fixture
def google(monkeypatch, api_client):
    from api import mailboxes
    from api.app import app

    mailboxes.USED_STATES.clear()
    fake = fake_google_oauth.install(monkeypatch, app)
    yield fake
    app.dependency_overrides.pop(mailboxes.get_mailbox_oauth, None)
    mailboxes.USED_STATES.clear()


def _login(client, user_id: str) -> None:
    client.cookies.clear()
    name, value = session_cookie_for(user_id)
    client.cookies.set(name, value, domain="testserver.local")


def _start(client, purpose="invoices", login_hint=""):
    params = {"purpose": purpose}
    if login_hint:
        params["login_hint"] = login_hint
    response = client.get("/api/mailboxes/connect", params=params, follow_redirects=False)
    assert response.status_code == 302, response.text
    return response.headers["location"]


def _callback(client, code, state):
    return client.get(
        "/api/mailboxes/oauth/callback",
        params={"code": code, "state": state},
        follow_redirects=False,
    )


def connect(client, google, email, purpose="invoices"):
    url = _start(client, purpose)
    code, state = google.consent(url, email=email)
    return _callback(client, code, state)


def _list(client):
    return envelope_ok(client.get("/api/mailboxes"))


# --- happy paths ---------------------------------------------------------


def test_connect_two_invoice_mailboxes_both_connected(auth_client, google, db_session):
    for address in (TOOLS, ADMIN):
        response = connect(auth_client, google, address)
        assert response.status_code == 302
        assert response.headers["location"] == "/#mailboxes"

    rows = _list(auth_client)
    by_address = {r["address"]: r for r in rows}
    # seeded primary (alice@example.com) + two invoices mailboxes
    assert set(by_address) == {"alice@example.com", TOOLS, ADMIN}
    for address in (TOOLS, ADMIN):
        row = by_address[address]
        assert row["purpose"] == "invoices"
        assert row["status"] == "connected"
        assert set(row) == {"id", "address", "purpose", "status", "connected_at", "last_used_at"}
        datetime.fromisoformat(row["connected_at"])  # ISO timestamp
        assert row["last_used_at"] is None
    assert rows[0]["purpose"] == "primary"

    from channels.gmail.store import get_user_mailbox
    from security.crypto import TokenCipher

    account = get_user_mailbox(db_session, ALICE, TOOLS)
    assert account.scopes.split() == ["openid", "email", "https://www.googleapis.com/auth/gmail.readonly"]
    # stored encrypted; decrypts to the token Google issued
    token = google.refresh_token_for(TOOLS)
    assert token not in account.refresh_token_encrypted
    assert TokenCipher().decrypt(account.refresh_token_encrypted) == token


def test_consent_url_is_pkce_offline_select_account_with_hint(auth_client, google):
    url = _start(auth_client, "invoices", login_hint=TOOLS)
    query = parse_qs(urlparse(url).query)
    assert url.startswith("https://accounts.google.com/")
    assert query["scope"] == ["openid email https://www.googleapis.com/auth/gmail.readonly"]
    assert query["code_challenge_method"] == ["S256"]
    assert len(query["code_challenge"][0]) == 43
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent select_account"]
    assert query["login_hint"] == [TOOLS]
    assert query["response_type"] == ["code"]
    assert query["redirect_uri"] == ["http://localhost:3000/api/mailboxes/oauth/callback"]
    assert query["client_id"] == [fake_google_oauth.FAKE_CLIENT_ID]

    primary = parse_qs(urlparse(_start(auth_client, "primary")).query)
    assert primary["scope"] == ["openid email https://www.googleapis.com/auth/gmail.modify"]
    assert "login_hint" not in primary


def test_reconnect_same_address_replaces_token_no_duplicate(auth_client, google, db_session):
    connect(auth_client, google, TOOLS)
    connect(auth_client, google, ADMIN)
    first_token = google.refresh_token_for(TOOLS)
    response = connect(auth_client, google, TOOLS)
    assert response.headers["location"] == "/#mailboxes"
    second_token = google.refresh_token_for(TOOLS)
    assert second_token != first_token

    invoices = [r for r in _list(auth_client) if r["purpose"] == "invoices"]
    assert sorted(r["address"] for r in invoices) == [ADMIN, TOOLS]

    from channels.gmail.store import get_user_mailbox
    from security.crypto import TokenCipher

    db_session.expire_all()
    account = get_user_mailbox(db_session, ALICE, TOOLS)
    assert TokenCipher().decrypt(account.refresh_token_encrypted) == second_token


def test_refresh_failure_marks_only_that_mailbox(auth_client, google, db_session):
    from channels.base import ReauthRequired
    from channels.gmail.store import get_user_mailbox, mailbox_credentials

    connect(auth_client, google, TOOLS)
    connect(auth_client, google, ADMIN)
    google.fail_refresh_for(google.refresh_token_for(TOOLS))

    db_session.expire_all()
    with pytest.raises(ReauthRequired):
        mailbox_credentials(db_session, get_user_mailbox(db_session, ALICE, TOOLS))
    creds = mailbox_credentials(db_session, get_user_mailbox(db_session, ALICE, ADMIN))
    assert creds.token and creds.token.startswith("test-access-")

    status = {r["address"]: r["status"] for r in _list(auth_client)}
    assert status[TOOLS] == "needs_reconnect"
    assert status[ADMIN] == "connected"
    assert status["alice@example.com"] == "connected"

    # Reconnecting restores it.
    connect(auth_client, google, TOOLS)
    assert {r["address"]: r["status"] for r in _list(auth_client)}[TOOLS] == "connected"


def test_second_person_in_same_tenant_sees_none(auth_client, google, db_session):
    connect(auth_client, google, TOOLS)
    connect(auth_client, google, ADMIN)

    from db import models

    db_session.add(models.User(id="test-user-bob", email="bob@example.com"))
    db_session.commit()
    _login(auth_client, "test-user-bob")
    assert _list(auth_client) == []

    # Bob may connect the same address — he holds his own row and token.
    connect(auth_client, google, TOOLS)
    bob_rows = _list(auth_client)
    assert [r["address"] for r in bob_rows] == [TOOLS]
    _login(auth_client, ALICE)
    assert len(_list(auth_client)) == 3


def test_pre_migration_user_keeps_primary_and_triage_path(api_client, google, db_session):
    """A Phase-1 row (no purpose written) is the primary and still drives triage."""
    from db import models
    from security.crypto import TokenCipher

    seed_user(db_session)  # GmailAccount without purpose/scopes, like pre-0003 rows
    account = db_session.get(models.GmailAccount, f"test-gma-{ALICE}")
    account.refresh_token_encrypted = TokenCipher().encrypt("test-legacy-refresh")
    db_session.commit()
    _login(api_client, ALICE)

    connect(api_client, google, TOOLS)
    # Asking for another primary never steals the triage role.
    connect(api_client, google, ADMIN, purpose="primary")

    rows = _list(api_client)
    assert [(r["address"], r["purpose"]) for r in rows][0] == ("alice@example.com", "primary")
    assert {r["address"]: r["purpose"] for r in rows}[ADMIN] == "invoices"

    from channels.gmail.store import SqlConnectionStore, adapter_for_user

    store = SqlConnectionStore()
    assert store.connection_for(ALICE)["google_email"] == "alice@example.com"
    assert store.load_refresh_token(user_id=ALICE) == "test-legacy-refresh"
    adapter = adapter_for_user(user_id=ALICE)
    assert adapter is not None

    me = envelope_ok(api_client.get("/api/me"))
    assert me["gmail"]["email"] == "alice@example.com"
    assert me["gmail"]["status"] == "connected"


# --- state handling --------------------------------------------------------


def test_state_is_single_use(auth_client, google):
    url = _start(auth_client)
    code, state = google.consent(url, email=TOOLS)
    assert _callback(auth_client, code, state).headers["location"] == "/#mailboxes"

    # Replay with the same (still signed) cookie value and state.
    from api.mailboxes import STATE_COOKIE

    url2 = _start(auth_client)
    cookie_value = auth_client.cookies.get(STATE_COOKIE)
    code2, state2 = google.consent(url2, email=ADMIN)
    assert _callback(auth_client, code2, state2).headers["location"] == "/#mailboxes"
    auth_client.cookies.set(STATE_COOKIE, cookie_value, domain="testserver.local", path="/api/mailboxes")
    code3, _ = google.consent(url2, email="other@example.com")
    replay = _callback(auth_client, code3, state2)
    assert replay.headers["location"] == "/?mailbox_error=oauth_failed#mailboxes"
    assert "other@example.com" not in {r["address"] for r in _list(auth_client)}


def test_expired_state_rejected(auth_client, google, monkeypatch):
    import time as time_module

    url = _start(auth_client)
    code, state = google.consent(url, email=TOOLS)
    real_time = time_module.time
    monkeypatch.setattr(time_module, "time", lambda: real_time() + 11 * 60)
    response = _callback(auth_client, code, state)
    monkeypatch.setattr(time_module, "time", real_time)
    assert response.headers["location"] == "/?mailbox_error=oauth_failed#mailboxes"
    assert ("POST", "/token") not in google.requests_seen
    assert TOOLS not in {r["address"] for r in _list(auth_client)}


def test_state_bound_to_session_user(auth_client, google, db_session):
    from db import models

    url = _start(auth_client)
    code, state = google.consent(url, email=TOOLS)
    db_session.add(models.User(id="test-user-bob", email="bob@example.com"))
    db_session.commit()
    from api.mailboxes import STATE_COOKIE

    state_cookie = auth_client.cookies.get(STATE_COOKIE)
    _login(auth_client, "test-user-bob")
    auth_client.cookies.set(STATE_COOKIE, state_cookie, domain="testserver.local", path="/api/mailboxes")
    response = _callback(auth_client, code, state)
    assert response.headers["location"] == "/?mailbox_error=oauth_failed#mailboxes"
    assert _list(auth_client) == []


def test_tampered_state_rejected(auth_client, google):
    url = _start(auth_client)
    code, _ = google.consent(url, email=TOOLS)
    response = _callback(auth_client, code, "not-the-state")
    assert response.headers["location"] == "/?mailbox_error=oauth_failed#mailboxes"
    assert ("POST", "/token") not in google.requests_seen


# --- callback failures -----------------------------------------------------


def test_no_email_from_google(auth_client, google):
    response = connect(auth_client, google, None)
    assert response.headers["location"] == "/?mailbox_error=mailbox_email_missing#mailboxes"
    assert len(_list(auth_client)) == 1  # only the seeded primary
    assert len(google.revoked) == 1  # the orphan grant is handed back


def test_exchange_failure_redirects_oauth_failed(auth_client, google):
    google.fail_exchange = True
    response = connect(auth_client, google, TOOLS)
    assert response.headers["location"] == "/?mailbox_error=oauth_failed#mailboxes"
    assert len(_list(auth_client)) == 1


def test_declined_consent_redirects_oauth_failed(auth_client, google):
    url = _start(auth_client)
    state = parse_qs(urlparse(url).query)["state"][0]
    response = auth_client.get(
        "/api/mailboxes/oauth/callback",
        params={"error": "access_denied", "state": state},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/?mailbox_error=oauth_failed#mailboxes"


def test_unknown_purpose_is_400(auth_client, google):
    for purpose in ("", "spam", "PRIMARY"):
        response = auth_client.get(
            "/api/mailboxes/connect", params={"purpose": purpose}, follow_redirects=False
        )
        assert response.status_code == 400
        envelope_error(response, "validation_error")


def test_signed_out_is_401_envelope(api_client, google):
    for method, path in (
        ("GET", "/api/mailboxes"),
        ("GET", "/api/mailboxes/connect?purpose=invoices"),
        ("POST", "/api/mailboxes/some-id/disconnect"),
    ):
        response = api_client.request(method, path, follow_redirects=False)
        assert response.status_code == 401, path
        envelope_error(response, "signed_out")


def test_callback_signed_out_redirects_oauth_failed(auth_client, google):
    url = _start(auth_client)
    code, state = google.consent(url, email=TOOLS)
    from api.session import COOKIE_NAME

    auth_client.cookies.delete(COOKIE_NAME, domain="testserver.local")
    response = _callback(auth_client, code, state)
    assert response.headers["location"] == "/?mailbox_error=oauth_failed#mailboxes"


# --- disconnect ------------------------------------------------------------


def _id_of(client, address):
    return next(r["id"] for r in _list(client) if r["address"] == address)


def test_disconnect_revokes_and_deletes(auth_client, google, db_session):
    from db import models

    connect(auth_client, google, TOOLS)
    token = google.refresh_token_for(TOOLS)
    run = models.InvoiceFindRun(
        user_id=ALICE, month="2026-11", window_from=datetime(2026, 11, 1),
        window_to=datetime(2026, 12, 1), caller="dashboard",
    )
    db_session.add(run)
    db_session.flush()
    db_session.add(models.InvoiceCandidate(
        user_id=ALICE, find_run_id=run.id, mailbox=TOOLS, message_id="test-msg-1",
    ))
    db_session.commit()

    data = envelope_ok(auth_client.post(f"/api/mailboxes/{_id_of(auth_client, TOOLS)}/disconnect"))
    assert data["disconnected"] is True and data["revoked"] is True
    assert google.revoked == [token]
    assert TOOLS not in {r["address"] for r in _list(auth_client)}
    db_session.expire_all()
    assert db_session.query(models.InvoiceCandidate).filter_by(user_id=ALICE).count() == 0


def test_disconnect_deletes_even_when_revoke_fails(auth_client, google):
    connect(auth_client, google, TOOLS)
    google.revoke_fails = True
    data = envelope_ok(auth_client.post(f"/api/mailboxes/{_id_of(auth_client, TOOLS)}/disconnect"))
    assert data["revoked"] is False
    assert TOOLS not in {r["address"] for r in _list(auth_client)}


def test_disconnect_primary_while_run_active_is_409(auth_client, google, db_session):
    from db import models

    connect(auth_client, google, TOOLS)
    db_session.add(models.Run(id="test-run-1", user_id=ALICE, status="running"))
    db_session.commit()

    primary_id = _id_of(auth_client, "alice@example.com")
    response = auth_client.post(f"/api/mailboxes/{primary_id}/disconnect")
    assert response.status_code == 409
    envelope_error(response, "primary_in_use")
    assert "alice@example.com" in {r["address"] for r in _list(auth_client)}

    # An invoices mailbox is not blocked by the triage run.
    envelope_ok(auth_client.post(f"/api/mailboxes/{_id_of(auth_client, TOOLS)}/disconnect"))

    run = db_session.get(models.Run, "test-run-1")
    run.status = "completed"
    db_session.commit()
    envelope_ok(auth_client.post(f"/api/mailboxes/{primary_id}/disconnect"))
    assert _list(auth_client) == []


def test_disconnect_other_users_mailbox_is_404(auth_client, google, db_session):
    from db import models

    connect(auth_client, google, TOOLS)
    alice_tools = _id_of(auth_client, TOOLS)
    db_session.add(models.User(id="test-user-bob", email="bob@example.com"))
    db_session.commit()
    _login(auth_client, "test-user-bob")
    response = auth_client.post(f"/api/mailboxes/{alice_tools}/disconnect")
    assert response.status_code == 404
    envelope_error(response, "not_found")
    assert google.revoked == []
    _login(auth_client, ALICE)
    assert TOOLS in {r["address"] for r in _list(auth_client)}


def test_connect_without_google_config_is_422(auth_client, monkeypatch):
    import config.settings as m

    monkeypatch.setenv("INBOX0_GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("INBOX0_GOOGLE_CLIENT_SECRET", "")
    m.reset_settings()
    response = auth_client.get(
        "/api/mailboxes/connect", params={"purpose": "invoices"}, follow_redirects=False
    )
    assert response.status_code == 422
    envelope_error(response, "validation_error")


# --- granted scopes (granular consent) -------------------------------------

MODIFY = "https://www.googleapis.com/auth/gmail.modify"
READONLY = "https://www.googleapis.com/auth/gmail.readonly"
PRIMARY_ADDR = "alice@example.com"


def _decrypted(db_session, address):
    from channels.gmail.store import get_user_mailbox
    from security.crypto import TokenCipher

    db_session.expire_all()
    account = get_user_mailbox(db_session, ALICE, address)
    return None if account is None else TokenCipher().decrypt(account.refresh_token_encrypted)


def test_granular_consent_without_gmail_scope_is_oauth_failed(auth_client, google, db_session):
    url = _start(auth_client, "invoices")
    code, state = google.consent(url, email=TOOLS, granted=["openid", "email"])
    response = _callback(auth_client, code, state)
    assert response.headers["location"] == "/?mailbox_error=oauth_failed#mailboxes"
    assert len(google.revoked) == 1  # the useless grant is handed back
    assert TOOLS not in {r["address"] for r in _list(auth_client)}
    assert _decrypted(db_session, TOOLS) is None


def test_primary_request_without_modify_is_oauth_failed(auth_client, google, db_session):
    url = _start(auth_client, "primary")
    code, state = google.consent(url, email=ADMIN, granted=["openid", "email", READONLY])
    response = _callback(auth_client, code, state)
    assert response.headers["location"] == "/?mailbox_error=oauth_failed#mailboxes"
    assert len(google.revoked) == 1
    assert ADMIN not in {r["address"] for r in _list(auth_client)}


def test_invoices_grant_may_carry_modify(auth_client, google, db_session):
    url = _start(auth_client, "invoices")
    code, state = google.consent(url, email=TOOLS, granted=["openid", "email", MODIFY])
    assert _callback(auth_client, code, state).headers["location"] == "/#mailboxes"
    assert {r["address"]: r["purpose"] for r in _list(auth_client)}[TOOLS] == "invoices"


def test_missing_scope_field_is_oauth_failed(auth_client, google, db_session):
    google.omit_scope = True
    response = connect(auth_client, google, TOOLS)
    assert response.headers["location"] == "/?mailbox_error=oauth_failed#mailboxes"
    assert len(google.revoked) == 1
    assert TOOLS not in {r["address"] for r in _list(auth_client)}


def test_connect_hinting_the_primary_asks_for_primary_scopes(auth_client, google):
    url = _start(auth_client, "invoices", login_hint=PRIMARY_ADDR.upper())
    assert parse_qs(urlparse(url).query)["scope"] == [f"openid email {MODIFY}"]


def test_primary_reconnected_via_invoices_flow_keeps_its_modify_token(auth_client, google, db_session):
    # A real primary grant first (gmail.modify).
    connect(auth_client, google, PRIMARY_ADDR, purpose="primary")
    primary_token = google.refresh_token_for(PRIMARY_ADDR)
    assert _decrypted(db_session, PRIMARY_ADDR) == primary_token

    # Then the person picks the primary address at Google in an invoices (readonly) flow.
    url = _start(auth_client, "invoices")
    code, state = google.consent(url, email=PRIMARY_ADDR)
    response = _callback(auth_client, code, state)
    assert response.headers["location"] == "/#mailboxes"  # the mailbox already serves invoices
    assert _decrypted(db_session, PRIMARY_ADDR) == primary_token  # gmail.modify token kept
    assert len(google.revoked) == 1 and google.revoked[0] != primary_token  # the readonly grant is revoked

    from channels.gmail.store import get_user_mailbox

    account = get_user_mailbox(db_session, ALICE, PRIMARY_ADDR)
    assert account.purpose == "primary" and MODIFY in account.scopes.split()
    assert account.status == "connected"


def test_store_never_replaces_a_primary_token_with_a_readonly_grant(db_session, seeded_user):
    from channels.gmail import store
    from security.crypto import TokenCipher

    account = store.get_user_mailbox(db_session, ALICE, PRIMARY_ADDR)
    before = "test-modify-refresh"
    account.refresh_token_encrypted = TokenCipher().encrypt(before)
    account.scopes = f"openid email {MODIFY}"
    db_session.commit()
    store.upsert_mailbox(db_session, user_id=ALICE, address=PRIMARY_ADDR, refresh_token="test-readonly-refresh",
                         purpose="invoices", scopes=f"openid email {READONLY}")
    db_session.commit()
    assert _decrypted(db_session, PRIMARY_ADDR) == before
