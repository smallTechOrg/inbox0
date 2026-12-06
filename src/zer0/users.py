"""Map a verified Zer0 person to an inbox0 user (spec/capabilities/zer0-signin.md, User matching).

1. the user linked to (``zer0_tenant``, ``zer0_sub``), else
2. once: an existing pre-Zer0 user with the same verified e-mail and no Zer0 link — linked, keeping their
   mailboxes, taxonomy and runs, else
3. a new user (seeded with the default taxonomy, like a first Google sign-in).

Name, e-mail and picture follow Zer0 on every sign-in.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.models import User
from observability.logging import get_logger
from zer0.issuer import IdentityError

log = get_logger("inbox0.zer0.users")


def find_user_by_zer0(db: Session, tenant: str, sub: str) -> User | None:
    if not tenant or not sub:
        return None
    return db.execute(
        select(User).where(User.zer0_tenant == tenant, User.zer0_sub == sub)
    ).scalar_one_or_none()


def _by_email(db: Session, email: str) -> User | None:
    return db.execute(select(User).where(func.lower(User.email) == email)).scalars().first()


def upsert_zer0_user(db: Session, claims: dict[str, Any]) -> User:
    """Resolve (link / create / update) the user for verified ID-token ``claims``. Flushes; caller commits.

    Raises :class:`IdentityError` when the e-mail already belongs to a user linked to another Zer0 account.
    """
    tenant = str(claims.get("tenant") or "")
    sub = str(claims.get("sub") or "")
    email = str(claims.get("email") or "").strip().lower()
    if not tenant or not sub or "@" not in email:
        raise IdentityError("Zer0 did not send enough about you to sign you in.")
    name = " ".join(str(claims.get("name") or "").split())[:200] or email.split("@", 1)[0]
    picture = claims.get("picture") if isinstance(claims.get("picture"), str) else None

    user = find_user_by_zer0(db, tenant, sub)
    created = linked = False
    if user is None:
        existing = _by_email(db, email)
        if existing is not None:
            if existing.zer0_sub:
                log.warning("zer0_link_conflict", user_id=existing.id, sub=sub, tenant=tenant)
                raise IdentityError(
                    "Your e-mail address is already linked to a different Zer0 account in inbox0."
                )
            user = existing
            linked = True
        else:
            user = User(id=str(uuid4()), email=email, name=name, picture_url=picture or None)
            db.add(user)
            created = True
        user.zer0_tenant, user.zer0_sub = tenant, sub
    elif user.email.lower() != email:
        if _by_email(db, email) is None:
            user.email = email  # Zer0's verified address changed; data stays with the user
        else:
            log.warning("zer0_email_taken", user_id=user.id)

    user.name = name
    if picture:
        user.picture_url = picture
    db.flush()
    if created:
        from db.seed import ensure_default_taxonomy

        ensure_default_taxonomy(db, user.id)
        db.flush()
    log.info("zer0_user_resolved", user_id=user.id, created=created, linked=linked, sub=sub, tenant=tenant)
    return user
