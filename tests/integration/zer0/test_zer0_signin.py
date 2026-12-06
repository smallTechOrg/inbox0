"""Sign in via Zer0 (spec/capabilities/zer0-signin.md, zer0 identity contract B) end to end: the real app, the real
isolated DB, and a real local fake Zer0 issuer over HTTP (discovery, JWKS, token endpoint with client_secret_basic +
PKCE). Also the legacy Google sign-in switch and the ``/api/me`` additions."""

from __future__ import annotations

import time
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from tests.conftest import seed_user, session_cookie_for
from tests.fakes.fake_zer0 import CLIENT_ID, FakeZer0, code_challenge, configure_env
from zer0 import login as zer0_login

FAILED = "Sign-in failed — try again"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AGENT_SECRET_KEY", "zer0-integration-test-secret")
    monkeypatch.setenv("AGENT_PUBLIC_URL", "http://localhost:3000")
    monkeypatch.setenv("AGENT_GOOGLE_CLIENT_ID", "test-google-client.apps.googleusercontent.com")
    monkeypatch.setenv("AGENT_GOOGLE_CLIENT_SECRET", "test-google-secret")
    # Set (not delete): an unset var would fall through to a developer's .env.
    monkeypatch.setenv("AGENT_ZER0_ISSUER", "")
    monkeypatch.setenv("AGENT_ZER0_TENANT", "")
    monkeypatch.setenv("AGENT_LEGACY_LOGIN", "false")
    from config.settings import reset_settings

    reset_settings()
    zer0_login.reset_pending()
    yield
    zer0_login.reset_pending()


@pytest.fixture
def client(api_client, fake_zer0):
    return api_client


def start(client) -> str:
    r = client.get("/auth/zer0/login", follow_redirects=False)
    assert r.status_code == 302, r.text
    assert zer0_login.PENDING_COOKIE in r.headers.get("set-cookie", "")
    return r.headers["location"]


def query(location: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}


