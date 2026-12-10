"""Live check (spec/roadmap.md › Phase 4 › Live check) — the invoice finder on REAL mailboxes.

    INBOX0_LIVE_FINDER=1 INBOX0_LIVE_USER=<your email> uv run pytest tests/live/test_invoice_finder_live.py -q -s

Runs ``invoices.finder.find_invoices`` for LAST month (Asia/Kolkata) over every
mailbox the user has connected, against the real database configured in the
repo-root ``.env``. Gmail access is read-only (search + metadata GETs); no
invoice document is fetched. Asserts every connected mailbox reports
``searched=true`` with no error and that there is >= 1 candidate overall, and
prints the per-mailbox counts.

Skipped (cleanly) unless ``INBOX0_LIVE_FINDER=1``.

Isolation: the suite-wide ``_isolated_db`` fixture (tests/conftest.py) binds
every test to a throwaway tmp DB, which would make a live check meaningless. It
is overridden in THIS module only, and the override refuses to run unless
``INBOX0_LIVE_FINDER=1``. Every other guard layer stays active, unchanged:
``INBOX0_TEST_ISOLATION=1`` (mutation choke point), the googleapiclient non-GET
Gmail backstop, and the ``before_flush`` row guard — which still refuses any
ORM write of a guarded row (users' mailboxes, categories, runs, decisions,
mutations) to this non-tmp database. What the finder writes is the same as a
dashboard "Find invoices" click: one ``invoice_find_runs`` row, its
``invoice_candidates`` rows (metadata only), ``llm_calls`` accounting, and the
mailbox ``last_used_at`` stamp.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

LIVE_FLAG = "INBOX0_LIVE_FINDER"
LIVE_USER = "INBOX0_LIVE_USER"
REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(
    os.environ.get(LIVE_FLAG) != "1",
    reason=f"live check — set {LIVE_FLAG}=1 and {LIVE_USER}=<email> to run against the real mailboxes",
)


def _live_enabled() -> bool:
    return os.environ.get(LIVE_FLAG) == "1"


@pytest.fixture(autouse=True)
def _isolated_db(monkeypatch):
    """Override of the suite's tmp-DB binding — honoured ONLY when INBOX0_LIVE_FINDER=1.

    Binds nothing: the app resolves the real ``INBOX0_DATABASE_URL`` from the
    repo-root ``.env`` (cwd is pinned to the repo root so ``.env`` is found).
    """
    if not _live_enabled():  # defensive: the module-level skipif already covers this
        pytest.skip(f"{LIVE_FLAG}!=1 — the real database is never bound")
    monkeypatch.chdir(REPO_ROOT)
    import db.session as session_module

    # Never reuse an engine some earlier test bound; resolve the real one fresh.
    for name in ("_engine", "_SessionLocal"):
        if hasattr(session_module, name):
            monkeypatch.setattr(session_module, name, None)
    yield None


def _last_month_kolkata(now: datetime | None = None) -> str:
    now = now or datetime.now(ZoneInfo("Asia/Kolkata"))
    last = now.replace(day=1) - timedelta(days=1)
    return f"{last.year:04d}-{last.month:02d}"


def test_last_month_helper():
    assert _last_month_kolkata(datetime(2026, 12, 6, tzinfo=ZoneInfo("Asia/Kolkata"))) == "2026-11"
    assert _last_month_kolkata(datetime(2027, 1, 1, tzinfo=ZoneInfo("Asia/Kolkata"))) == "2026-12"


def _find_user(db, email: str):
    """The user by sign-in email (Zer0 or legacy), else the owner of a mailbox with that address."""
    from sqlalchemy import func

    from db.models import GmailAccount, User

    norm = email.strip().lower()
    user = db.query(User).filter(func.lower(User.email) == norm).one_or_none()
    if user is not None:
        return user
    owners = {
        a.user_id
        for a in db.query(GmailAccount).filter(func.lower(GmailAccount.google_email) == norm).all()
    }
    if len(owners) == 1:
        return db.get(User, owners.pop())
    return None


def test_find_invoices_last_month_on_real_mailboxes():
    email = (os.environ.get(LIVE_USER) or "").strip()
    if not email or "@" not in email:
        pytest.fail(f"{LIVE_FLAG}=1 requires {LIVE_USER}=<your sign-in email>")

    from config.settings import get_settings

    settings = get_settings()
    if (settings.gmail_fake_dir or "").strip():
        pytest.fail("INBOX0_GMAIL_FAKE_DIR is set — unset it; the live check must search the REAL mailboxes")
    if not settings.has_llm_key:
        pytest.fail("INBOX0_LLM_API_KEY (router0) is not set (env/.env) — the LLM tier cannot run")

    url = settings.database_url
    if url.startswith("sqlite") and ":memory:" not in url:
        # Never let the check conjure an empty SQLite file where the real DB should be.
        db_path = Path(url.split("///", 1)[-1]).expanduser()
        if not db_path.is_absolute():
            db_path = REPO_ROOT / db_path
        if not db_path.is_file():
            pytest.fail(f"configured database {db_path} does not exist — run the app / `uv run alembic upgrade head` first")

    from sqlalchemy import inspect

    from channels.gmail.store import STATUS_CONNECTED, list_user_mailboxes
    from db.session import _get_engine

    tables = set(inspect(_get_engine()).get_table_names())
    missing = {"users", "gmail_accounts", "invoice_find_runs"} - tables
    if missing:
        pytest.fail(
            f"the configured database ({url.split('://')[0]}) is not migrated (missing {sorted(missing)}) "
            "— run `uv run alembic upgrade head`"
        )

    from db.session import create_db_session
    from invoices.finder import find_invoices

    month = _last_month_kolkata()
    with create_db_session() as db:
        user = _find_user(db, email)
        if user is None:
            pytest.fail(f"no user with sign-in email or mailbox {email!r} in {settings.database_url.split('://')[0]} DB")
        accounts = list_user_mailboxes(db, user.id)
        connected = sorted(a.google_email.lower() for a in accounts if a.status == STATUS_CONNECTED)
        not_connected = sorted(f"{a.google_email} ({a.status})" for a in accounts if a.status != STATUS_CONNECTED)
        if not connected:
            pytest.fail(f"user {email} has no connected mailbox — connect one on the dashboard first")

        result = find_invoices(db, user.id, month=month, caller="dashboard")

    stats = {m["address"].lower(): m for m in result["mailboxes"]}
    total = sum(int(m.get("candidates") or 0) for m in result["mailboxes"])

    print(f"\nlive invoice finder — user {email}, month {month} (Asia/Kolkata), find_id {result['find_id']}")
    print(f"window {result['window']['from']} .. {result['window']['to']}")
    for address, m in sorted(stats.items()):
        print(
            f"  {address}: searched={m['searched']} scanned={m['messages_scanned']} "
            f"candidates={m['candidates']} error={m['error']}"
        )
    if not_connected:
        print(f"  (not connected, skipped: {', '.join(not_connected)})")
    print(f"  total candidates: {total}")

    for address in connected:
        assert address in stats, f"connected mailbox {address} missing from the find result"
        m = stats[address]
        assert m["searched"] is True, f"{address} was not searched (error={m['error']})"
        assert m["error"] is None, f"{address} reported error {m['error']!r}"
    assert total >= 1, f"no invoice candidate in any connected mailbox for {month}"
