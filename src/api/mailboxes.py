"""`/api/mailboxes*` routes (spec/capabilities/multi-mailbox.md, spec/api.md Phase 4).

======  ==================================  ===========================================
GET     /api/mailboxes                      the signed-in person's mailboxes
GET     /api/mailboxes/connect              302 → Google consent for one mailbox
GET     /api/mailboxes/oauth/callback       exchange code, upsert mailbox, 302 /#mailboxes
POST    /api/mailboxes/{id}/disconnect      revoke at Google (best effort) + delete row
======  ==================================  ===========================================

OAuth ``state`` is single-use, valid 10 minutes, and bound to the session user:
the state, the PKCE verifier, the purpose and the user id travel in the signed,
httponly ``zi_mailbox_oauth`` cookie; a consumed state is remembered in-process
until it would have expired anyway, so replaying a callback URL is refused.

Callback outcomes are redirects to RELATIVE paths (so the Next proxy at
``public_url`` keeps the user on the same origin):

* success → ``/#mailboxes``
* no email from Google → ``/?mailbox_error=mailbox_email_missing#mailboxes``
* anything else (bad/used/expired state, declined consent, exchange failure,
  a grant WITHOUT the purpose's Gmail scope — granular consent, or a token
  response with no ``scope`` at all) → ``/?mailbox_error=oauth_failed#mailboxes``
  (the useless grant is revoked; no row is written)

Granted scopes, not requested ones, decide. A primary mailbox's gmail.modify
token is never replaced by a narrower grant: ``connect`` upgrades a request whose
``login_hint`` names the existing primary to primary scopes, and if the person
still picks the primary address in an invoices flow, the new read-only grant is
revoked and the primary keeps its token (redirect ``/#mailboxes`` — that mailbox
already serves invoices). A ``primary`` request while ANOTHER mailbox is primary
is stored as ``invoices`` (one primary per user; see ``upsert_mailbox``).

Google is reached only through :func:`get_mailbox_oauth`; tests override that
dependency with a client whose HTTP session is the fake Google server.
"""

from __future__ import annotations

import secrets
import threading
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.orm import Session

from api._common import NOT_FOUND, VALIDATION_ERROR, error_body, iso, ok
from api.session import cookie_secure, optional_user_id, require_user_id
from channels.gmail import store as mailbox_store
from channels.gmail.oauth import (
    GMAIL_MODIFY_SCOPE,
    MAILBOX_SCOPES,
    MailboxOAuthClient,
    mailbox_scopes,
    gmail_read_only,
    OAuthConfigError,
    OAuthExchangeError,
    grant_serves,
    pkce_pair,
)
from db.session import get_session
from observability.logging import get_logger

router = APIRouter(tags=["mailboxes"])
_log = get_logger("api.mailboxes")

STATE_COOKIE = "zi_mailbox_oauth"
STATE_COOKIE_PATH = "/api/mailboxes"
STATE_SALT = "zi-mailbox-oauth-state"
STATE_MAX_AGE = 60 * 10

PRIMARY_IN_USE = "primary_in_use"
MAILBOX_EMAIL_MISSING = "mailbox_email_missing"
OAUTH_FAILED = "oauth_failed"

SUCCESS_REDIRECT = "/#mailboxes"


def _error_redirect(code: str) -> RedirectResponse:
    response = RedirectResponse(f"/?mailbox_error={code}#mailboxes", status_code=302)
    response.delete_cookie(STATE_COOKIE, path=STATE_COOKIE_PATH)
    return response


# --- single-use state ledger ------------------------------------------


