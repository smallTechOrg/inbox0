"""Zer0 token verification — contract v1 section A (+ v1.1 ``act``/``scope``) and section B ID tokens.

zer0 ``spec/identity.md``:

* :func:`verify_identity` — an ``X-Zer0-Identity`` JWT: RS256 via JWKS, ``iss``, ``aud`` (default ``inbox0``),
  ``exp``/``iat`` with 60 s skew, ``exp − iat`` ≤ 300 s, ``typ`` = ``zer0-identity``, ``tenant`` in
  ``INBOX0_ZER0_TENANTS`` (empty = any). Parses ``act`` and ``scope``. Roles and act-vs-caller are NOT checked
  here: the MCP server does that per tool.
* :func:`verify_id_token` — the sign-in ID token: same signature/time rules, ``aud`` = client id, ``nonce``,
  ``email_verified``, ``exp − iat`` ≤ 600 s, ``tenant`` = ``INBOX0_ZER0_TENANT`` when set.

Failures raise :class:`IdentityError` (``.reason`` is a plain sentence); Zer0 unreachable / not configured raises
:class:`IssuerUnavailable`. Tokens are never logged.
"""

from __future__ import annotations

import hmac
import json
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from zer0.issuer import IdentityError, IssuerUnavailable, b64url_decode, get_issuer, norm_issuer

__all__ = [
    "IdentityError",
    "IssuerUnavailable",
    "Identity",
    "verify_identity",
    "verify_id_token",
    "ROLE_ORDER",
    "highest_role",
    "role_at_least",
    "IDENTITY_TYP",
    "SKEW_S",
]

IDENTITY_TYP = "zer0-identity"
SKEW_S = 60
IDENTITY_MAX_LIFETIME_S = 300
ID_TOKEN_MAX_LIFETIME_S = 600
MAX_TOKEN_BYTES = 16 * 1024

ROLE_ORDER: tuple[str, ...] = ("viewer", "editor", "admin")

_MALFORMED = "The Zer0 token is not a valid JWT."


def _now() -> float:
    return time.time()


@dataclass(frozen=True)
class Identity:
    sub: str
    tenant: str
    email: str
    name: str
    roles: tuple[str, ...]
    act_sub: str | None
    scopes: frozenset[str]
    linked: bool | None
    slack_user_id: str | None
    jti: str | None


def highest_role(roles: Iterable[str]) -> str | None:
    """The highest known role in ``roles`` (viewer < editor < admin), or None."""
    known = [r for r in roles if r in ROLE_ORDER]
    return max(known, key=ROLE_ORDER.index) if known else None


def role_at_least(roles: Iterable[str], minimum: str) -> bool:
    if minimum not in ROLE_ORDER:
        raise ValueError(f"unknown role {minimum!r}")
    top = highest_role(roles)
    return top is not None and ROLE_ORDER.index(top) >= ROLE_ORDER.index(minimum)


