"""Persistence of Gmail connections: ``users`` + ``gmail_accounts``.

spec/data.md (Phase 4): users 1—N gmail_accounts — one row per connected
mailbox, ``purpose`` ``primary`` (triage; at most one per user) or ``invoices``
(read-only, invoice finder). The refresh token is Fernet-encrypted *before* it
reaches the database and is never returned, logged, or included in an error
message. Disconnect deletes the row (and its invoice candidates); a failed
refresh flips that mailbox's ``status`` to ``needs_reconnect``; reconnecting
overwrites the token and restores ``connected``.

Two surfaces:

* :class:`SqlConnectionStore` — the Phase-1 sign-in/triage path. It always
  works on the user's **primary** mailbox.
* Module functions (``list_user_mailboxes`` … ``mailbox_credentials``) — the
  multi-mailbox CONTRACT used by the mailboxes API, the invoice finder,
  documents and MCP. They take the caller's ``Session`` and never commit except
  where documented (``mailbox_credentials`` on a refresh failure,
  ``mark_mailbox_needs_reconnect``, ``touch_mailbox_used``).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import uuid4

from channels.base import ReauthRequired
from security.crypto import TokenCipher

if TYPE_CHECKING:  # pragma: no cover
    from google.oauth2.credentials import Credentials
    from sqlalchemy.orm import Session

    from db.models import GmailAccount

PURPOSE_PRIMARY = "primary"
PURPOSE_INVOICES = "invoices"
VALID_PURPOSES = frozenset({PURPOSE_PRIMARY, PURPOSE_INVOICES})
_GMAIL_MODIFY = "https://www.googleapis.com/auth/gmail.modify"  # the primary (triage) scope
STATUS_CONNECTED = "connected"
STATUS_NEEDS_RECONNECT = "needs_reconnect"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _primary(session, user_id: str):
    """The user's primary mailbox row (or None)."""
    from db.models import GmailAccount

    return (
        session.query(GmailAccount)
        .filter(GmailAccount.user_id == user_id, GmailAccount.purpose == PURPOSE_PRIMARY)
        .one_or_none()
    )


class SqlConnectionStore:
    """All reads/writes of the encrypted per-user Gmail connection."""

    def __init__(self, cipher: TokenCipher | None = None) -> None:
        self._cipher = cipher or TokenCipher()

    def encrypt(self, refresh_token: str) -> str:
        return self._cipher.encrypt(refresh_token)

    def upsert_user_and_connection(
        self,
        *,
        email: str,
        name: str = "",
        picture_url: str = "",
        refresh_token_encrypted: str,
    ) -> tuple[str, str]:
        """One consent → user row + gmail_accounts row, idempotently.

        Reconnecting overwrites the stored token and restores ``connected``.
        A new user is seeded with the default taxonomy (idempotent).
        """
        from sqlalchemy import func

        from db.models import GmailAccount, User
        from db.session import create_db_session

        with create_db_session() as session:
            user = session.query(User).filter(User.email == email).one_or_none()
            if user is None:
                user = User(
                    id=str(uuid4()),
                    email=email,
                    name=name or email.split("@")[0],
                    picture_url=picture_url or None,
                    created_at=_now(),
                )
                session.add(user)
                session.flush()
            else:
                if name and not user.name:
                    user.name = name
                if picture_url and not user.picture_url:
                    user.picture_url = picture_url

            # The sign-in mailbox is the user's PRIMARY (triage) mailbox.
            account = _primary(session, user.id)
            same_address = (
                session.query(GmailAccount)
                .filter(
                    GmailAccount.user_id == user.id,
                    func.lower(GmailAccount.google_email) == email.lower(),
                )
                .one_or_none()
            )
            if account is None and same_address is not None:
                # Already connected as an invoices mailbox: promote it.
                account = same_address
                account.purpose = PURPOSE_PRIMARY
            elif account is not None and same_address is not None and same_address is not account:
                # The address moved to primary: the old invoices row is superseded.
                session.delete(same_address)
                session.flush()
            if account is None:
                account = GmailAccount(
                    id=str(uuid4()),
                    user_id=user.id,
                    google_email=email,
                    refresh_token_encrypted=refresh_token_encrypted,
                    connected_at=_now(),
                    purpose=PURPOSE_PRIMARY,
                    scopes="",
                )
                session.add(account)
            account.google_email = email
            account.refresh_token_encrypted = refresh_token_encrypted
            account.status = "connected"
            session.flush()

            from db.seed import ensure_default_taxonomy

            ensure_default_taxonomy(session, user.id)
            return user.id, account.id

    def load_refresh_token(self, *, user_id: str) -> str:
        """Decrypt the stored refresh token — scoped to one user, or reauth."""
        from db.models import GmailAccount
        from db.session import create_db_session

        with create_db_session() as session:
            account = _primary(session, user_id)
            if account is None or not account.refresh_token_encrypted:
                raise ReauthRequired("no stored refresh token — reconnect Gmail")
            return self._cipher.decrypt(account.refresh_token_encrypted)

    def connection_for(self, user_id: str) -> dict | None:
        """The PRIMARY mailbox: ``{"id", "google_email", "status", "connected_at"}`` or None.

        Never the token, in any form.
        """
        from db.models import GmailAccount
        from db.session import create_db_session

        with create_db_session() as session:
            account = _primary(session, user_id)
            if account is None:
                return None
            return {
                "id": account.id,
                "google_email": account.google_email,
                "status": account.status,
                "connected_at": account.connected_at,
            }

    def mark_needs_reconnect(self, user_id: str) -> bool:
        """Flip the connection to ``needs_reconnect`` (revoked/expired token).

        Every surface that catches ``ReauthRequired`` calls this so the
        dashboard's reconnect banner is consistent app-wide. Idempotent.
        """
        from db.models import GmailAccount
        from db.session import create_db_session

        with create_db_session() as session:
            account = _primary(session, user_id)
            if account is None:
                return False
            account.status = "needs_reconnect"
            return True

    def disconnect(self, user_id: str) -> str | None:
        """Delete the PRIMARY mailbox row (spec: disconnect deletes the row).

        Returns the decrypted refresh token so the caller can best-effort revoke
        it at Google — the local ciphertext is deleted regardless.
        """
        from db.models import GmailAccount
        from db.session import create_db_session

        with create_db_session() as session:
            account = _primary(session, user_id)
            if account is None:
                return None
            plaintext: str | None = None
            if account.refresh_token_encrypted:
                try:
                    plaintext = self._cipher.decrypt(account.refresh_token_encrypted)
                except Exception:  # noqa: BLE001 — an undecryptable token still gets deleted
                    plaintext = None
            _delete_candidates_for(session, account)
            session.delete(account)
            return plaintext


