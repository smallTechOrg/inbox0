"""Operator CLI: ``uv run python -m src.cli <command>``.

Commands (tests/gates only — both refuse unless ``INBOX0_GMAIL_FAKE_DIR`` is set):

* ``seed-fake-mailboxes --tenant <slug> --sub <zer0 sub> --email <addr>`` —
  create/update the user (``zer0_tenant``, ``zer0_sub``, ``email``) and one
  ``invoices`` mailbox per sub-directory of ``INBOX0_GMAIL_FAKE_DIR``
  (placeholder token). Idempotent. Prints the user id.
* ``mint-session --sub <sub> --tenant <t>`` (hidden helper for Playwright) —
  prints a signed session cookie value for that user.

Like ``python -m src``, modules inside ``src/`` import each other as top-level
packages (``config.settings``), so ``src/`` is put on ``sys.path`` first.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FAKE_TOKEN = "fake"
FAKE_SCOPES = "https://www.googleapis.com/auth/gmail.readonly"


class CliError(Exception):
    """A refused/failed command; printed on stderr, exit code 2."""


def _fake_dir() -> str:
    from config.settings import get_settings

    root = (get_settings().gmail_fake_dir or "").strip()
    if not root:
        raise CliError(
            "refused: INBOX0_GMAIL_FAKE_DIR is not set — this command only works against the fake Gmail"
        )
    if not os.path.isdir(root):
        raise CliError(f"INBOX0_GMAIL_FAKE_DIR={root} is not a directory")
    return root


def _find_user(db, *, tenant: str, sub: str):
    from db.models import User

    return db.query(User).filter(User.zer0_tenant == tenant, User.zer0_sub == sub).one_or_none()


def seed_fake_mailboxes(*, tenant: str, sub: str, email: str) -> str:
    """Create/update the user + one invoices mailbox per fake mailbox dir; returns user id."""
    from channels.gmail.store import PURPOSE_INVOICES, upsert_mailbox
    from db.models import User
    from db.seed import ensure_default_taxonomy
    from db.session import create_db_session, init_db

    root = _fake_dir()
    if not (tenant and sub and email and "@" in email):
        raise CliError("--tenant, --sub and a valid --email are required")
    mailboxes = sorted(
        name for name in os.listdir(root) if "@" in name and os.path.isdir(os.path.join(root, name))
    )
    init_db()
    with create_db_session() as db:
        user = _find_user(db, tenant=tenant, sub=sub)
        if user is None:
            user = db.query(User).filter(User.email == email).one_or_none()
        if user is None:
            user = User(email=email, name=email.split("@")[0])
            db.add(user)
        user.zer0_tenant = tenant
        user.zer0_sub = sub
        user.email = email
        db.flush()
        ensure_default_taxonomy(db, user.id)
        for address in mailboxes:
            upsert_mailbox(
                db,
                user_id=user.id,
                address=address,
                refresh_token=FAKE_TOKEN,
                purpose=PURPOSE_INVOICES,
                scopes=FAKE_SCOPES,
            )
        return user.id


def mint_session(*, tenant: str, sub: str) -> str:
    from api.session import issue_session_cookie
    from db.session import create_db_session

    _fake_dir()
    with create_db_session() as db:
        user = _find_user(db, tenant=tenant, sub=sub)
        if user is None:
            raise CliError(f"no user for tenant={tenant} sub={sub} — run seed-fake-mailboxes first")
        return issue_session_cookie(user.id)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.cli")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    seed = commands.add_parser(
        "seed-fake-mailboxes", help="create the user + one invoices mailbox per fake mailbox dir"
    )
    seed.add_argument("--tenant", required=True)
    seed.add_argument("--sub", required=True)
    seed.add_argument("--email", required=True)

    mint = commands.add_parser("mint-session")  # hidden helper (no help text)
    mint.add_argument("--sub", required=True)
    mint.add_argument("--tenant", required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "seed-fake-mailboxes":
            print(seed_fake_mailboxes(tenant=args.tenant, sub=args.sub, email=args.email))
        elif args.command == "mint-session":
            print(mint_session(tenant=args.tenant, sub=args.sub))
    except CliError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
