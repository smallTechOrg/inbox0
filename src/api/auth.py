"""Session end + Gmail disconnect (spec/api.md › Auth & Account).

======  ==========================  ==================================================
POST    /api/auth/logout            clear the session cookie
POST    /api/gmail/disconnect       delete the token row (best-effort revoke at Google)
======  ==========================  ==================================================

Sign-in is ONLY through Zer0 (``zer0.login``, ``/auth/zer0/*``; smallTech agent standard § Sign-in). The old
"Sign in with Google" routes (``/auth/google/login``, ``/auth/google/callback``) are gone and answer 404.
Connecting a Gmail mailbox is a separate, signed-in-only Google consent (``api.mailboxes``,
``/api/mailboxes/oauth/*``) — a data-source connection, never a sign-in.

* Any Google token failure surfaces as the structured ``gmail_reconnect`` error
  (``"Reconnect Gmail to continue."``) — never a traceback.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from api._common import (
    GMAIL_RECONNECT,
    GMAIL_RECONNECT_MESSAGE,
    error_body,
    ok,
)
from api.session import COOKIE_NAME, require_user_id
from channels.gmail.oauth import revoke_refresh_token
from channels.gmail.store import SqlConnectionStore

__all__ = [
    "router",
    "GMAIL_RECONNECT",
    "gmail_reconnect_response",
    "mark_needs_reconnect",
    "get_connection_store",
    "SESSION_COOKIE",
]

router = APIRouter(tags=["auth"])

SESSION_COOKIE = COOKIE_NAME
#: The retired Google sign-in's state cookie; logout still clears a leftover one.
STATE_COOKIE = "zi_oauth_state"

def gmail_reconnect_response(user_id: str | None = None) -> JSONResponse:
    """The structured ``gmail_reconnect`` error every surface returns on a
    revoked/expired Google token. Also flips the stored connection to
    ``needs_reconnect`` so the dashboard banner is consistent app-wide.
    """
    if user_id:
        mark_needs_reconnect(user_id)
    return JSONResponse(
        status_code=409,
        content=error_body(GMAIL_RECONNECT, GMAIL_RECONNECT_MESSAGE),
    )


def mark_needs_reconnect(user_id: str) -> bool:
    """Flip the user's Gmail connection to ``needs_reconnect``. Never raises."""
    try:
        return SqlConnectionStore().mark_needs_reconnect(user_id)
    except Exception:  # noqa: BLE001 — the error response must still go out
        return False


# --- dependencies ------------------------------------------------------


def get_connection_store() -> SqlConnectionStore:
    return SqlConnectionStore()


# --- routes ------------------------------------------------------------


@router.post("/api/auth/logout")
def logout(request: Request):
    """Clear the session cookie (spec/api.md: POST /api/auth/logout)."""
    response = JSONResponse(ok({"logged_out": True}))
    response.delete_cookie(COOKIE_NAME, path="/")
    response.delete_cookie(STATE_COOKIE, path="/")
    return response


@router.post("/api/gmail/disconnect")
def gmail_disconnect(
    user_id: str = Depends(require_user_id),
    store: SqlConnectionStore = Depends(get_connection_store),
):
    """Delete the token row. Best-effort revocation at Google; local delete always."""
    plaintext = store.disconnect(user_id)
    if plaintext:
        revoke_refresh_token(plaintext)  # never raises; local row already gone
    return ok({"disconnected": plaintext is not None})