def adapter_for_user(*, user_id: str, **kwargs):
    """Build a ready-to-use :class:`GmailAdapter` for one user's PRIMARY mailbox.

    Raises ``ReauthRequired`` when no valid token is stored — callers map it to
    the structured ``gmail_reconnect`` error.
    """
    from channels.gmail.adapter import GmailAdapter

    refresh_token = SqlConnectionStore().load_refresh_token(user_id=user_id)
    return GmailAdapter.for_refresh_token(refresh_token, user_id=user_id, **kwargs)


# ---------------------------------------------------------------------------
# Multi-mailbox contract (Phase 4 / cross-repo P13) — spec/capabilities/multi-mailbox.md
# ---------------------------------------------------------------------------


def _norm_address(address: str) -> str:
    return (address or "").strip().lower()


def _delete_candidates_for(db: "Session", account: "GmailAccount") -> int:
    """Delete this user's invoice_candidates for this mailbox address."""
    from sqlalchemy import func

    from db.models import InvoiceCandidate

    return (
        db.query(InvoiceCandidate)
        .filter(
            InvoiceCandidate.user_id == account.user_id,
            func.lower(InvoiceCandidate.mailbox) == _norm_address(account.google_email),
        )
        .delete(synchronize_session=False)
    )


def list_user_mailboxes(db: "Session", user_id: str) -> list["GmailAccount"]:
    """Every mailbox of ``user_id``: primary first, then by ``connected_at``."""
    from sqlalchemy import case

    from db.models import GmailAccount

    return list(
        db.query(GmailAccount)
        .filter(GmailAccount.user_id == user_id)
        .order_by(
            case((GmailAccount.purpose == PURPOSE_PRIMARY, 0), else_=1),
            GmailAccount.connected_at,
            GmailAccount.id,
        )
        .all()
    )


def get_user_mailbox(db: "Session", user_id: str, address: str) -> "GmailAccount | None":
    """The user's mailbox with this address (case-insensitive), or None."""
    from sqlalchemy import func

    from db.models import GmailAccount

    return (
        db.query(GmailAccount)
        .filter(
            GmailAccount.user_id == user_id,
            func.lower(GmailAccount.google_email) == _norm_address(address),
        )
        .first()
    )


def get_user_mailbox_by_id(db: "Session", user_id: str, mailbox_id: str) -> "GmailAccount | None":
    """The user's mailbox with this id, or None (another user's id → None)."""
    from db.models import GmailAccount

    return (
        db.query(GmailAccount)
        .filter(GmailAccount.user_id == user_id, GmailAccount.id == mailbox_id)
        .one_or_none()
    )