# ---------------------------------------------------------------------------- parsing
def _parse(token: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
    if not isinstance(token, str) or not token.strip() or len(token) > MAX_TOKEN_BYTES:
        raise IdentityError(_MALFORMED)
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise IdentityError(_MALFORMED)
    try:
        header = json.loads(b64url_decode(parts[0]))
        claims = json.loads(b64url_decode(parts[1]))
    except ValueError as exc:
        raise IdentityError(_MALFORMED) from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise IdentityError(_MALFORMED)
    return header, claims, f"{parts[0]}.{parts[1]}".encode("ascii"), b64url_decode(parts[2])


def _num(claims: dict[str, Any], name: str, *, required: bool) -> float | None:
    value = claims.get(name)
    if value is None:
        if required:
            raise IdentityError(f"The Zer0 token has no {name}.")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IdentityError(f"The Zer0 token's {name} is not a number.")
    return float(value)


def _verify_common(token: str, *, audience: str, max_lifetime_s: int) -> dict[str, Any]:
    """Signature, ``iss``, ``aud``, time rules, ``sub``. Returns the claims."""
    from config.settings import get_settings

    settings = get_settings()
    expected_iss = norm_issuer(settings.zer0_issuer)
    if not expected_iss:
        raise IssuerUnavailable()

    header, claims, signing_input, signature = _parse(token)
    if header.get("alg") != "RS256":
        raise IdentityError("The Zer0 token is not signed with RS256.")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        raise IdentityError("The Zer0 token has no key id.")
    key = get_issuer().key_for(kid)
    try:
        key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise IdentityError("The Zer0 token's signature is not valid.") from exc

    iss = claims.get("iss")
    if not isinstance(iss, str) or norm_issuer(iss) != expected_iss:
        raise IdentityError("The Zer0 token was not issued by this deployment's Zer0.")
    aud = claims.get("aud")
    auds = aud if isinstance(aud, list) else [aud]
    if audience not in auds:
        raise IdentityError("The Zer0 token is meant for another agent.")

    now = _now()
    exp = _num(claims, "exp", required=True)
    iat = _num(claims, "iat", required=True)
    nbf = _num(claims, "nbf", required=False)
    assert exp is not None and iat is not None
    if exp <= now - SKEW_S:
        raise IdentityError("The Zer0 token has expired.")
    if iat > now + SKEW_S or (nbf is not None and nbf > now + SKEW_S):
        raise IdentityError("The Zer0 token is not valid yet (check the clocks).")
    if exp - iat > max_lifetime_s:
        raise IdentityError("The Zer0 token lives longer than Zer0 tokens may.")

    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise IdentityError("The Zer0 token has no subject.")
    tenant = claims.get("tenant")
    if not isinstance(tenant, str) or not tenant:
        raise IdentityError("The Zer0 token names no tenant.")
    return claims


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _roles(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(r for r in value if isinstance(r, str))


# ---------------------------------------------------------------------------- public
def verify_identity(token: str, *, audience: str = "inbox0") -> Identity:
    """Verify an ``X-Zer0-Identity`` JWT (contract A + v1.1). Raises :class:`IdentityError`."""
    from config.settings import get_settings

    claims = _verify_common(token, audience=audience, max_lifetime_s=IDENTITY_MAX_LIFETIME_S)
    if claims.get("typ") != IDENTITY_TYP:
        raise IdentityError("The Zer0 token is not a Zer0 identity token.")
    allowed = get_settings().zer0_tenant_list
    tenant = claims["tenant"]
    if allowed and tenant not in allowed:
        raise IdentityError(f"inbox0 does not serve the Zer0 tenant {tenant!r}.")

    act_sub: str | None = None
    act = claims.get("act")
    if act is not None:
        if not isinstance(act, dict) or not _opt_str(act.get("sub")):
            raise IdentityError("The Zer0 token's actor (act) is malformed.")
        act_sub = act["sub"]
    scope = claims.get("scope")
    scopes = frozenset(scope.split()) if isinstance(scope, str) else frozenset()
    linked = claims.get("linked")

    return Identity(
        sub=claims["sub"],
        tenant=tenant,
        email=str(claims.get("email") or "").strip().lower(),
        name=str(claims.get("name") or "").strip(),
        roles=_roles(claims.get("roles")),
        act_sub=act_sub,
        scopes=scopes,
        linked=linked if isinstance(linked, bool) else None,
        slack_user_id=_opt_str(claims.get("slack_user_id")),
        jti=_opt_str(claims.get("jti")),
    )


def verify_id_token(token: str, *, nonce: str) -> dict[str, Any]:
    """Verify a sign-in ID token (contract B). Returns the claims dict."""
    from config.settings import get_settings

    settings = get_settings()
    claims = _verify_common(token, audience=settings.zer0_client_id, max_lifetime_s=ID_TOKEN_MAX_LIFETIME_S)
    got = claims.get("nonce")
    if not nonce or not isinstance(got, str) or not hmac.compare_digest(got.encode(), nonce.encode()):
        raise IdentityError("The sign-in answer does not belong to this sign-in (nonce mismatch).")
    if claims.get("email_verified") is not True:
        raise IdentityError("Zer0 did not send a verified e-mail address.")
    email = claims.get("email")
    if not isinstance(email, str) or "@" not in email:
        raise IdentityError("Zer0 did not send an e-mail address.")
    pinned = settings.zer0_tenant.strip()
    if pinned and claims["tenant"] != pinned:
        raise IdentityError("You signed in to a different organisation in Zer0.")
    return claims
