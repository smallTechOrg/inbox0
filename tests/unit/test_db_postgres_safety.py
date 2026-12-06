"""Phase 5 (P15): writes that SQLite tolerated must not 500 on Postgres.

Runs on whichever engine the suite is bound to (Postgres in the P15 gate / CI).
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from tests.conftest import seed_user


@pytest.fixture
def run(db_session, seeded_user):
    from db.models import Run

    user, _ = seeded_user
    r = Run(user_id=user.id, status="completed")
    db_session.add(r)
    db_session.commit()
    return r


def test_overlong_mail_header_text_is_truncated_not_a_db_error(db_session, seeded_user, run):
    """Real mail can carry a >1000-char subject / >500-char From; Postgres enforces VARCHAR(n)."""
    from db.models import Mutation, ThreadDecision

    user, cats = seeded_user
    db_session.add(ThreadDecision(
        user_id=user.id, run_id=run.id, gmail_thread_id="t-long",
        sender="s" * 900, subject="x" * 5000, snippet="n" * 800,
        category_id=cats["Finance"].id,
    ))
    db_session.add(Mutation(
        user_id=user.id, run_id=run.id, gmail_thread_id="t-long", action="add_label",
        label_name="L" * 400,
    ))
    db_session.commit()
    db_session.expire_all()
    row = db_session.query(ThreadDecision).filter_by(gmail_thread_id="t-long").one()
    assert (len(row.sender), len(row.subject), len(row.snippet)) == (500, 1000, 500)
    assert row.subject == "x" * 1000
    assert len(db_session.query(Mutation).one().label_name) == 200


def test_overlong_value_on_update_is_truncated_too(db_session, seeded_user, run):
    from db.models import ThreadDecision

    user, cats = seeded_user
    row = ThreadDecision(user_id=user.id, run_id=run.id, gmail_thread_id="t-upd", sender="a",
                         category_id=cats["Finance"].id)
    db_session.add(row)
    db_session.commit()
    row.subject = "y" * 1500
    db_session.commit()
    db_session.expire_all()
    assert len(db_session.get(ThreadDecision, row.id).subject) == 1000


def test_identifier_columns_are_never_silently_truncated(db_session):
    """An over-long id is a bug, not text: it must fail loudly (Postgres) — never be cut."""
    from db.models import truncate_free_text_columns

    assert ("users", "id") not in truncate_free_text_columns()
    assert ("thread_decisions", "gmail_thread_id") not in truncate_free_text_columns()


def test_aware_utc_datetimes_round_trip_as_the_same_naive_utc_instant(db_session, seeded_user):
    """Session TimeZone is pinned to UTC: an aware write is stored as its UTC wall time
    (a developer Postgres on Asia/Kolkata would otherwise shift it by +05:30)."""
    from db.models import Run

    user, _ = seeded_user
    # The app always writes tz-aware UTC (db.models._utcnow).
    aware = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)
    r = Run(user_id=user.id, status="completed", started_at=aware)
    db_session.add(r)
    db_session.commit()
    db_session.expire_all()
    got = db_session.get(Run, r.id).started_at
    assert got.replace(tzinfo=None) == datetime(2026, 11, 30, 18, 0)
    # and filtering with an aware bound compares as UTC
    hit = db_session.query(Run).filter(
        Run.id == r.id, Run.started_at >= datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)
    ).count()
    assert hit == 1


def test_a_second_user_seed_is_independent(db_session):
    seed_user(db_session, user_id="test-user-bob", email="bob@example.com")
    from db.models import Category

    assert db_session.query(Category).filter_by(user_id="test-user-bob").count() == 7
