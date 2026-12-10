"""GET /health — smallTech agent standard § Health: public, {status, version}, 503 when the DB is down."""

from __future__ import annotations


def test_health_is_public_ok_with_version(api_client, monkeypatch):
    from config.settings import reset_settings

    monkeypatch.setenv("INBOX0_VERSION", "3f2c1a9")
    reset_settings()
    r = api_client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": "3f2c1a9"}


def test_health_version_defaults_to_dev(api_client, monkeypatch):
    from config.settings import reset_settings

    monkeypatch.setenv("INBOX0_VERSION", "")
    reset_settings()
    assert api_client.get("/health").json() == {"status": "ok", "version": "dev"}


def test_health_is_503_error_when_the_database_is_down(api_client, monkeypatch):
    import contextlib

    import db.session

    @contextlib.contextmanager
    def broken():
        raise RuntimeError("database down")
        yield  # pragma: no cover

    monkeypatch.setattr(db.session, "create_db_session", broken)
    r = api_client.get("/health")
    assert r.status_code == 503
    assert r.json()["status"] == "error"
