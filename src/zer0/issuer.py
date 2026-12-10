"""Zer0 issuer: OIDC discovery + JWKS cache, and the authorization-code exchange.

Contract: zer0 ``spec/identity.md`` (Issuer and keys; section B step 4).

* ``{issuer}/.well-known/openid-configuration`` gives ``authorization_endpoint``,
  ``token_endpoint``, ``jwks_uri`` (and ``revocation_endpoint`` from v1.1).
* Discovery + JWKS are cached for at most :data:`CACHE_TTL_S` (1 h). A token signed
  with an unknown ``kid`` triggers ONE refetch, and at most one such refetch every
  :data:`UNKNOWN_KID_REFETCH_S` (10 s) so a flood of junk kids cannot hammer Zer0.
* Zer0 unreachable (or no issuer configured) → :class:`IssuerUnavailable`
  ("inbox0 cannot verify Zer0 identity right now").

Only ``cryptography`` + ``httpx`` — no JWT library. Tokens are never logged.

The exception types live here (``tokens`` re-exports them) so that ``tokens``
can import this module without a cycle.
"""

from __future__ import annotations

import base64
import binascii
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric import rsa

from observability.logging import get_logger

log = get_logger("inbox0.zer0")

CACHE_TTL_S = 3600
UNKNOWN_KID_REFETCH_S = 10
HTTP_TIMEOUT_S = 8.0

UNAVAILABLE_REASON = "inbox0 cannot verify Zer0 identity right now"


class IdentityError(Exception):
    """A Zer0 token was refused. ``reason`` is a plain sentence, safe to show
    (never contains the token)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class IssuerUnavailable(IdentityError):
    """No issuer configured, or Zer0's discovery / JWKS could not be fetched."""

    def __init__(self, reason: str = UNAVAILABLE_REASON) -> None:
        super().__init__(reason)


