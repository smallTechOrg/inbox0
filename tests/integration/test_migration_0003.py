"""Migration 0003_mailboxes_invoice_finder (spec/data.md "Phase 4 additions").

Real Alembic against a throwaway database (a fresh ``inbox0_test_<hex>`` Postgres database
in the P15 gate / CI, else a tmp_path SQLite file): a fresh DB upgrades to head, and a
DB at 0002 holding a user + mailbox keeps that mailbox as ``primary``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def alembic_db(fresh_db_url, monkeypatch):
    url = fresh_db_url
    monkeypatch.setenv("INBOX0_DATABASE_URL", url)
    import config.settings as settings_module

    settings_module.reset_settings()
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    engine = sa.create_engine(url)
    yield cfg, engine
    engine.dispose()


def _columns(engine, table):
    return {c["name"]: c for c in sa.inspect(engine).get_columns(table)}


def test_fresh_db_upgrades_to_head_with_every_p13_table_and_column(alembic_db):
    cfg, engine = alembic_db
    command.upgrade(cfg, "head")
    inspector = sa.inspect(engine)
    tables = set(inspector.get_table_names())
    assert {"invoice_find_runs", "invoice_candidates", "document_fetches"} <= tables
    assert {"zer0_tenant", "zer0_sub"} <= set(_columns(engine, "users"))
    gma = _columns(engine, "gmail_accounts")
    assert {"purpose", "scopes", "last_used_at"} <= set(gma)
    llm = _columns(engine, "llm_calls")
    assert {"purpose", "routed_provider"} <= set(llm)
    assert llm["run_id"]["nullable"] is True
    uniques = {tuple(u["column_names"]) for u in inspector.get_unique_constraints("gmail_accounts")}
    assert ("user_id", "google_email") in uniques
    cand_uniques = {
        tuple(u["column_names"]) for u in inspector.get_unique_constraints("invoice_candidates")
    }
    assert ("find_run_id", "mailbox", "message_id") in cand_uniques
    with engine.connect() as conn:
        rev = conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()
    assert rev == "0005_mail_accesses"
    # 0004: document_fetches.source + link_host (nullable)
    fetches = _columns(engine, "document_fetches")
    assert fetches["source"]["nullable"] is True and fetches["link_host"]["nullable"] is True
    # 0005: mail_accesses (Phase 6 / SMA-175)
    assert "mail_accesses" in tables
    assert {"tool", "query", "body_chars", "truncated", "outcome"} <= set(_columns(engine, "mail_accesses"))


def test_db_at_0002_with_data_keeps_the_mailbox_as_primary(alembic_db):
    cfg, engine = alembic_db
    command.upgrade(cfg, "0002_finance_invoices")
    with engine.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO users (id, email, created_at) VALUES "
            "('test-u1', 'u1@example.com', '2026-01-01 00:00:00')"))
        conn.execute(sa.text(
            "INSERT INTO gmail_accounts (id, user_id, google_email, refresh_token_encrypted, "
            "status, connected_at) VALUES ('test-g1', 'test-u1', 'u1@example.com', 'enc', "
            "'connected', '2026-01-01 00:00:00')"))
        conn.execute(sa.text(
            "INSERT INTO runs (id, user_id, status, \"trigger\", chunk_limit, started_at, "
            "threads_decided, counts_json, llm_calls, tokens_in, tokens_out, est_cost_usd, "
            "fallback_events) VALUES ('test-r1', 'test-u1', 'completed', 'clean_chunk', 50, "
            "'2026-01-01 00:00:00', 0, '{}', 1, 1, 1, 0, 0)"))
        conn.execute(sa.text(
            "INSERT INTO llm_calls (id, user_id, run_id, provider, model, tokens_in, tokens_out, "
            "latency_ms, est_cost_usd, was_fallback, created_at) VALUES ('test-l1', 'test-u1', "
            "'test-r1', 'nvidia', 'm', 1, 1, 1, 0, FALSE, '2026-01-01 00:00:00')"))

    command.upgrade(cfg, "head")

    with engine.connect() as conn:
        mailbox = conn.execute(sa.text(
            "SELECT purpose, status, scopes, refresh_token_encrypted FROM gmail_accounts "
            "WHERE id='test-g1'")).one()
        call = conn.execute(sa.text(
            "SELECT purpose, routed_provider FROM llm_calls WHERE id='test-l1'")).one()
        user = conn.execute(sa.text(
            "SELECT zer0_tenant, zer0_sub FROM users WHERE id='test-u1'")).one()
    assert mailbox.purpose == "primary"
    assert mailbox.status == "connected" and mailbox.refresh_token_encrypted == "enc"
    assert mailbox.scopes == ""
    assert call.purpose == "triage" and call.routed_provider is None
    assert (user.zer0_tenant, user.zer0_sub) == (None, None)

    # After 0003: a second (invoices) mailbox is allowed; a second primary is not;
    # the same address twice is not.
    with engine.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO gmail_accounts (id, user_id, google_email, refresh_token_encrypted, "
            "status, connected_at, purpose) VALUES ('test-g2', 'test-u1', 'tools@example.com', "
            "'enc', 'connected', '2026-01-02 00:00:00', 'invoices')"))
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.text(
                "INSERT INTO gmail_accounts (id, user_id, google_email, refresh_token_encrypted, "
                "status, connected_at, purpose) VALUES ('test-g3', 'test-u1', 'x@example.com', "
                "'enc', 'connected', '2026-01-02 00:00:00', 'primary')"))
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.text(
                "INSERT INTO gmail_accounts (id, user_id, google_email, refresh_token_encrypted, "
                "status, connected_at, purpose) VALUES ('test-g4', 'test-u1', 'tools@example.com', "
                "'enc', 'connected', '2026-01-02 00:00:00', 'invoices')"))
    # finder ledger rows have no run
    with engine.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO llm_calls (id, user_id, run_id, provider, model, tokens_in, tokens_out, "
            "latency_ms, est_cost_usd, was_fallback, created_at, purpose) VALUES ('test-l2', "
            "'test-u1', NULL, 'router0', 'm', 1, 1, 1, 0, FALSE, '2026-01-02 00:00:00', "
            "'invoice_finder')"))


def test_downgrade_to_0002_is_best_effort_and_reupgrade_works(alembic_db):
    cfg, engine = alembic_db
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0002_finance_invoices")
    assert "invoice_candidates" not in sa.inspect(engine).get_table_names()
    command.upgrade(cfg, "head")
    assert "invoice_candidates" in sa.inspect(engine).get_table_names()
