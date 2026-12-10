"""Throwaway Postgres databases for the suite (Phase 5 / cross-repo P15).

``INBOX0_TEST_DATABASE_URL`` names a Postgres server the suite may use (any database on
it — e.g. ``postgresql+psycopg://$USER@127.0.0.1:5432/postgres``, or the gate's freshly
migrated ``inbox0_gate_<hex>``). The suite never writes to that database: it connects to
it only to ``CREATE DATABASE inbox0_test_<hex>`` (fresh, registered with the isolation
guard) and ``DROP`` it again afterwards. Unset = the SQLite tmp_path path.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tests.isolation import (
    new_test_database_name,
    register_test_database,
    unregister_test_database,
)

TEST_DATABASE_URL_ENV = "INBOX0_TEST_DATABASE_URL"
ROOT = Path(__file__).resolve().parents[1]


def server_url_from_env() -> str | None:
    """The normalized ``INBOX0_TEST_DATABASE_URL`` (psycopg driver), or None (SQLite mode)."""
    raw = os.environ.get(TEST_DATABASE_URL_ENV, "").strip()
    if not raw:
        return None
    from config.settings import normalize_database_url

    url = normalize_database_url(raw)
    if not url.startswith("postgresql"):
        raise RuntimeError(f"{TEST_DATABASE_URL_ENV} must be a Postgres URL")
    return url


def _admin_engine(server_url: str):
    return create_engine(server_url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)


def create_test_database(server_url: str) -> str:
    """CREATE a fresh ``inbox0_test_<hex>`` database; register it; return its URL."""
    name = new_test_database_name()
    admin = _admin_engine(server_url)
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        admin.dispose()
    register_test_database(name)
    return make_url(server_url).set(database=name).render_as_string(hide_password=False)


def drop_test_database(server_url: str, url: str) -> None:
    name = make_url(url).database or ""
    unregister_test_database(name)
    if not name.startswith("inbox0_test_"):  # belt and braces: never drop anything else
        raise RuntimeError(f"refusing to drop {name!r}")
    admin = _admin_engine(server_url)
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()


@contextmanager
def database_url_env(url: str):
    """Temporarily point ``INBOX0_DATABASE_URL`` (and cached settings) at ``url``."""
    import config.settings as settings_module

    old = os.environ.get("INBOX0_DATABASE_URL")
    os.environ["INBOX0_DATABASE_URL"] = url
    settings_module.reset_settings()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("INBOX0_DATABASE_URL", None)
        else:
            os.environ["INBOX0_DATABASE_URL"] = old
        settings_module.reset_settings()


def alembic_config():
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    return cfg


def migrate_to_head(url: str) -> None:
    """Real ``alembic upgrade head`` on ``url`` (the schema under test is the migrated one)."""
    from alembic import command

    with database_url_env(url):
        command.upgrade(alembic_config(), "head")


def truncate_all(engine) -> None:
    """Empty every model table between tests (fails loudly instead of hanging on a lock)."""
    from db.models import Base

    names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL lock_timeout = '15s'"))
        conn.execute(text(f"TRUNCATE TABLE {names} RESTART IDENTITY CASCADE"))
