"""Phase 5 (P15) hosted fix: every cookie inbox0 sets is ``Secure`` on an https deployment.

Hosted on Cloud Run the browser talks https to Next.js, which proxies to the backend over
plain http on 127.0.0.1 — so the backend's own request scheme is ``http``. ``Secure`` must
therefore follow ``AGENT_PUBLIC_URL`` (https) or ``X-Forwarded-Proto: https``, for the
session cookie, the legacy Google state cookie, the Zer0 pending cookie and the mailbox
state cookie alike.
"""

from __future__ import annotations

from urllib.parse import urlsplit

import pytest
from fastapi import Response
from fastapi.testclient import TestClient

from tests.fakes import fake_google_oauth
from tests.fakes.fake_zer0 import fake_zer0  # noqa: F401  (fixture)
from zer0 import login as zer0_login

HTTPS_PUBLIC = "https://inbox0.example.com"


def _set_cookie(response, name: str) -> str:
    """The ``Set-Cookie`` header line for ``name`` (fails if absent)."""
    headers = response.headers
    lines = (
        headers.get_list("set-cookie") if hasattr(headers, "get_list")
        else headers.getlist("set-cookie")
    )
    matching = [line for line in lines if line.startswith(f"{name}=")]
    assert matching, f"no Set-Cookie for {name}: {lines}"
    return matching[0]


def _is_secure(line: str) -> bool:
    return any(part.strip().lower() == "secure" for part in line.split(";"))


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AGENT_SECRET_KEY", "secure-cookie-test-secret")
    monkeypatch.setenv("AGENT_GOOGLE_CLIENT_ID", "test-google-client.apps.googleusercontent.com")
    monkeypatch.setenv("AGENT_GOOGLE_CLIENT_SECRET", "test-google-secret")
    monkeypatch.setenv("AGENT_GMAIL_FAKE_DIR", "")
    from config.settings import reset_settings

    reset_settings()
    zer0_login.reset_pending()
    yield
    zer0_login.reset_pending()


def _public(monkeypatch, url: str) -> None:
    from config.settings import reset_settings

    monkeypatch.setenv("AGENT_PUBLIC_URL", url)
    reset_settings()


@pytest.fixture
def zer0(fake_zer0):
    return fake_zer0


# ------------------------------------------------------------------ unit: the one helper
def test_session_cookie_secure_follows_https_public_url(monkeypatch):
    from api.session import COOKIE_NAME, set_session_cookie

    _public(monkeypatch, HTTPS_PUBLIC)
    response = Response()
    set_session_cookie(response, "test-user-alice", request=None)
    assert _is_secure(_set_cookie(response, COOKIE_NAME))

    _public(monkeypatch, "http://localhost:3000")
    response = Response()
    set_session_cookie(response, "test-user-alice", request=None)
    assert not _is_secure(_set_cookie(response, COOKIE_NAME))


# ------------------------------------------------------------------ Zer0 pending + session
def test_zer0_pending_cookie_is_secure_on_https_public_url(api_client, zer0, monkeypatch):
    _public(monkeypatch, HTTPS_PUBLIC)
    r = api_client.get("/auth/zer0/login", follow_redirects=False)
    assert r.status_code == 302
    line = _set_cookie(r, zer0_login.PENDING_COOKIE)
    assert _is_secure(line) and "httponly" in line.lower()


def test_zer0_pending_cookie_is_not_secure_on_plain_local_http(api_client, zer0, monkeypatch):
    _public(monkeypatch, "http://localhost:3000")
    r = api_client.get("/auth/zer0/login", follow_redirects=False)
    assert r.status_code == 302
    assert not _is_secure(_set_cookie(r, zer0_login.PENDING_COOKIE))


def test_x_forwarded_proto_https_makes_the_cookie_secure(api_client, zer0, monkeypatch):
    _public(monkeypatch, "http://localhost:3000")
    r = api_client.get(
        "/auth/zer0/login", follow_redirects=False, headers={"X-Forwarded-Proto": "https"}
    )
    assert _is_secure(_set_cookie(r, zer0_login.PENDING_COOKIE))


def test_full_zer0_sign_in_sets_a_secure_session_cookie(_isolated_db, zer0, monkeypatch):
    """Whole flow on https: pending cookie round-trips, the session cookie is Secure."""
    from api.app import app
    from api.session import COOKIE_NAME

    _public(monkeypatch, HTTPS_PUBLIC)
    with TestClient(app, base_url="https://testserver", raise_server_exceptions=False) as client:
        login = client.get("/auth/zer0/login", follow_redirects=False)
        callback = zer0.authorize(login.headers["location"], email="carol@example.com")
        parts = urlsplit(callback)
        done = client.get(f"{parts.path}?{parts.query}", follow_redirects=False)
    assert done.status_code == 302, done.text
    assert _is_secure(_set_cookie(done, COOKIE_NAME))


# ------------------------------------------------------------------ legacy Google state
def test_google_signin_state_cookie_is_secure_on_https_public_url(api_client, monkeypatch):
    from api import auth

    _public(monkeypatch, HTTPS_PUBLIC)
    r = api_client.get("/auth/google/login", follow_redirects=False)
    assert r.status_code == 302, r.text
    assert _is_secure(_set_cookie(r, auth.STATE_COOKIE))


# ------------------------------------------------------------------ mailbox connect state
def test_mailbox_state_cookie_is_secure_on_https_public_url(auth_client, monkeypatch):
    from api import mailboxes
    from api.app import app

    mailboxes.USED_STATES.clear()
    fake_google_oauth.install(monkeypatch, app)  # (sets an http public URL itself)
    _public(monkeypatch, HTTPS_PUBLIC)
    try:
        r = auth_client.get(
            "/api/mailboxes/connect", params={"purpose": "invoices"}, follow_redirects=False
        )
    finally:
        app.dependency_overrides.pop(mailboxes.get_mailbox_oauth, None)
        mailboxes.USED_STATES.clear()
    assert r.status_code == 302, r.text
    assert _is_secure(_set_cookie(r, mailboxes.STATE_COOKIE))
