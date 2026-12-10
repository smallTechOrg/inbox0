"""`/auth/zer0/*` — "Sign in with Google" via Zer0 (spec/capabilities/zer0-signin.md, zer0 identity contract B).

Mounted by ``api.app`` with NO prefix.

``GET /auth/zer0/login`` creates ``state``, ``nonce`` and a PKCE (S256) verifier, keeps them SERVER-SIDE (in-process,
single use, 10 minutes — inbox0 runs ``max-instances=1``), binds the attempt to this browser with a short-lived signed
cookie carrying the state, and redirects to Zer0's ``authorization_endpoint``.

``GET /auth/zer0/callback`` checks the state against that cookie, consumes the pending entry (a replay finds nothing),
exchanges the code (client_secret_basic + ``code_verifier``), verifies the ID token (RS256/JWKS, ``iss``, ``aud`` =
client id, ``exp``/``iat`` 60 s skew, ``nonce``, ``email_verified``), upserts the user (``zer0.users``) and starts
inbox0's own session cookie (with the Zer0 ``tenant``/``sub``/``roles`` for ``/api/me``), then redirects to ``/``.

Every failure is a small HTML page ("Sign-in failed — try again" + a link): 400 for a bad state / token, 502 when the
code exchange (or Zer0) fails — never a traceback. With ``INBOX0_ZER0_ISSUER`` unset both paths answer
``404 {code:"zer0_disabled"}``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import secrets
import threading
import time
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from api._common import error_body
from api.session import cookie_secure, set_session_cookie
from observability.logging import get_logger
from zer0.issuer import CodeExchangeError, IdentityError, IssuerUnavailable, get_issuer
from zer0.tokens import verify_id_token

log = get_logger("inbox0.zer0.login")

router = APIRouter(tags=["auth"])

LOGIN_PATH = "/auth/zer0/login"
CALLBACK_PATH = "/auth/zer0/callback"
PENDING_COOKIE = "zi_zer0_login"
PENDING_SALT = "zi-zer0-login"
PENDING_TTL_S = 600
NO_STORE = {"Cache-Control": "no-store"}
START_AGAIN = "That sign-in expired or was started in another tab."


@dataclass(frozen=True)
class Pending:
    nonce: str
    verifier: str
    redirect_uri: str
    expires_at: float


_PENDING: dict[str, Pending] = {}
_PENDING_LOCK = threading.Lock()


def _remember(state: str, pending: Pending) -> None:
    now = time.time()
    with _PENDING_LOCK:
        for key in [k for k, v in _PENDING.items() if v.expires_at <= now]:
            del _PENDING[key]
        _PENDING[state] = pending


def _consume(state: str) -> Pending | None:
    """Single use: the entry is removed whether or not it is still valid."""
    with _PENDING_LOCK:
        pending = _PENDING.pop(state, None)
    if pending is None or pending.expires_at <= time.time():
        return None
    return pending


def reset_pending() -> None:
    """Forget every pending sign-in (tests)."""
    with _PENDING_LOCK:
        _PENDING.clear()


def code_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")


def redirect_uri() -> str:
    from config.settings import get_settings

    return f"{get_settings().public_url.rstrip('/')}{CALLBACK_PATH}"


def _serializer() -> URLSafeTimedSerializer:
    from config.settings import require_secret_key

    return URLSafeTimedSerializer(require_secret_key(), salt=PENDING_SALT)


def _cookie_state(request: Request) -> str | None:
    raw = request.cookies.get(PENDING_COOKIE)
    if not raw:
        return None
    try:
        value = _serializer().loads(raw, max_age=PENDING_TTL_S)
    except (BadSignature, SignatureExpired):
        return None
    return value if isinstance(value, str) and value else None


def _disabled() -> JSONResponse | None:
    from config.settings import get_settings

    if not get_settings().zer0_enabled:
        return JSONResponse(
            status_code=404,
            content=error_body("zer0_disabled", "Zer0 sign-in is not configured on this inbox0."),
        )
    return None


def failure_page(message: str, status_code: int) -> HTMLResponse:
    """The small "Sign-in failed — try again" page (never a traceback)."""
    body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Sign-in failed</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="font-family: system-ui, sans-serif; max-width: 32rem; margin: 4rem auto; padding: 0 1rem;">
<h1 style="font-size: 1.4rem;">Sign-in failed — try again</h1>
<p>{html.escape(message)}</p>
<p><a href="/">Back to inbox0</a> · <a href="{LOGIN_PATH}">Sign in with Google again</a></p>
</body></html>"""
    response = HTMLResponse(body, status_code=status_code, headers=NO_STORE)
    response.delete_cookie(PENDING_COOKIE, path="/")
    return response