class CodeExchangeError(Exception):
    """Zer0's token endpoint refused (or could not be reached for) the code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def norm_issuer(value: str) -> str:
    return (value or "").strip().rstrip("/")


def b64url_decode(part: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except (binascii.Error, ValueError, TypeError) as exc:
        raise IdentityError("The Zer0 token is not a valid JWT.") from exc


def _b64url_int(value: Any) -> int:
    if not isinstance(value, str) or not value:
        raise ValueError("not a base64url string")
    return int.from_bytes(b64url_decode(value), "big")


def _public_key(jwk: dict[str, Any]) -> rsa.RSAPublicKey:
    if jwk.get("kty") != "RSA":
        raise ValueError("not an RSA key")
    return rsa.RSAPublicNumbers(_b64url_int(jwk.get("e")), _b64url_int(jwk.get("n"))).public_key()


class Issuer:
    """Discovery/JWKS cache + code exchange for one Zer0 issuer URL."""

    def __init__(self, issuer: str, *, clock: Callable[[], float] | None = None) -> None:
        self.issuer = norm_issuer(issuer)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._discovery: dict[str, Any] | None = None
        self._keys: dict[str, rsa.RSAPublicKey] = {}
        self._fetched_at: float | None = None
        self._last_unknown_kid_refetch: float | None = None

    # ------------------------------------------------------------------ http
    def _http(self) -> httpx.Client:
        return httpx.Client(timeout=HTTP_TIMEOUT_S)

    def _get_json(self, url: str) -> dict[str, Any]:
        try:
            with self._http() as http:
                response = http.get(url, headers={"Accept": "application/json"})
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("zer0_fetch_failed", url=url, error=type(exc).__name__)
            raise IssuerUnavailable() from exc
        if not isinstance(data, dict):
            raise IssuerUnavailable()
        return data

    def _refresh(self) -> None:
        """Fetch discovery, then the JWKS it names. Caller holds the lock."""
        discovery = self._get_json(f"{self.issuer}/.well-known/openid-configuration")
        named = discovery.get("issuer")
        if named is not None and norm_issuer(str(named)) != self.issuer:
            log.warning("zer0_discovery_issuer_mismatch")
            raise IssuerUnavailable()
        jwks_uri = discovery.get("jwks_uri") or f"{self.issuer}/.well-known/jwks.json"
        jwks = self._get_json(str(jwks_uri))
        keys: dict[str, rsa.RSAPublicKey] = {}
        for jwk in jwks.get("keys") or []:
            if not isinstance(jwk, dict) or not jwk.get("kid") or jwk.get("use", "sig") != "sig":
                continue
            try:
                keys[str(jwk["kid"])] = _public_key(jwk)
            except (ValueError, TypeError, IdentityError):
                log.warning("zer0_jwk_skipped", kid=str(jwk.get("kid"))[:64])
        self._discovery, self._keys, self._fetched_at = discovery, keys, self._clock()
        log.info("zer0_keys_fetched", keys=len(keys))

    def _stale(self) -> bool:
        return self._fetched_at is None or self._clock() - self._fetched_at >= CACHE_TTL_S

    # ------------------------------------------------------------------ public
    def discovery(self) -> dict[str, Any]:
        with self._lock:
            if self._discovery is None or self._stale():
                self._refresh()
            return dict(self._discovery or {})

    def key_for(self, kid: str) -> rsa.RSAPublicKey:
        """The public key for ``kid``; one rate-limited refetch on an unknown kid."""
        with self._lock:
            if self._stale():
                self._refresh()
            key = self._keys.get(kid)
            if key is not None:
                return key
            stamp = self._clock()
            recent = self._last_unknown_kid_refetch
            if recent is None or stamp - recent >= UNKNOWN_KID_REFETCH_S:
                self._last_unknown_kid_refetch = stamp
                self._refresh()  # Zer0 may have rotated its signing key
                key = self._keys.get(kid)
            if key is None:
                raise IdentityError("The Zer0 token was signed with a key Zer0 does not publish.")
            return key

    def endpoint(self, name: str) -> str:
        value = self.discovery().get(name)
        if not isinstance(value, str) or not value:
            log.warning("zer0_discovery_missing_endpoint", endpoint=name)
            raise IssuerUnavailable()
        return value

    def exchange_code(
        self,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
        client_id: str,
        client_secret: str,
    ) -> str:
        """POST the code to the token endpoint (client_secret_basic + PKCE); return the raw id_token."""
        try:
            endpoint = self.endpoint("token_endpoint")
        except IssuerUnavailable as exc:
            raise CodeExchangeError("Zer0 could not be reached to finish the sign-in.") from exc
        try:
            with self._http() as http:
                response = http.post(
                    endpoint,
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": redirect_uri,
                        "code_verifier": code_verifier,
                    },
                    auth=(client_id, client_secret),
                    headers={"Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            log.warning("zer0_code_exchange_unreachable", error=type(exc).__name__)
            raise CodeExchangeError("Zer0 could not be reached to finish the sign-in.") from exc
        if response.status_code != 200:
            error = ""
            try:
                body = response.json()
                error = str(body.get("error", ""))[:60] if isinstance(body, dict) else ""
            except ValueError:
                pass
            log.warning("zer0_code_exchange_failed", status=response.status_code, error=error)
            raise CodeExchangeError("Zer0 did not accept the sign-in code (it may have expired).")
        try:
            id_token = response.json().get("id_token")
        except (ValueError, AttributeError) as exc:
            raise CodeExchangeError("Zer0 returned an unexpected answer.") from exc
        if not isinstance(id_token, str) or not id_token:
            raise CodeExchangeError("Zer0 returned no ID token.")
        return id_token


# ---------------------------------------------------------------------------- process-wide singleton
_ISSUERS: dict[str, Issuer] = {}
_ISSUERS_LOCK = threading.Lock()


def get_issuer() -> Issuer:
    """The cached :class:`Issuer` for ``INBOX0_ZER0_ISSUER``; :class:`IssuerUnavailable` if unset."""
    from config.settings import get_settings

    url = norm_issuer(get_settings().zer0_issuer)
    if not url:
        raise IssuerUnavailable()
    with _ISSUERS_LOCK:
        issuer = _ISSUERS.get(url)
        if issuer is None:
            issuer = _ISSUERS[url] = Issuer(url)
        return issuer


def reset_issuer_cache() -> None:
    """Forget every cached issuer (discovery + keys). For tests."""
    with _ISSUERS_LOCK:
        _ISSUERS.clear()
