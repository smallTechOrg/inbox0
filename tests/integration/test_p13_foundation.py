"""Phase 4 (P13) foundation: /api/health additions, skeleton routers, startup
retention of invoice candidates, and the fake-Gmail-on-https startup refusal."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.integration._helpers import envelope_ok


def test_health_reports_p13_config_presence_only(api_client, _isolated_db):
    data = envelope_ok(api_client.get("/api/health"))
    assert data["llm"]["provider"] == "router0"
    assert isinstance(data["llm"]["model"], str) and data["llm"]["model"]
    assert data["llm"]["key_present"] is True, "the router0 key from .env must resolve"
    assert isinstance(data["zer0_issuer_configured"], bool)
    assert isinstance(data["mcp_callers"], list)
    assert set(data["mcp_callers"]) <= {"zer0", "account0"}
    # The dialect of the bound database: "postgresql" in the P15 gate / CI, "sqlite" otherwise.
    assert data["db"] == _isolated_db.dialect.name
    assert data["db"] in ("postgresql", "sqlite")
    assert "nvidia_key_present" not in data


def test_health_mcp_callers_and_zer0_follow_settings(api_client, monkeypatch):
    import config.settings as m

    monkeypatch.setenv("INBOX0_MCP_TOKEN_ACCOUNT0", "test-token-account0")
    monkeypatch.setenv("INBOX0_ZER0_ISSUER", "https://zer0.test.invalid")
    m.reset_settings()
    data = envelope_ok(api_client.get("/api/health"))
    assert "account0" in data["mcp_callers"]
    assert data["zer0_issuer_configured"] is True
    assert "test-token-account0" not in str(data)


def test_p13_skeleton_modules_expose_routers():
    from fastapi import APIRouter

    from api import invoices, mailboxes
    from mcp import server
    from zer0 import login

    for module in (login, mailboxes, invoices, server):
        assert isinstance(module.router, APIRouter)
    import mcp

    assert mcp.__file__.replace("\\", "/").endswith("src/mcp/__init__.py")


def _candidate(db, *, user_id, run_id, message_id, age_days):
    from db import models

    created = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=age_days)
    db.add(models.InvoiceCandidate(
        user_id=user_id, find_run_id=run_id, mailbox="tools@example.com",
        message_id=message_id, created_at=created,
    ))


@pytest.fixture
def find_run(db_session):
    from db import models

    db_session.add(models.User(id="test-user-ret", email="ret@example.com"))
    db_session.flush()  # parent first: Postgres enforces the user_id FK
    now = datetime(2026, 12, 1)
    run = models.InvoiceFindRun(user_id="test-user-ret", month="2026-11", window_from=now,
                                window_to=now, caller="dashboard")
    db_session.add(run)
    db_session.commit()
    return run


def test_purge_deletes_only_candidates_older_than_7_days(db_session, find_run):
    from db import models
    from invoices.retention import purge_expired_candidates

    _candidate(db_session, user_id="test-user-ret", run_id=find_run.id, message_id="old", age_days=8)
    _candidate(db_session, user_id="test-user-ret", run_id=find_run.id, message_id="new", age_days=1)
    db_session.commit()
    assert purge_expired_candidates(db_session) == 1
    left = [c.message_id for c in db_session.query(models.InvoiceCandidate).all()]
    assert left == ["new"]
    assert purge_expired_candidates(db_session) == 0  # idempotent / empty case


def test_purge_runs_at_startup(db_session, find_run, _isolated_db):
    from fastapi.testclient import TestClient

    from api.app import app
    from db import models

    _candidate(db_session, user_id="test-user-ret", run_id=find_run.id, message_id="stale", age_days=30)
    db_session.commit()
    with TestClient(app):
        pass
    db_session.expire_all()
    assert db_session.query(models.InvoiceCandidate).count() == 0


def test_fake_gmail_with_https_public_url_refuses_to_start(monkeypatch):
    import config.settings as m
    from api.app import create_app

    monkeypatch.setenv("INBOX0_GMAIL_FAKE_DIR", "/tmp/fake-gmail")
    monkeypatch.setenv("INBOX0_PUBLIC_URL", "https://inbox0.example.com")
    m.reset_settings()
    with pytest.raises(m.FatalConfigError, match="INBOX0_GMAIL_FAKE_DIR"):
        create_app()
