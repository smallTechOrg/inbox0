"""`python -m src.cli seed-fake-mailboxes` / `mint-session` (tests/gates helper CLI)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration.invoices.support import ADMIN, FIXTURE_DIR, TOOLS, use_fake_gmail

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setenv("INBOX0_SECRET_KEY", "test-secret-key-for-the-cli-tests-0123456789")
    import cli as cli_module

    return cli_module


def test_seed_is_refused_without_fake_dir(cli, monkeypatch, capsys, db_session):
    from db.models import User

    monkeypatch.setenv("INBOX0_GMAIL_FAKE_DIR", "")
    code = cli.main(["seed-fake-mailboxes", "--tenant", "acme", "--sub", "s1", "--email",
                     "owner@example.com"])
    assert code == 2 and "INBOX0_GMAIL_FAKE_DIR" in capsys.readouterr().err
    assert db_session.query(User).count() == 0
    assert cli.main(["mint-session", "--tenant", "acme", "--sub", "s1"]) == 2


def test_seed_creates_user_and_one_invoices_mailbox_per_dir_idempotently(cli, monkeypatch, capsys,
                                                                       db_session):
    from db.models import Category, GmailAccount, User
    from security.crypto import TokenCipher

    use_fake_gmail(monkeypatch)
    args = ["seed-fake-mailboxes", "--tenant", "acme", "--sub", "zer0-sub-1", "--email",
            "owner@example.com"]
    assert cli.main(args) == 0
    user_id = capsys.readouterr().out.strip()
    assert cli.main(args) == 0
    assert capsys.readouterr().out.strip() == user_id

    db_session.expire_all()
    user = db_session.query(User).one()
    assert (user.id, user.zer0_tenant, user.zer0_sub, user.email) == (
        user_id, "acme", "zer0-sub-1", "owner@example.com")
    boxes = db_session.query(GmailAccount).filter_by(user_id=user_id).all()
    assert sorted(b.google_email for b in boxes) == sorted([TOOLS, ADMIN])
    assert {b.purpose for b in boxes} == {"invoices"} and {b.status for b in boxes} == {"connected"}
    assert TokenCipher().decrypt(boxes[0].refresh_token_encrypted) == "fake"
    assert db_session.query(Category).filter_by(user_id=user_id).count() > 0

    # email change for the same (tenant, sub) updates the same user
    assert cli.main(args[:-1] + ["new-owner@example.com"]) == 0
    assert capsys.readouterr().out.strip() == user_id


def test_mint_session_prints_a_cookie_for_that_user(cli, monkeypatch, capsys):
    from api.session import read_session_token

    use_fake_gmail(monkeypatch)
    cli.main(["seed-fake-mailboxes", "--tenant", "acme", "--sub", "s2", "--email", "o@example.com"])
    user_id = capsys.readouterr().out.strip()
    assert cli.main(["mint-session", "--sub", "s2", "--tenant", "acme"]) == 0
    cookie = capsys.readouterr().out.strip()
    assert read_session_token(cookie) == user_id
    assert cli.main(["mint-session", "--sub", "nobody", "--tenant", "acme"]) == 2


def test_module_entry_point_resolves_imports_like_python_m_src():
    """`python -m src.cli` must import `config.*` etc. — refusal path, no DB touched."""
    env = dict(os.environ, INBOX0_GMAIL_FAKE_DIR="", INBOX0_DATABASE_URL="sqlite:////nonexistent/x.db")
    proc = subprocess.run(
        [sys.executable, "-m", "src.cli", "seed-fake-mailboxes", "--tenant", "t", "--sub", "s",
         "--email", "e@example.com"],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 2, proc.stderr
    assert "INBOX0_GMAIL_FAKE_DIR is not set" in proc.stderr
    assert FIXTURE_DIR.is_dir()