class _UsedStates:
    """States already consumed in this process, kept until they would expire."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._used: dict[str, float] = {}

    def consume(self, state: str) -> bool:
        """Mark ``state`` used. False when it was already used."""
        now = time.monotonic()
        with self._lock:
            for key in [k for k, exp in self._used.items() if exp <= now]:
                del self._used[key]
            if state in self._used:
                return False
            self._used[state] = now + STATE_MAX_AGE + 60
            return True

    def clear(self) -> None:
        with self._lock:
            self._used.clear()


USED_STATES = _UsedStates()


def _serializer() -> URLSafeTimedSerializer:
    from config.settings import require_secret_key

    return URLSafeTimedSerializer(require_secret_key(), salt=STATE_SALT)


def _read_state_cookie(request: Request) -> dict | None:
    signed = request.cookies.get(STATE_COOKIE)
    if not signed:
        return None
    try:
        payload = _serializer().loads(signed, max_age=STATE_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    return payload if isinstance(payload, dict) else None


# --- dependencies ------------------------------------------------------


def get_mailbox_oauth() -> MailboxOAuthClient:
    """THE Google seam for this router (tests override it with the fake)."""
    return MailboxOAuthClient.from_settings()


# --- serializers -------------------------------------------------------


def _mailbox_json(account) -> dict:
    return {
        "id": account.id,
        "address": account.google_email,
        "purpose": account.purpose,
        "status": account.status,
        "connected_at": iso(account.connected_at),
        "last_used_at": iso(account.last_used_at),
    }


# --- routes ------------------------------------------------------------


@router.get("/api/mailboxes")
def list_mailboxes(
    user_id: str = Depends(require_user_id),
    db: Session = Depends(get_session),
) -> dict:
    return ok([_mailbox_json(a) for a in mailbox_store.list_user_mailboxes(db, user_id)])


@router.get("/api/mailboxes/connect")
def connect_mailbox(
    request: Request,
    purpose: str = "",
    login_hint: str = "",
    user_id: str = Depends(require_user_id),
    db: Session = Depends(get_session),
):
    if purpose not in MAILBOX_SCOPES:
        return JSONResponse(
            status_code=400,
            content=error_body(
                VALIDATION_ERROR,
                "purpose must be 'invoices' or 'primary'.",
            ),
        )
    try:
        client = get_mailbox_oauth_for(request)
    except OAuthConfigError as exc:
        return JSONResponse(status_code=422, content=error_body(VALIDATION_ERROR, str(exc)))

    hint = login_hint.strip()[:320]
    if purpose != mailbox_store.PURPOSE_PRIMARY and hint:
        hinted = mailbox_store.get_user_mailbox(db, user_id, hint)
        if hinted is not None and hinted.purpose == mailbox_store.PURPOSE_PRIMARY:
            # Reconnecting the primary must keep gmail.modify (triage), never narrow it.
            purpose = mailbox_store.PURPOSE_PRIMARY

    state = secrets.token_urlsafe(32)
    verifier, challenge = pkce_pair()
    url = client.authorization_url(
        purpose=purpose,
        state=state,
        code_challenge=challenge,
        login_hint=hint,
    )
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(
        STATE_COOKIE,
        _serializer().dumps(
            {"state": state, "uid": user_id, "purpose": purpose, "verifier": verifier}
        ),
        max_age=STATE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=cookie_secure(request),
        path=STATE_COOKIE_PATH,
    )
    return response


def get_mailbox_oauth_for(request: Request) -> MailboxOAuthClient:
    """Resolve :func:`get_mailbox_oauth`, honouring ``app.dependency_overrides``.

    ``connect`` must turn a config error into a clean 422 rather than a 500, so
    it resolves the seam itself instead of declaring it as a dependency.
    """
    override = request.app.dependency_overrides.get(get_mailbox_oauth)
    return (override or get_mailbox_oauth)()


@router.get("/api/mailboxes/oauth/callback")
def mailbox_oauth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_session),
):
    payload = _read_state_cookie(request)
    user_id = optional_user_id(request)

    # Validate the state FIRST: a declined consent or a forged callback both end here.
    if (
        payload is None
        or not state
        or not secrets.compare_digest(str(payload.get("state", "")), state)
    ):
        _log.info("mailbox_oauth_state_rejected", reason="mismatch_or_expired")
        return _error_redirect(OAUTH_FAILED)
    if not user_id or payload.get("uid") != user_id:
        _log.info("mailbox_oauth_state_rejected", reason="session_mismatch")
        return _error_redirect(OAUTH_FAILED)
    if not USED_STATES.consume(state):
        _log.info("mailbox_oauth_state_rejected", reason="reused")
        return _error_redirect(OAUTH_FAILED)
    if error or not code:
        _log.info("mailbox_oauth_declined", error=(error or "missing_code")[:64])
        return _error_redirect(OAUTH_FAILED)

    purpose = str(payload.get("purpose") or "")
    if purpose not in MAILBOX_SCOPES:
        return _error_redirect(OAUTH_FAILED)

    try:
        client = get_mailbox_oauth_for(request)
        tokens = client.exchange_code(
            code=code,
            code_verifier=str(payload.get("verifier") or ""),
            requested_scopes=mailbox_scopes(purpose),
        )
    except (OAuthConfigError, OAuthExchangeError):
        return _error_redirect(OAUTH_FAILED)

    if not grant_serves(purpose, tokens.scopes):
        # Granular consent without Gmail access (or no ``scope`` to verify): useless grant.
        client.revoke(tokens.refresh_token)
        _log.info("mailbox_oauth_scope_missing", purpose=purpose)
        return _error_redirect(OAUTH_FAILED)

    if not tokens.email:
        # The grant is useless without knowing which mailbox it is: give it back.
        client.revoke(tokens.refresh_token)
        return _error_redirect(MAILBOX_EMAIL_MISSING)

    existing = mailbox_store.get_user_mailbox(db, user_id, tokens.email)
    if (
        existing is not None
        and existing.purpose == mailbox_store.PURPOSE_PRIMARY
        and GMAIL_MODIFY_SCOPE not in tokens.scopes
        and not gmail_read_only()  # read-only mode: the narrower grant is the point
    ):
        # The person picked their primary address in an invoices flow: keep the
        # gmail.modify token (triage needs it) and hand the narrower grant back.
        client.revoke(tokens.refresh_token)
        _log.info("mailbox_primary_kept", reason="narrower_grant")
        response = RedirectResponse(SUCCESS_REDIRECT, status_code=302)
        response.delete_cookie(STATE_COOKIE, path=STATE_COOKIE_PATH)
        return response

    mailbox_store.upsert_mailbox(
        db,
        user_id=user_id,
        address=tokens.email,
        refresh_token=tokens.refresh_token,
        purpose=purpose,
        scopes=" ".join(tokens.scopes),
    )
    db.commit()
    _log.info("mailbox_connected", purpose=purpose)

    response = RedirectResponse(SUCCESS_REDIRECT, status_code=302)
    response.delete_cookie(STATE_COOKIE, path=STATE_COOKIE_PATH)
    return response


@router.post("/api/mailboxes/{mailbox_id}/disconnect")
def disconnect_mailbox(
    request: Request,
    mailbox_id: str,
    user_id: str = Depends(require_user_id),
    db: Session = Depends(get_session),
):
    from db.models import Run
    from security.crypto import TokenCipher

    account = mailbox_store.get_user_mailbox_by_id(db, user_id, mailbox_id)
    if account is None:
        return JSONResponse(status_code=404, content=error_body(NOT_FOUND, "Mailbox not found."))

    if account.purpose == mailbox_store.PURPOSE_PRIMARY:
        running = (
            db.query(Run.id)
            .filter(Run.user_id == user_id, Run.status == "running")
            .first()
        )
        if running is not None:
            return JSONResponse(
                status_code=409,
                content=error_body(
                    PRIMARY_IN_USE,
                    "A cleanup run is using this mailbox — wait for it to finish, then disconnect.",
                ),
            )

    try:
        refresh_token = TokenCipher().decrypt(account.refresh_token_encrypted)
    except Exception:  # noqa: BLE001 — an unreadable token is still deleted
        refresh_token = ""

    address = account.google_email
    mailbox_store.delete_mailbox(db, account)
    db.commit()

    revoked = False
    if refresh_token:
        try:
            revoked = get_mailbox_oauth_for(request).revoke(refresh_token)
        except Exception:  # noqa: BLE001 — revoke is best effort; the row is gone
            revoked = False
    return ok({"id": mailbox_id, "address": address, "disconnected": True, "revoked": revoked})
