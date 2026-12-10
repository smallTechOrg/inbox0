"""Copy an existing inbox0 SQLite database into an EMPTY, Alembic-migrated Postgres database (one-off, Phase 5).

    uv run alembic upgrade head                      # on the target first (INBOX0_DATABASE_URL=<target>)
    uv run python scripts/sqlite_to_postgres.py --sqlite ./zero_inbox.db \
        --postgres postgresql+psycopg://$USER@127.0.0.1:5432/inbox0

Rules (spec/architecture.md › Deployment):
- The SQLite file is opened READ-ONLY (``mode=ro``); it is never modified or deleted.
- Rows are copied table by table in foreign-key order with their ids kept; values are converted only where the
  dialects differ (0/1 → boolean, JSON text → JSON, timestamp text → timestamp). Everything else — including the
  encrypted OAuth refresh tokens — is copied byte-for-byte as stored: never decrypted, never printed.
- ``alembic_version`` is not copied: the target must already be migrated to the SAME revision as the source.
- The target must be empty (every application table); the copy runs in ONE transaction (all or nothing).
- Serial/identity sequences (if any) are reset to MAX(id) afterwards.
Only per-table row counts are printed.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

BATCH = 500
SKIP_TABLES = {"alembic_version", "sqlite_sequence"}


class CopyError(RuntimeError):
    """A precondition failed; nothing was written."""


def _open_sqlite_readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise CopyError(f"SQLite file not found: {path}")
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    return conn


def _sqlite_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {r[0] for r in rows} - SKIP_TABLES


def _sqlite_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]


def _sqlite_revision(conn: sqlite3.Connection) -> str | None:
    try:
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def _converter(column):
    """Value converter for one target column (SQLite storage → the column's Python type)."""
    from sqlalchemy import JSON, Boolean, DateTime

    t = column.type
    if isinstance(t, Boolean):
        return lambda v: None if v is None else bool(v)
    if isinstance(t, JSON):
        return lambda v: json.loads(v) if isinstance(v, (str, bytes)) else v
    if isinstance(t, DateTime):
        def to_dt(v):
            if v is None or isinstance(v, datetime):
                return v
            return datetime.fromisoformat(str(v))
        return to_dt
    return lambda v: v


def copy_database(sqlite_path: Path, target_url: str, *, out=print) -> dict[str, int]:
    """Copy every application table; return ``{table: rows}``. Raises :class:`CopyError` before writing."""
    from sqlalchemy import func, inspect, select, text

    from db.models import Base
    from db.session import make_engine

    src = _open_sqlite_readonly(sqlite_path)
    # hide_parameters: a DB error must never echo row values (encrypted tokens) into a traceback.
    engine = make_engine(target_url, hide_parameters=True)
    try:
        src_tables = _sqlite_tables(src)
        model_tables = [t for t in Base.metadata.sorted_tables]
        unknown = src_tables - {t.name for t in model_tables}
        if unknown:
            raise CopyError(f"source has tables this inbox0 version does not know: {sorted(unknown)}")

        insp = inspect(engine)
        target_tables = set(insp.get_table_names())
        missing = [t.name for t in model_tables if t.name not in target_tables]
        if missing or "alembic_version" not in target_tables:
            raise CopyError(
                "target is not migrated — run `uv run alembic upgrade head` against it first "
                f"(missing: {sorted(missing) or ['alembic_version']})"
            )
        with engine.connect() as conn:
            target_rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
            src_rev = _sqlite_revision(src)
            if src_rev != target_rev:
                raise CopyError(
                    f"revision mismatch: source is at {src_rev!r}, target at {target_rev!r} — migrate the "
                    "source copy (or the target) so both are at the same Alembic revision"
                )
            non_empty = [
                t.name for t in model_tables
                if conn.execute(select(func.count()).select_from(t)).scalar()
            ]
            if non_empty:
                raise CopyError(f"target is not empty (refusing to merge): {non_empty}")

        counts: dict[str, int] = {}
        with engine.begin() as conn:
            for table in model_tables:
                if table.name not in src_tables:
                    counts[table.name] = 0
                    continue
                src_cols = _sqlite_columns(src, table.name)
                extra = [c for c in src_cols if c not in table.c]
                if extra:
                    raise CopyError(f"{table.name}: source columns not in the target schema: {extra}")
                convert = {c: _converter(table.c[c]) for c in src_cols}
                cursor = src.execute(
                    f'SELECT {", ".join(chr(34) + c + chr(34) for c in src_cols)} FROM "{table.name}"'
                )
                n = 0
                while True:
                    batch = cursor.fetchmany(BATCH)
                    if not batch:
                        break
                    rows = [
                        {c: convert[c](v) for c, v in zip(src_cols, row)} for row in batch
                    ]
                    conn.execute(table.insert(), rows)
                    n += len(rows)
                counts[table.name] = n
            if engine.dialect.name == "postgresql":
                _reset_sequences(conn, model_tables)

        with engine.connect() as conn:
            for table in model_tables:
                got = conn.execute(select(func.count()).select_from(table)).scalar()
                if got != counts[table.name]:
                    raise CopyError(f"{table.name}: copied {counts[table.name]} rows but target has {got}")
        for name, n in counts.items():
            out(f"{name:24s} {n:>7d}")
        out(f"{'TOTAL':24s} {sum(counts.values()):>7d}")
        return counts
    finally:
        src.close()
        engine.dispose()


def _reset_sequences(conn, tables) -> None:
    from sqlalchemy import text

    for table in tables:
        for column in table.columns:
            seq = conn.execute(
                text("SELECT pg_get_serial_sequence(:t, :c)"), {"t": table.name, "c": column.name}
            ).scalar()
            if seq:
                conn.execute(
                    text(
                        f'SELECT setval(:s, COALESCE((SELECT MAX("{column.name}") FROM "{table.name}"), 0) + 1, false)'
                    ),
                    {"s": seq},
                )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--sqlite", required=True, type=Path, help="source SQLite file (opened read-only)")
    parser.add_argument(
        "--postgres", required=True,
        help="target URL (postgresql+psycopg://…) of an EMPTY database migrated with `alembic upgrade head`",
    )
    args = parser.parse_args(argv)
    from config.settings import normalize_database_url

    try:
        copy_database(args.sqlite, normalize_database_url(args.postgres))
    except CopyError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
