"""Auth routes: me, logout, Gmail disconnect — and the retired Google sign-in answering 404.

Contract under test: spec/api.md Auth & Account. Sign-in is Zer0's only (tests/integration/zer0); here a signed-in
person is a real user + encrypted connection row + a real session cookie, against the isolated tmp_path database.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import api.auth as auth
import api.session as session_mod
from api._common import error_body


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv("INBOX0_SECRET_KEY", "unit-test-secret-key")


@pytest.fixture
def app(_isolated_db):
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(session_mod.router)

    @app.exception_handler(HTTPException)
    async def _render(request, exc):  # spec/api.md envelope for raised errors
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": str(exc.detail)}
        return JSONResponse(status_code=exc.status_code, content=error_body(detail["code"], detail["message"]))

    return app


@pytest.fixture
def client(app):
    return TestClient(app, follow_redirects=False)


def _sign_in(client, email="alice@example.com", name="Alice", refresh="refresh-token-alice") -> str:
    """A signed-in person with a connected Gmail (as Zer0 sign-in + mailbox connect leave them); returns the
    session cookie value. Sign-in itself is Zer0's (tests/integration/zer0)."""
    from api.session import issue_session_cookie
    from channels.gmail.store import SqlConnectionStore
    from security.crypto import TokenCipher

    user_id, _ = SqlConnectionStore().upsert_user_and_connection(
        email=email, name=name, picture_url="", refresh_token_encrypted=TokenCipher().encrypt(refresh)
    )
    return issue_session_cookie(user_id)


# --- the retired Google sign-in ---------------------------------------------


@pytest.mark.parametrize("path", ["/auth/google/login", "/auth/google/callback?code=x&state=y"])
def test_google_sign_in_routes_are_gone(client, path):
    assert client.get(path).status_code == 404


# --- session + connection lifecycle -----------------------------------------


def test_session_cookie_authenticates_me_and_never_leaks_the_token(client):
    client.cookies.set("zi_session", _sign_in(client))
    me = client.get("/api/me").json()
    assert me["ok"] is True
    assert me["data"]["user"]["email"] == "alice@example.com"
    assert me["data"]["gmail"]["status"] == "connected"
    assert "refresh" not in str(me).lower()


def test_reconnect_state_and_disconnect_lifecycle(app, client, monkeypatch):
    client.cookies.set("zi_session", _sign_in(client))

    from channels.gmail.store import SqlConnectionStore
    from db.models import User
    from db.session import create_db_session

    with create_db_session() as db:
        user_id = db.query(User.id).filter(User.email == "alice@example.com").scalar()

    # a token failure anywhere flips the surface to needs_reconnect
    assert auth.mark_needs_reconnect(user_id) is True
    assert client.get("/api/me").json()["data"]["gmail"]["status"] == "needs_reconnect"

    # disconnect deletes the row; revocation at Google is best-effort (no network)
    revoked: list[str] = []
    monkeypatch.setattr(auth, "revoke_refresh_token", lambda tok: revoked.append(tok) or True)
    body = client.post("/api/gmail/disconnect").json()
    assert body == {"ok": True, "data": {"disconnected": True}}
    assert revoked == ["refresh-token-alice"]
    assert SqlConnectionStore().connection_for(user_id) is None
    assert client.get("/api/me").json()["data"]["gmail"]["status"] == "none"


def test_logout_clears_the_session_cookie(client):
    client.cookies.set("zi_session", _sign_in(client))

    out = client.post("/api/auth/logout")
    assert out.json()["ok"] is True
    # the cookie is expired on the client
    assert 'zi_session=""' in out.headers.get("set-cookie", "")

    client.cookies.delete("zi_session")
    me = client.get("/api/me")
    assert me.status_code == 401
    assert me.json()["error"]["code"] == "signed_out"


# --- edge: multi-user isolation ---------------------------------------------


def test_two_users_never_see_each_others_connection(client):
    alice = _sign_in(client)
    bob = _sign_in(client, email="bob@example.com", name="Bob", refresh="refresh-token-bob")

    client.cookies.set("zi_session", alice)
    assert client.get("/api/me").json()["data"]["gmail"]["email"] == "alice@example.com"
    client.cookies.set("zi_session", bob)
    assert client.get("/api/me").json()["data"]["gmail"]["email"] == "bob@example.com"


# --- error paths ------------------------------------------------------------


def test_me_without_a_session_is_401_signed_out(client):
    response = client.get("/api/me")
    assert response.status_code == 401
    body = response.json()
    assert body["ok"] is False and body["error"]["code"] == "signed_out"