@router.get(LOGIN_PATH, include_in_schema=False)
def zer0_login(request: Request) -> Response:
    disabled = _disabled()
    if disabled is not None:
        return disabled
    from config.settings import get_settings

    settings = get_settings()
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    callback = redirect_uri()
    params = {
        "response_type": "code",
        "client_id": settings.zer0_client_id,
        "redirect_uri": callback,
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge(verifier),
        "code_challenge_method": "S256",
    }
    if settings.zer0_tenant.strip():
        params["tenant"] = settings.zer0_tenant.strip()
    try:
        endpoint = get_issuer().endpoint("authorization_endpoint")
    except IdentityError as exc:
        log.warning("zer0_login_unavailable")
        return failure_page(f"Zer0 could not be reached. {exc.reason}.", 502)

    import httpx

    location = str(httpx.URL(endpoint, params=params))
    _remember(state, Pending(nonce=nonce, verifier=verifier, redirect_uri=callback,
                             expires_at=time.time() + PENDING_TTL_S))
    response = RedirectResponse(location, status_code=302, headers=NO_STORE)
    response.set_cookie(
        PENDING_COOKIE,
        _serializer().dumps(state),
        max_age=PENDING_TTL_S,
        httponly=True,
        samesite="lax",
        secure=cookie_secure(request),
        path="/",
    )
    log.info("zer0_login_started")
    return response


@router.get(CALLBACK_PATH, include_in_schema=False)
def zer0_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Response:
    disabled = _disabled()
    if disabled is not None:
        return disabled
    from config.settings import get_settings

    settings = get_settings()
    bound = _cookie_state(request)
    if not state or not bound or not hmac.compare_digest(state.encode(), bound.encode()):
        log.warning("zer0_login_failed", reason="state")
        return failure_page(START_AGAIN, 400)
    pending = _consume(state)
    if pending is None:
        log.warning("zer0_login_failed", reason="state_used_or_expired")
        return failure_page(START_AGAIN, 400)
    if error:
        log.warning("zer0_login_failed", reason="provider_error", error=error[:60])
        message = (
            "Zer0 did not sign you in: you may not have access to inbox0. Ask a Zer0 admin."
            if error == "access_denied"
            else "Zer0 did not sign you in."
        )
        return failure_page(message, 403)
    if not code:
        log.warning("zer0_login_failed", reason="no_code")
        return failure_page("Zer0 sent no sign-in code.", 400)

    try:
        id_token = get_issuer().exchange_code(
            code=code,
            redirect_uri=pending.redirect_uri,
            code_verifier=pending.verifier,
            client_id=settings.zer0_client_id,
            client_secret=settings.zer0_client_secret,
        )
    except (CodeExchangeError, IdentityError) as exc:
        log.warning("zer0_login_failed", reason="exchange")
        return failure_page(exc.reason, 502)

    try:
        claims = verify_id_token(id_token, nonce=pending.nonce)
    except IssuerUnavailable as exc:
        log.warning("zer0_login_failed", reason="issuer_unavailable")
        return failure_page(exc.reason + ".", 502)
    except IdentityError as exc:
        log.warning("zer0_login_failed", reason="id_token")
        return failure_page(exc.reason, 400)

    from db.session import create_db_session
    from zer0.users import upsert_zer0_user

    try:
        with create_db_session() as db:
            user = upsert_zer0_user(db, claims)
            user_id = user.id
    except IdentityError as exc:
        log.warning("zer0_login_refused", reason="user_conflict", sub=claims.get("sub"), tenant=claims.get("tenant"))
        return failure_page(exc.reason, 409)

    roles = claims.get("roles") if isinstance(claims.get("roles"), list) else []
    response = RedirectResponse("/", status_code=302, headers=NO_STORE)
    response.delete_cookie(PENDING_COOKIE, path="/")
    set_session_cookie(
        response,
        user_id,
        request=request,
        zer0={"tenant": claims["tenant"], "sub": claims["sub"], "roles": roles},
    )
    log.info("login_ok", method="zer0", user_id=user_id, sub=claims["sub"], tenant=claims["tenant"])
    return response
