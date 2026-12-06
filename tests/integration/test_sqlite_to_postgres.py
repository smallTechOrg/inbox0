"""scripts/sqlite_to_postgres.py (Phase 5 / P15): copy a SQLite inbox0 DB into an empty migrated database.

The target is a fresh ``inbox0_test_<hex>`` Postgres database in the P15 gate / CI (``fresh_db_url``),
else a tmp SQLite file. The source is always a tmp_path SQLite file built by the real migrations.
"""

from __future__ import annotations

import hashlib
import importlib.util
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from tests.pg import migrate_to_head

ROOT = Path(__file__).resolve().parents[2]
SECRET_TOKEN = "gAAAAAB-encrypted-refresh-token-bytes-must-survive-exactly=="


def _script():
    spec = importlib.util.spec_from_file_location("sqlite_to_postgres", ROOT / "scripts" / "sqlite_to_postgres.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def source(tmp_path):
    """A migrated SQLite source with one row in every interesting shape."""
    from db import models

    path = tmp_path / "source.db"
    url = f"sqlite:///{path}"
    migrate_to_head(url)
    engine = sa.create_engine(url)
    with Session(engine) as s:
        s.add(models.User(id="test-user-src", email="src@example.com", name="Src",
                          zer0_tenant="acme", zer0_sub="sub-1", created_at=datetime(2026, 11, 1, 9, 30, 15, 123456)))
        s.flush()
        s.add(models.GmailAccount(id="test-gma-src", user_id="test-user-src", google_email="src@example.com",
                                  refresh_token_encrypted=SECRET_TOKEN, purpose="primary", scopes="a b"))
        fin = models.Category(id="test-cat-fin", user_id="test-user-src", name="Finance", rule="label_only",
                              is_needs_review=False, position=0)
        s.add(fin)
        s.flush()
        s.add(models.Category(id="test-cat-inv", user_id="test-user-src", name="Invoices", parent_id="test-cat-fin",
                              gmail_label_name="Finance/Invoices", auto_apply=True, rule="label_only", position=1))
        s.add(models.Run(id="test-run-src", user_id="test-user-src", status="completed",
                         counts_json={"Finance": 2, "nested": {"x": [1, 2]}}))
        s.flush()
        s.add(models.ThreadDecision(id="test-dec-src", user_id="test-user-src", run_id="test-run-src",
                                    gmail_thread_id="th-1", sender="a@example.com", subject="Invoice ₹1,234",
                                    category_id="test-cat-inv", needs_review=True, undone=False, confidence=0.75))
        s.add(models.Mutation(id="test-mut-src", user_id="test-user-src", run_id="test-run-src",
                              gmail_thread_id="th-1", action="add_label", simulated=True))
        s.commit()
    engine.dispose()
    return path


def _target(fresh_db_url):
    migrate_to_head(fresh_db_url)
    return fresh_db_url


def test_copies_every_row_ids_types_and_token_bytes_exactly(source, fresh_db_url, capsys):
    target = _target(fresh_db_url)
    before = _sha(source)

    counts = _script().copy_database(source, target)

    assert _sha(source) == before, "the source SQLite file must never be modified"
    assert counts["users"] == 1 and counts["gmail_accounts"] == 1 and counts["categories"] == 2
    assert counts["runs"] == counts["thread_decisions"] == counts["mutations"] == 1
    assert counts["invoice_candidates"] == 0
    out = capsys.readouterr().out
    assert "users" in out and "TOTAL" in out
    assert SECRET_TOKEN not in out, "token bytes are never printed"

    from db import models
    from db.session import make_engine

    engine = make_engine(target)
    with Session(engine) as s:
        user = s.get(models.User, "test-user-src")
        assert user.created_at == datetime(2026, 11, 1, 9, 30, 15, 123456)
        assert (user.zer0_tenant, user.zer0_sub) == ("acme", "sub-1")
        assert s.get(models.GmailAccount, "test-gma-src").refresh_token_encrypted == SECRET_TOKEN
        inv = s.get(models.Category, "test-cat-inv")
        assert inv.parent_id == "test-cat-fin" and inv.auto_apply is True
        assert s.get(models.Category, "test-cat-fin").is_needs_review is False
        assert s.get(models.Run, "test-run-src").counts_json == {"Finance": 2, "nested": {"x": [1, 2]}}
        dec = s.get(models.ThreadDecision, "test-dec-src")
        assert dec.needs_review is True and dec.undone is False and dec.subject == "Invoice ₹1,234"
        assert s.get(models.Mutation, "test-mut-src").simulated is True
    with engine.connect() as conn:
        rev = conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()
    assert rev == "0004_document_fetch_source"
    engine.dispose()


def test_non_empty_target_is_refused_and_untouched(source, fresh_db_url):
    script = _script()
    target = _target(fresh_db_url)
    script.copy_database(source, target)
    with pytest.raises(script.CopyError, match="not empty"):
        script.copy_database(source, target)
    engine = sa.create_engine(target)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT COUNT(*) FROM users")).scalar() == 1
    engine.dispose()


def test_unmigrated_target_is_refused(source, fresh_db_url):
    script = _script()
    with pytest.raises(script.CopyError, match="alembic upgrade head"):
        script.copy_database(source, fresh_db_url)


def test_revision_mismatch_is_refused(tmp_path, fresh_db_url):
    from alembic import command

    from tests.pg import alembic_config, database_url_env

    old = tmp_path / "old.db"
    with database_url_env(f"sqlite:///{old}"):
        command.upgrade(alembic_config(), "0003_mailboxes_invoice_finder")
    target = _target(fresh_db_url)
    script = _script()
    with pytest.raises(script.CopyError, match="revision mismatch"):
        script.copy_database(old, target)


def test_missing_source_file_is_a_clean_refusal(tmp_path, fresh_db_url, capsys):
    rc = _script().main(["--sqlite", str(tmp_path / "nope.db"), "--postgres", fresh_db_url])
    assert rc == 2
    assert "not found" in capsys.readouterr().err
