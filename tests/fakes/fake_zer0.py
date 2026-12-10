"""A local fake Zer0 issuer (zer0 ``spec/identity.md`` › "Testing without Zer0", v1 + v1.1).

A real HTTP server on ``127.0.0.1:<random port>`` (a daemon thread) serving:

* ``GET /.well-known/openid-configuration`` (issuer, authorization/token/jwks/revocation endpoints)
* ``GET /.well-known/jwks.json`` (every published key)
* ``POST /token`` — ``authorization_code`` (client_secret_basic + PKCE S256 + redirect_uri check, one-time codes)
  and a minimal RFC 8693 ``token-exchange`` (C.1: jwt → delegation; jwt|delegation → identity with ``act`` + ``scope``)
* ``POST /revoke`` — delegation revocation (C.2), 200 always

Tests mint tokens directly (``mint_identity`` / ``mint_id_token``) and drive the sign-in callback with codes from
``issue_code`` (or ``authorize(location)``, which parses inbox0's authorize redirect like Zer0 would).

Use as a context manager (``with FakeZer0() as fake:``) or through the ``fake_zer0`` pytest fixture below, which also
points ``INBOX0_ZER0_*`` at it and resets the settings + issuer caches.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from collections.abc import Iterable, Iterator
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

CLIENT_ID = "inbox0"
CLIENT_SECRET = "fake-zer0-client-secret-inbox0"
DEFAULT_TENANT = "acme"
GRANT_TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
TT_JWT = "urn:ietf:params:oauth:token-type:jwt"
TT_DELEGATION = "urn:zer0:params:oauth:token-type:delegation"


@lru_cache(maxsize=8)
def rsa_key(slot: int) -> rsa.RSAPrivateKey:
    """One 2048-bit key per slot per test process (generation is the slow part)."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_int(value: int) -> str:
    return b64url(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def jwk(kid: str, key: rsa.RSAPrivateKey) -> dict[str, str]:
    numbers = key.public_key().public_numbers()
    return {"kty": "RSA", "kid": kid, "use": "sig", "alg": "RS256",
            "n": _b64url_int(numbers.n), "e": _b64url_int(numbers.e)}


def sign_jwt(claims: dict[str, Any], key: rsa.RSAPrivateKey, *, kid: str | None, alg: str = "RS256") -> str:
    header: dict[str, Any] = {"alg": alg, "typ": "JWT"}
    if kid is not None:
        header["kid"] = kid
    signing_input = f"{b64url(json.dumps(header).encode())}.{b64url(json.dumps(claims).encode())}"
    signature = key.sign(signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input}.{b64url(signature)}"


def _decode_part(part: str) -> dict[str, Any]:
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def code_challenge(verifier: str) -> str:
    return b64url(hashlib.sha256(verifier.encode("ascii")).digest())


class FakeZer0:
    """See the module docstring. Counters: ``discovery_fetches``, ``jwks_fetches``; logs: ``token_requests``."""

    def __init__(self) -> None:
        self.kid = "k1"
        self.signing_key = rsa_key(1)
        self.published: dict[str, rsa.RSAPrivateKey] = {"k1": self.signing_key}
        self._next_slot = 2
        self.discovery_fetches = 0
        self.jwks_fetches = 0
        self.token_requests: list[dict[str, Any]] = []
        self.revocations: list[str] = []
        self.clients: dict[str, str] = {CLIENT_ID: CLIENT_SECRET, "account0": "fake-zer0-client-secret-account0"}
        self.codes: dict[str, dict[str, Any]] = {}
        #: Force the token endpoint to answer this status (code-exchange failure tests).
        self.token_status: int | None = None
        #: Claims merged into every ID token the token endpoint issues (value None removes the claim).
        self.id_token_overrides: dict[str, Any] = {}
        #: Token exchange: allowed scopes per (tenant, source client, target agent); None = every link allowed.
        self.agent_links: dict[tuple[str, str, str], set[str]] | None = None
        #: Token exchange: the person's roles on the target agent ([] = no access → invalid_target).
        self.target_roles: tuple[str, ...] = ("viewer",)
        self.delegations: dict[str, dict[str, Any]] = {}
        self._used_jtis: set[str] = set()
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler_class())
        self._server.daemon_threads = True
        self.issuer = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02},
                                        name="fake-zer0", daemon=True)
        self._thread.start()
        self._stopped = False

    # ------------------------------------------------------------------ lifecycle
    def stop(self) -> None:
        if not self._stopped:
            self._stopped = True
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5)

    def __enter__(self) -> FakeZer0:
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # ------------------------------------------------------------------ keys
    def rotate_key(self, new_kid: str = "k2", *, publish: bool = True) -> None:
        """Start signing with a NEW key; publish it (old keys stay published) unless ``publish=False``."""
        key = rsa_key(self._next_slot)
        self._next_slot += 1
        self.kid, self.signing_key = new_kid, key
        if publish:
            self.published[new_kid] = key

    def publish_current_key(self) -> None:
        self.published[self.kid] = self.signing_key

    # ------------------------------------------------------------------ minting
    def identity_claims(
        self,
        *,
        sub: str = "u_test",
        tenant: str = DEFAULT_TENANT,
        roles: Iterable[str] = ("viewer",),
        act_sub: str | None = None,
        scope: str | Iterable[str] | None = None,
        linked: bool | None = None,
        **overrides: Any,
    ) -> dict[str, Any]:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer, "aud": CLIENT_ID, "sub": sub, "email": f"{sub}@example.com",
            "name": f"Test {sub}", "tenant": tenant, "roles": list(roles), "typ": "zer0-identity",
            "iat": now, "exp": now + 300, "jti": secrets.token_hex(8),
        }
        if act_sub is not None:
            claims["act"] = {"sub": act_sub}
        if scope is not None:
            claims["scope"] = scope if isinstance(scope, str) else " ".join(scope)
        if linked is not None:
            claims["linked"] = linked
        claims.update(overrides)
        return {k: v for k, v in claims.items() if v is not None}

    def mint_identity(
        self,
        sub: str = "u_test",
        tenant: str = DEFAULT_TENANT,
        roles: Iterable[str] = ("viewer",),
        act_sub: str | None = None,
        scope: str | Iterable[str] | None = None,
        linked: bool | None = None,
        *,
        kid: str | None = None,
        **overrides: Any,
    ) -> str:
        """An ``X-Zer0-Identity`` JWT (aud inbox0, 300 s). ``overrides`` replace claims (None removes one)."""
        claims = self.identity_claims(sub=sub, tenant=tenant, roles=roles, act_sub=act_sub, scope=scope,
                                      linked=linked, **overrides)
        return sign_jwt(claims, self.signing_key, kid=kid or self.kid)

    def id_token_claims(
        self,
        *,
        nonce: str,
        sub: str = "u_test",
        tenant: str = DEFAULT_TENANT,
        email: str | None = None,
        name: str | None = None,
        roles: Iterable[str] = ("viewer",),
        picture: str | None = "https://example.com/p.png",
        **overrides: Any,
    ) -> dict[str, Any]:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer, "aud": CLIENT_ID, "sub": sub, "email": email or f"{sub}@example.com",
            "email_verified": True, "name": name or f"Test {sub}", "picture": picture, "nonce": nonce,
            "tenant": tenant, "roles": list(roles), "iat": now, "exp": now + 600, "jti": secrets.token_hex(8),
        }
        claims.update(overrides)
        return {k: v for k, v in claims.items() if v is not None}

    def mint_id_token(self, *, nonce: str, kid: str | None = None, **claims: Any) -> str:
        """A section-B ID token (aud = client id, 600 s). Keyword claims as in :meth:`id_token_claims`."""
        return sign_jwt(self.id_token_claims(nonce=nonce, **claims), self.signing_key, kid=kid or self.kid)

    def sign_with_foreign_key(self, claims: dict[str, Any] | None = None, **identity_kwargs: Any) -> str:
        """A token whose header names the CURRENT published kid but is signed by an unpublished key."""
        payload = claims if claims is not None else self.identity_claims(**identity_kwargs)
        foreign = rsa_key(7)
        return sign_jwt(payload, foreign, kid=self.kid)

    # ------------------------------------------------------------------ authorization code
    def issue_code(
        self,
        claims: dict[str, Any],
        nonce: str,
        code_challenge: str,
        redirect_uri: str,
        client_id: str = CLIENT_ID,
    ) -> str:
        """A one-time code, as if the person consented. ``claims`` = person claims for the ID token
        (sub, tenant, email, name, roles, picture, …)."""
        code = secrets.token_urlsafe(16)
        with self._lock:
            self.codes[code] = {"claims": dict(claims), "nonce": nonce, "code_challenge": code_challenge,
                                "redirect_uri": redirect_uri, "client_id": client_id}
        return code

    def authorize(self, location: str, **claims: Any) -> str:
        """Play Zer0's authorize step on inbox0's redirect ``location``; return the callback URL (code + state)."""
        parts = urlsplit(location)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{self.issuer}/authorize", location
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        assert q["response_type"] == "code" and q["scope"] == "openid email profile", q
        assert q["code_challenge_method"] == "S256" and q["state"] and q["nonce"] and q["code_challenge"], q
        self.last_authorize = q
        person = {"sub": "u_test", "tenant": DEFAULT_TENANT, "roles": ["viewer"], **claims}
        code = self.issue_code(person, q["nonce"], q["code_challenge"], q["redirect_uri"], q["client_id"])
        return f"{q['redirect_uri']}?{urlencode({'code': code, 'state': q['state']})}"

    # ------------------------------------------------------------------ HTTP
    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # quiet
                pass

            def _send(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                if path == "/.well-known/openid-configuration":
                    fake.discovery_fetches += 1
                    self._send(200, fake.discovery_document())
                elif path == "/.well-known/jwks.json":
                    fake.jwks_fetches += 1
                    self._send(200, {"keys": [jwk(k, v) for k, v in fake.published.items()]})
                else:
                    self._send(404, {"error": "not_found"})

            def do_POST(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode() if length else ""
                form = {k: v[0] for k, v in parse_qs(body).items()}
                auth = self.headers.get("Authorization", "")
                if path == "/token":
                    status, payload = fake._token(form, auth)
                elif path == "/revoke":
                    status, payload = fake._revoke(form, auth)
                else:
                    status, payload = 404, {"error": "not_found"}
                self._send(status, payload)

        return Handler

    def discovery_document(self) -> dict[str, Any]:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/token",
            "jwks_uri": f"{self.issuer}/.well-known/jwks.json",
            "revocation_endpoint": f"{self.issuer}/revoke",
            "code_challenge_methods_supported": ["S256"],
            "grant_types_supported": ["authorization_code", GRANT_TOKEN_EXCHANGE],
            "token_endpoint_auth_methods_supported": ["client_secret_basic"],
        }

    def _client(self, auth: str) -> str | None:
        if not auth.startswith("Basic "):
            return None
        try:
            client_id, _, secret = base64.b64decode(auth[6:]).decode().partition(":")
        except ValueError:
            return None
        expected = self.clients.get(client_id)
        return client_id if expected is not None and secrets.compare_digest(expected, secret) else None

    def _token(self, form: dict[str, str], auth: str) -> tuple[int, dict[str, Any]]:
        self.token_requests.append({"form": dict(form), "authorization": auth})
        if self.token_status is not None:
            return self.token_status, {"error": "server_error"}
        client = self._client(auth)
        if client is None:
            return 401, {"error": "invalid_client", "error_description": "Client authentication failed."}
        grant = form.get("grant_type")
        if grant == "authorization_code":
            return self._authorization_code(client, form)
        if grant == GRANT_TOKEN_EXCHANGE:
            return self._token_exchange(client, form)
        return 400, {"error": "unsupported_grant_type"}

    def _authorization_code(self, client: str, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        with self._lock:
            record = self.codes.pop(form.get("code", ""), None)
        if record is None or record["client_id"] != client:
            return 400, {"error": "invalid_grant", "error_description": "Unknown or used code."}
        if form.get("redirect_uri") != record["redirect_uri"]:
            return 400, {"error": "invalid_grant", "error_description": "redirect_uri does not match."}
        if code_challenge(form.get("code_verifier", "")) != record["code_challenge"]:
            return 400, {"error": "invalid_grant", "error_description": "PKCE verification failed."}
        person = dict(record["claims"])
        claims = self.id_token_claims(nonce=record["nonce"], **{**person, "aud": client})
        claims.update(self.id_token_overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        id_token = sign_jwt(claims, self.signing_key, kid=self.kid)
        return 200, {"id_token": id_token, "token_type": "Bearer", "expires_in": 600}

    def _verify_own(self, token: str) -> dict[str, Any] | None:
        """The fake's own check of a subject JWT (signature with a published key, unexpired)."""
        try:
            h, p, s = token.split(".")
            header, claims = _decode_part(h), _decode_part(p)
            key = self.published.get(header.get("kid"))
            if key is None:
                return None
            key.public_key().verify(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)), f"{h}.{p}".encode(),
                                    padding.PKCS1v15(), hashes.SHA256())
        except Exception:  # noqa: BLE001 — any failure = invalid subject
            return None
        if claims.get("iss") != self.issuer or float(claims.get("exp", 0)) <= time.time():
            return None
        return claims

    def _token_exchange(self, client: str, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        subject_type = form.get("subject_token_type")
        requested = form.get("requested_token_type") or TT_JWT
        subject = form.get("subject_token", "")
        if subject_type == TT_JWT:
            claims = self._verify_own(subject)
            if claims is None or claims.get("aud") != client:
                return 400, {"error": "invalid_grant", "error_description": "The subject token is not valid."}
            if claims.get("linked") is False:
                return 400, {"error": "invalid_grant", "error_description": "The Slack user is not linked."}
            jti = claims.get("jti")
            with self._lock:
                if jti in self._used_jtis:
                    return 400, {"error": "invalid_grant", "error_description": "The subject token was used."}
                if jti:
                    self._used_jtis.add(jti)
            person = {k: claims.get(k) for k in ("sub", "tenant", "email", "name", "slack_user_id")}
            person["delegation_exp"] = None
            if requested == TT_DELEGATION:
                if form.get("audience"):
                    return 400, {"error": "invalid_request", "error_description": "No audience for a delegation."}
                ttl = 12 * 3600 if claims.get("nonce") else 30 * 60
                token = "z0d_" + b64url(secrets.token_bytes(32))
                self.delegations[token] = {**person, "client": client, "exp": time.time() + ttl}
                return 200, {"access_token": token, "issued_token_type": TT_DELEGATION,
                             "token_type": "N_A", "expires_in": ttl}
        elif subject_type == TT_DELEGATION:
            record = self.delegations.get(subject)
            if record is None or record["client"] != client or record["exp"] <= time.time():
                return 400, {"error": "invalid_grant", "error_description": "The delegation is not valid."}
            if requested != TT_JWT:
                return 400, {"error": "invalid_request", "error_description": "Wrong token type combination."}
            person = {**record, "delegation_exp": record["exp"]}
        else:
            return 400, {"error": "invalid_request", "error_description": "Unknown subject_token_type."}

        audience, scope = form.get("audience", ""), form.get("scope", "")
        if not audience or not scope:
            return 400, {"error": "invalid_request", "error_description": "audience and scope are required."}
        if not self.target_roles:
            return 400, {"error": "invalid_target",
                         "error_description": f"{person['sub']} has no access to {audience} in {person['tenant']}."}
        if self.agent_links is not None:
            allowed = self.agent_links.get((person["tenant"], client, audience))
            if allowed is None:
                return 400, {"error": "invalid_target", "error_description":
                             f"{client} is not allowed to call {audience} in {person['tenant']}. "
                             "Ask a Zer0 admin to enable the agent link."}
            for s in scope.split():
                if s not in allowed:
                    return 400, {"error": "invalid_scope",
                                 "error_description": f"Scope {s} is not allowed for {client} → {audience}"}
        now = int(time.time())
        exp = now + 300
        if person.get("delegation_exp"):
            exp = min(exp, int(person["delegation_exp"]))
        claims = self.identity_claims(sub=person["sub"], tenant=person["tenant"], roles=self.target_roles,
                                      act_sub=client, scope=scope, aud=audience, email=person.get("email"),
                                      name=person.get("name"), slack_user_id=person.get("slack_user_id"),
                                      iat=now, exp=exp)
        token = sign_jwt(claims, self.signing_key, kid=self.kid)
        return 200, {"access_token": token, "issued_token_type": TT_JWT, "token_type": "N_A",
                     "expires_in": exp - now, "scope": scope}

    def _revoke(self, form: dict[str, str], auth: str) -> tuple[int, dict[str, Any]]:
        client = self._client(auth)
        if client is None:
            return 401, {"error": "invalid_client"}
        token = form.get("token", "")
        record = self.delegations.get(token)
        if record is not None and record["client"] == client:
            del self.delegations[token]
            self.revocations.append(token)
        return 200, {}


# ---------------------------------------------------------------------------- pytest fixture
def configure_env(monkeypatch: pytest.MonkeyPatch, fake: FakeZer0, **extra: str) -> None:
    """Point ``INBOX0_ZER0_*`` at ``fake`` (plus any extra ``INBOX0_*`` env) and reset the caches."""
    from config.settings import reset_settings
    from zer0.issuer import reset_issuer_cache

    monkeypatch.setenv("INBOX0_ZER0_ISSUER", fake.issuer)
    monkeypatch.setenv("INBOX0_ZER0_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("INBOX0_ZER0_CLIENT_SECRET", CLIENT_SECRET)
    # Hermetic: a developer's .env allowlist must not leak into tests (env beats .env).
    extra.setdefault("INBOX0_ZER0_TENANTS", "")
    for key, value in extra.items():
        monkeypatch.setenv(key, value)
    reset_settings()
    reset_issuer_cache()


@pytest.fixture
def fake_zer0(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeZer0]:
    """A running :class:`FakeZer0` with ``INBOX0_ZER0_ISSUER``/``CLIENT_ID``/``CLIENT_SECRET`` pointed at it."""
    from config.settings import reset_settings
    from zer0.issuer import reset_issuer_cache

    fake = FakeZer0()
    configure_env(monkeypatch, fake)
    try:
        yield fake
    finally:
        fake.stop()
        reset_issuer_cache()
        reset_settings()