def upsert_mailbox(
    db: "Session",
    *,
    user_id: str,
    address: str,
    refresh_token: str,
    purpose: str,
    scopes: str,
) -> "GmailAccount":
    """Connect (or reconnect) one mailbox for ``user_id``; flushes, never commits.

    * Same user + address → the existing row gets the new (encrypted) token,
      scopes and ``status=connected`` — never a duplicate row.
    * An existing ``primary`` is never downgraded to ``invoices``.
    * At most one primary per user: asking for ``primary`` while another
      mailbox already is primary keeps that one and stores this as ``invoices``.
    * A primary's token is never replaced by a grant without gmail.modify
      (triage would break): the row is returned unchanged and the caller
      revokes the new token.
    """
    from db.models import GmailAccount

    if purpose not in VALID_PURPOSES:
        raise ValueError(f"purpose must be one of {sorted(VALID_PURPOSES)}, got {purpose!r}")
    clean = (address or "").strip()
    if not clean:
        raise ValueError("mailbox address is required")
    if not refresh_token:
        raise ValueError("refresh token is required")
    encrypted = TokenCipher().encrypt(refresh_token)

    account = get_user_mailbox(db, user_id, clean)
    existing_primary = _primary(db, user_id)
    if purpose == PURPOSE_PRIMARY and existing_primary is not None and existing_primary is not account:
        purpose = PURPOSE_INVOICES
    if account is not None and account.purpose == PURPOSE_PRIMARY:
        purpose = PURPOSE_PRIMARY  # never downgrade
        from channels.gmail.oauth import gmail_read_only

        if _GMAIL_MODIFY not in (scopes or "").split() and not gmail_read_only():
            return account  # keep the gmail.modify token; never narrow the primary (read-only mode: narrow it)

    if account is None:
        account = GmailAccount(
            id=str(uuid4()),
            user_id=user_id,
            google_email=clean,
            refresh_token_encrypted=encrypted,
            status=STATUS_CONNECTED,
            connected_at=_now(),
            purpose=purpose,
            scopes=scopes or "",
        )
        db.add(account)
    else:
        account.refresh_token_encrypted = encrypted
        account.status = STATUS_CONNECTED
        account.purpose = purpose
        account.scopes = scopes or ""
    db.flush()
    return account


def delete_mailbox(db: "Session", account: "GmailAccount") -> None:
    """Delete the mailbox row and the user's invoice candidates for its address.

    Revoking the token at Google is the caller's job (decrypt it first).
    Flushes, never commits.
    """
    _delete_candidates_for(db, account)
    db.delete(account)
    db.flush()


def _refresh_credentials(credentials: "Credentials") -> None:
    """Refresh an access token now (seam: tests patch this)."""
    from google.auth.transport.requests import Request as GoogleAuthRequest

    credentials.refresh(GoogleAuthRequest())


def mailbox_credentials(db: "Session", account: "GmailAccount") -> "Credentials":
    """Fresh Google credentials for one mailbox.

    Decrypts the stored refresh token and refreshes it. On ``RefreshError``
    (e.g. ``invalid_grant``) or an undecryptable token the mailbox — only this
    one — is set to ``needs_reconnect``, committed, and
    :class:`channels.base.ReauthRequired` is raised.
    """
    from google.auth.exceptions import RefreshError
    from google.oauth2.credentials import Credentials

    from channels.gmail.oauth import GOOGLE_SCOPES, TOKEN_URI, google_oauth_config

    def _fail(message: str, cause: Exception | None = None):
        mark_mailbox_needs_reconnect(db, account.id)
        raise ReauthRequired(message) from cause

    try:
        refresh_token = TokenCipher().decrypt(account.refresh_token_encrypted)
    except Exception as exc:  # noqa: BLE001 — an unreadable token == reconnect
        _fail(f"the stored token for {account.google_email} could not be read — reconnect it", exc)
    if not refresh_token:
        _fail(f"no stored token for {account.google_email} — reconnect it")
    config = google_oauth_config()
    scopes = (account.scopes or "").split() or list(GOOGLE_SCOPES)
    credentials = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URI,
        client_id=config.client_id,
        client_secret=config.client_secret,
        scopes=scopes,
    )
    try:
        _refresh_credentials(credentials)
    except RefreshError as exc:
        _fail(f"Google refused the token for {account.google_email} — reconnect it", exc)
    return credentials


def mark_mailbox_needs_reconnect(db: "Session", account_id: str) -> None:
    """Flip one mailbox to ``needs_reconnect`` and commit."""
    from db.models import GmailAccount

    db.query(GmailAccount).filter(GmailAccount.id == account_id).update(
        {"status": STATUS_NEEDS_RECONNECT}, synchronize_session="fetch"
    )
    db.commit()


def touch_mailbox_used(db: "Session", account_id: str) -> None:
    """Stamp ``last_used_at`` = now and commit."""
    from db.models import GmailAccount

    db.query(GmailAccount).filter(GmailAccount.id == account_id).update(
        {"last_used_at": _now()}, synchronize_session="fetch"
    )
    db.commit()