def callback_path(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


def sign_in(client, fake: FakeZer0, **person):
    callback = fake.authorize(start(client), **person)
    return client.get(callback_path(callback), follow_redirects=False)


def assert_failure_page(r, status: int):
    assert r.status_code == status, r.text
    assert r.headers["content-type"].startswith("text/html")
    assert FAILED in r.text
    assert "Traceback" not in r.text
    assert 'href="/auth/zer0/login"' in r.text


def users_by_email(db_session, email):
    from db.models import User

    db_session.expire_all()
    return db_session.execute(select(User).where(User.email == email)).scalars().all()


# ---------------------------------------------------------------------------- happy path
def test_login_redirects_to_zer0_with_state_nonce_pkce(client, fake_zer0):
    location = start(client)
    assert location.startswith(f"{fake_zer0.issuer}/authorize?")
    q = query(location)
    assert q["response_type"] == "code" and q["client_id"] == CLIENT_ID
    assert q["scope"] == "openid email profile"
    assert q["redirect_uri"] == "http://localhost:3000/auth/zer0/callback"
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
    assert q["state"] and q["nonce"] and q["state"] != q["nonce"]
    assert "tenant" not in q
    # The verifier never leaves the server.
    assert all(p.verifier not in location for p in zer0_login._PENDING.values())


def test_login_passes_tenant_when_configured(client, fake_zer0, monkeypatch):
    configure_env(monkeypatch, fake_zer0, AGENT_ZER0_TENANT="smalltech")
    assert query(start(client))["tenant"] == "smalltech"


def test_happy_path_creates_user_and_sets_session(client, fake_zer0, db_session):
    r = sign_in(client, fake_zer0, sub="u_priya", tenant="acme", email="priya@example.com", name="Priya Rao",
                roles=["editor"])
    assert r.status_code == 302, r.text
    assert r.headers["location"] == "/"
    assert "zi_session=" in r.headers.get("set-cookie", "")

    # The token endpoint saw client_secret_basic + the PKCE verifier.
    form = fake_zer0.token_requests[-1]["form"]
    assert fake_zer0.token_requests[-1]["authorization"].startswith("Basic ")
    assert form["grant_type"] == "authorization_code" and form["code_verifier"]

    [user] = users_by_email(db_session, "priya@example.com")
    assert (user.zer0_tenant, user.zer0_sub, user.name) == ("acme", "u_priya", "Priya Rao")
    from db.models import Category

    assert db_session.query(Category).filter(Category.user_id == user.id).count() >= 1

    me = client.get("/api/me")
    assert me.status_code == 200, me.text
    data = me.json()["data"]
    assert data["user"]["id"] == user.id and data["user"]["email"] == "priya@example.com"
    assert data["zer0"] == {"tenant": "acme", "sub": "u_priya", "roles": ["editor"]}
    assert data["mailboxes"] == [] and data["gmail"]["status"] == "none"


def test_returning_user_is_matched_by_sub_and_updated(client, fake_zer0, db_session):
    assert sign_in(client, fake_zer0, sub="u_p", email="p@example.com", name="Old").status_code == 302
    assert sign_in(client, fake_zer0, sub="u_p", email="p2@example.com", name="New Name").status_code == 302
    assert users_by_email(db_session, "p@example.com") == []
    [user] = users_by_email(db_session, "p2@example.com")
    assert user.name == "New Name" and user.zer0_sub == "u_p"


# ---------------------------------------------------------------------------- state / nonce / PKCE
def test_state_mismatch_is_refused(client, fake_zer0):
    callback = fake_zer0.authorize(start(client))
    parts = urlsplit(callback)
    q = query(callback)
    r = client.get(f"{parts.path}?code={q['code']}&state=forged-state", follow_redirects=False)
    assert_failure_page(r, 400)
    assert fake_zer0.token_requests == []


def test_callback_without_pending_cookie_is_refused(client, fake_zer0):
    callback = fake_zer0.authorize(start(client))
    client.cookies.clear()
    assert_failure_page(client.get(callback_path(callback), follow_redirects=False), 400)


def test_state_reuse_is_refused(client, fake_zer0):
    login = client.get("/auth/zer0/login", follow_redirects=False)
    pending_cookie = login.cookies[zer0_login.PENDING_COOKIE]
    callback = callback_path(fake_zer0.authorize(login.headers["location"]))
    assert client.get(callback, follow_redirects=False).status_code == 302
    # Replay the same callback with the same browser binding: the state is single use.
    client.cookies.set(zer0_login.PENDING_COOKIE, pending_cookie, domain="testserver.local")
    assert_failure_page(client.get(callback, follow_redirects=False), 400)
    assert len(fake_zer0.token_requests) == 1


def test_expired_pending_state_is_refused(client, fake_zer0, monkeypatch):
    callback = callback_path(fake_zer0.authorize(start(client)))
    real_time = time.time
    monkeypatch.setattr(zer0_login.time, "time", lambda: real_time() + zer0_login.PENDING_TTL_S + 1)
    assert_failure_page(client.get(callback, follow_redirects=False), 400)


def test_nonce_mismatch_is_refused(client, fake_zer0, db_session):
    q = query(start(client))
    code = fake_zer0.issue_code({"sub": "u_n", "email": "n@example.com"}, "another-nonce",
                                q["code_challenge"], q["redirect_uri"])
    r = client.get(f"/auth/zer0/callback?code={code}&state={q['state']}", follow_redirects=False)
    assert_failure_page(r, 400)
    assert "nonce" in r.text
    assert users_by_email(db_session, "n@example.com") == []


def test_pkce_mismatch_is_refused_by_token_endpoint(client, fake_zer0):
    q = query(start(client))
    code = fake_zer0.issue_code({"sub": "u_k"}, q["nonce"], code_challenge("not-the-real-verifier"),
                                q["redirect_uri"])
    r = client.get(f"/auth/zer0/callback?code={code}&state={q['state']}", follow_redirects=False)
    assert_failure_page(r, 502)
    assert "zi_session=" not in r.headers.get("set-cookie", "")


def test_code_exchange_failure_is_502_page(client, fake_zer0):
    fake_zer0.token_status = 500
    assert_failure_page(sign_in(client, fake_zer0), 502)


def test_zer0_down_at_callback_is_502_page(client, fake_zer0):
    callback = callback_path(fake_zer0.authorize(start(client)))
    from zer0.issuer import reset_issuer_cache

    fake_zer0.stop()
    reset_issuer_cache()
    assert_failure_page(client.get(callback, follow_redirects=False), 502)


def test_provider_error_access_denied_is_a_page(client, fake_zer0):
    state = query(start(client))["state"]
    r = client.get(f"/auth/zer0/callback?error=access_denied&state={state}", follow_redirects=False)
    assert_failure_page(r, 403)
    assert "access to inbox0" in r.text


# ---------------------------------------------------------------------------- bad ID tokens
@pytest.mark.parametrize(
    ("override", "needle"),
    [
        ({"aud": "sales0"}, "another agent"),
        ({"iss": "https://evil.example.com"}, "not issued by"),
        ({"iat": int(time.time()) - 1200, "exp": int(time.time()) - 700}, "expired"),
        ({"email_verified": False}, "verified"),
    ],
    ids=["wrong-aud", "wrong-iss", "expired", "unverified-email"],
)
def test_bad_id_token_is_refused_with_400_page(client, fake_zer0, db_session, override, needle):
    fake_zer0.id_token_overrides = override
    r = sign_in(client, fake_zer0, sub="u_bad", email="bad@example.com")
    assert_failure_page(r, 400)
    assert needle in r.text
    assert "zi_session=" not in r.headers.get("set-cookie", "")
    assert users_by_email(db_session, "bad@example.com") == []


# ---------------------------------------------------------------------------- linking pre-Zer0 users
def test_pre_zer0_user_with_same_email_is_linked_and_keeps_mailbox(client, fake_zer0, db_session):
    from db.models import GmailAccount, User

    user, categories = seed_user(db_session)  # test-user-alice / alice@example.com, connected mailbox
    r = sign_in(client, fake_zer0, sub="u_alice", tenant="acme", email="Alice@Example.com", name="Alice Z")
    assert r.status_code == 302, r.text

    db_session.expire_all()
    assert db_session.query(User).count() == 1
    linked = db_session.get(User, "test-user-alice")
    assert (linked.zer0_tenant, linked.zer0_sub) == ("acme", "u_alice")
    [account] = db_session.query(GmailAccount).filter(GmailAccount.user_id == "test-user-alice").all()
    assert account.id == "test-gma-test-user-alice" and account.status == "connected"

    data = client.get("/api/me").json()["data"]
    assert data["user"]["id"] == "test-user-alice"
    assert data["gmail"]["status"] == "connected"
    assert [m["address"] for m in data["mailboxes"]] == ["alice@example.com"]
    assert data["mailboxes"][0]["purpose"] == "primary"
    assert set(data["mailboxes"][0]) == {"id", "address", "purpose", "status", "connected_at", "last_used_at"}


def test_email_already_linked_to_another_zer0_account_is_refused(client, fake_zer0, db_session):
    from db.models import User

    db_session.add(User(id="test-user-bob", email="bob@example.com", zer0_tenant="acme", zer0_sub="u_bob"))
    db_session.commit()
    r = sign_in(client, fake_zer0, sub="u_other", email="bob@example.com")
    assert_failure_page(r, 409)
    db_session.expire_all()
    assert db_session.get(User, "test-user-bob").zer0_sub == "u_bob"


# ---------------------------------------------------------------------------- rollout switch
def test_zer0_off_login_is_404_and_google_login_works(api_client):
    r = api_client.get("/auth/zer0/login", follow_redirects=False)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "zer0_disabled"
    assert api_client.get("/auth/zer0/callback?code=x&state=y", follow_redirects=False).status_code == 404
    g = api_client.get("/auth/google/login", follow_redirects=False)
    assert g.status_code == 302 and "accounts.google.com" in g.headers["location"]


def test_zer0_on_legacy_off_google_login_is_404(client):
    assert client.get("/auth/google/login", follow_redirects=False).status_code == 404
    assert client.get("/auth/google/callback?code=x&state=y", follow_redirects=False).status_code == 404


def test_zer0_on_legacy_on_keeps_google_login(client, fake_zer0, monkeypatch):
    configure_env(monkeypatch, fake_zer0, AGENT_LEGACY_LOGIN="true")
    g = client.get("/auth/google/login", follow_redirects=False)
    assert g.status_code == 302 and "accounts.google.com" in g.headers["location"]
    assert start(client).startswith(fake_zer0.issuer)


# ---------------------------------------------------------------------------- /api/me for legacy sessions
def test_me_legacy_session_has_null_zer0_and_lists_mailboxes(api_client, db_session):
    from db.models import GmailAccount

    seed_user(db_session)
    db_session.add(GmailAccount(id="test-gma-inv", user_id="test-user-alice", google_email="bills@example.com",
                                refresh_token_encrypted="x", purpose="invoices", status="connected"))
    db_session.commit()
    name, value = session_cookie_for("test-user-alice")
    api_client.cookies.set(name, value, domain="testserver.local")
    data = api_client.get("/api/me").json()["data"]
    assert data["zer0"] is None
    assert data["gmail"]["status"] == "connected" and data["gmail"]["email"] == "alice@example.com"
    assert [(m["address"], m["purpose"]) for m in data["mailboxes"]] == [
        ("alice@example.com", "primary"), ("bills@example.com", "invoices")]


def test_me_without_primary_mailbox_reports_none(api_client, db_session):
    from db.models import GmailAccount, User

    db_session.add(User(id="test-user-carol", email="carol@example.com"))
    db_session.flush()  # parent first: Postgres enforces the user_id FK
    db_session.add(GmailAccount(id="test-gma-carol", user_id="test-user-carol", google_email="c-bills@example.com",
                                refresh_token_encrypted="x", purpose="invoices", status="connected"))
    db_session.commit()
    name, value = session_cookie_for("test-user-carol")
    api_client.cookies.set(name, value, domain="testserver.local")
    data = api_client.get("/api/me").json()["data"]
    assert data["gmail"]["status"] == "none"
    assert len(data["mailboxes"]) == 1
