"""finance-invoices-label — the five success criteria (spec/capabilities/finance-invoices-label.md).

Drives the REAL triage runner (real DB writes, real audit choke point, real undo)
with the inbox served at the read seam and the LLM classify step replaced by a
spy: the deterministic tiers must decide invoice threads with ZERO LLM calls, and
the demotion rule must hold even when the "LLM" picks Invoices for a thread with
no PDF/image (the worst case a real model can produce). The real-model path is
covered by test_triage_graph / test_seam_graph_llm.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from graph.state import ClassifierView, ClassifyOutcome

INVOICES_LABEL = "Finance/Invoices"
USER_ID = "test-user-invoices"


def _views() -> list[ClassifierView]:
    return [
        # (1) new vendor, PDF named like an invoice → rule tier
        ClassifierView(
            thread_id="test-inv-pdf",
            sender_address="accounts@new-vendor.example.com",
            sender_name="New Vendor",
            subject="Documents for October",
            snippet="Please find the attached documents.",
            attachments=("invoice-123.pdf|application/pdf",),
        ),
        # (2) says "invoice" but carries no attachment → never Finance/Invoices
        ClassifierView(
            thread_id="test-inv-noattach",
            sender_address="billing@saas.example.com",
            subject="Your invoice is ready",
            snippet="View your invoice online.",
        ),
        # (3) a newsletter → label_and_archive → remove_inbox (always simulated)
        ClassifierView(
            thread_id="test-news",
            sender_address="crew@newsletter.example.com",
            subject="Today's newsletter",
            snippet="Good morning",
            has_list_unsubscribe=True,
        ),
    ]


def _fake_classify(calls: list):
    def classify(views, taxonomy):
        calls.append([v.thread_id for v in views])
        picks = {
            # worst case: the "model" files a no-attachment thread as Invoices
            "test-inv-noattach": ("Invoices", 0.95, "subject says invoice"),
            "test-news": ("Newsletters", 0.95, "bulk newsletter"),
            "test-inv-pdf": ("Invoices", 0.95, "should never be asked"),
        }
        return ClassifyOutcome(
            results=[
                {"thread_id": v.thread_id, "category": picks[v.thread_id][0],
                 "confidence": picks[v.thread_id][1], "reason": picks[v.thread_id][2]}
                for v in views
            ],
            provider="router0",
            model="fake",
        )

    return classify


@pytest.fixture
def invoices_user(db_session):
    """A brand-new user seeded through the real seed path (criterion 5: seed)."""
    from db import models
    from db.seed import ensure_default_taxonomy

    db_session.add(models.User(id=USER_ID, email="invoices@example.com"))
    db_session.flush()
    ensure_default_taxonomy(db_session, USER_ID)
    db_session.commit()
    return {c.name: c for c in db_session.query(models.Category).filter_by(user_id=USER_ID)}


def _run(db_session, *, promote_invoices: bool, run_id: str, views=None):
    from db import models
    from graph.runner import default_deps, run_triage

    if promote_invoices:
        cat = db_session.query(models.Category).filter_by(
            user_id=USER_ID, gmail_label_name=INVOICES_LABEL
        ).one()
        cat.auto_apply = True
    db_session.add(models.Run(id=run_id, user_id=USER_ID, status="running"))
    db_session.commit()
    calls: list = []
    served = list(views or _views())
    deps = dataclasses.replace(
        default_deps(),
        fetch_inbox_threads=lambda user_id, limit: served[:limit],
        classify=_fake_classify(calls),
    )
    run_triage(USER_ID, run_id, chunk_limit=10, deps=deps)
    db_session.expire_all()
    return calls


def _decision(db_session, thread_id):
    from db import models

    return db_session.query(models.ThreadDecision).filter_by(
        user_id=USER_ID, gmail_thread_id=thread_id
    ).one()


def _mutations(db_session, run_id):
    from db import models

    return db_session.query(models.Mutation).filter_by(user_id=USER_ID, run_id=run_id).all()


class TestRuleTier:
    def test_invoice_pdf_from_new_vendor_is_filed_by_rule_with_zero_llm_calls(
        self, db_session, invoices_user
    ):
        calls = _run(db_session, promote_invoices=False, run_id="test-run-rule",
                     views=[_views()[0]])
        assert calls == [], "the rule tier must decide without any LLM call"
        d = _decision(db_session, "test-inv-pdf")
        assert d.category_id == invoices_user["Invoices"].id
        assert d.source == "rule"
        assert "invoice-123.pdf" in d.reason
        labels = [m.label_name for m in _mutations(db_session, "test-run-rule")]
        assert labels == [INVOICES_LABEL]

    def test_pdf_thread_never_reaches_the_llm_batch_alongside_others(
        self, db_session, invoices_user
    ):
        calls = _run(db_session, promote_invoices=False, run_id="test-run-mixed")
        sent = [tid for batch in calls for tid in batch]
        assert "test-inv-pdf" not in sent
        assert sorted(sent) == ["test-inv-noattach", "test-news"]


class TestNoAttachmentNeverInvoices:
    def test_llm_invoices_pick_without_pdf_is_demoted_to_finance(self, db_session, invoices_user):
        _run(db_session, promote_invoices=True, run_id="test-run-demote")
        d = _decision(db_session, "test-inv-noattach")
        assert d.category_id == invoices_user["Finance"].id
        assert "no PDF/image attachment" in d.reason
        labelled = {
            m.gmail_thread_id for m in _mutations(db_session, "test-run-demote")
            if m.label_name == INVOICES_LABEL
        }
        assert labelled == {"test-inv-pdf"}, "only the PDF thread may carry Finance/Invoices"

    def test_inline_part_without_filename_does_not_qualify(self):
        from tools.invoices import qualifies, rule_match

        view = ClassifierView(
            thread_id="t", sender_address="billing@x.example.com", subject="Invoice",
            attachments=("|image/png",),
        )
        assert not qualifies(view)
        assert rule_match(view) is None


class TestWriteMode:
    def test_promoted_invoices_is_live_everything_else_simulated(self, db_session, invoices_user):
        _run(db_session, promote_invoices=True, run_id="test-run-live")
        rows = _mutations(db_session, "test-run-live")
        assert rows, "the run must audit its mutations"
        for m in rows:
            if m.label_name == INVOICES_LABEL:
                assert m.simulated is False, "promoted Invoices label is a live write"
            else:
                assert m.simulated is True, f"{m.action} {m.label_name} must be dry-run"
        assert any(m.action == "remove_inbox" for m in rows)
        assert all(m.simulated for m in rows if m.action == "remove_inbox")

    def test_unpromoted_invoices_is_simulated(self, db_session, invoices_user):
        _run(db_session, promote_invoices=False, run_id="test-run-dry")
        rows = _mutations(db_session, "test-run-dry")
        assert rows and all(m.simulated for m in rows)


class TestUndo:
    def test_undo_removes_invoices_label_and_simulated_rows_never_call_gmail(
        self, db_session, invoices_user
    ):
        from api.runs import label_lookup_for_user
        from db import models
        from tools.undo import undo_run

        _run(db_session, promote_invoices=True, run_id="test-run-undo")
        rows = _mutations(db_session, "test-run-undo")
        live = [m for m in rows if not m.simulated]
        assert len(live) == 1 and live[0].label_name == INVOICES_LABEL

        class SpyMutator:
            def __init__(self):
                self.calls = []

            def apply_inverse(self, op, thread_id, *, label_id=None, reason=""):
                self.calls.append((op, thread_id, label_id))
                return {"applied": True}

        spy = SpyMutator()
        run = db_session.get(models.Run, "test-run-undo")
        undo_run(db_session, run=run, mutator=spy,
                 label_lookup=label_lookup_for_user(db_session, USER_ID))
        db_session.expire_all()

        assert [(op, tid) for op, tid, _ in spy.calls] == [("add_label", "test-inv-pdf")], (
            "only the live Finance/Invoices row may reach Gmail on undo"
        )
        assert all(m.undone_at is not None for m in _mutations(db_session, "test-run-undo"))


class TestMigrationAndSeed:
    def test_seed_creates_invoices_under_finance(self, invoices_user):
        inv = invoices_user["Invoices"]
        assert inv.gmail_label_name == INVOICES_LABEL
        assert inv.parent_id == invoices_user["Finance"].id
        assert inv.rule == "label_only"
        assert inv.auto_apply is False

    def test_migration_0002_adds_invoices_for_existing_users(self, fresh_db_url, monkeypatch):
        import sqlalchemy as sa
        from alembic import command
        from alembic.config import Config

        root = Path(__file__).resolve().parents[2]
        url = fresh_db_url  # fresh Postgres db in the P15 gate / CI, else tmp SQLite
        monkeypatch.setenv("INBOX0_DATABASE_URL", url)
        import config.settings as settings_module

        settings_module.reset_settings()
        cfg = Config(str(root / "alembic.ini"))
        cfg.set_main_option("script_location", str(root / "alembic"))
        command.upgrade(cfg, "0001_rebuild_initial")
        engine = sa.create_engine(url)
        with engine.begin() as conn:
            conn.execute(sa.text(
                "INSERT INTO users (id, email, created_at) VALUES "
                "('test-old', 'old@example.com', '2026-01-01')"))
            for i, name in enumerate(["Finance", "Newsletters", "Needs review"]):
                conn.execute(sa.text(
                    "INSERT INTO categories (id, user_id, name, description, rule, "
                    "is_needs_review, position, created_at) VALUES "
                    f"('test-c{i}', 'test-old', '{name}', '', 'label_only', "
                    f"{'TRUE' if name == 'Needs review' else 'FALSE'}, {i}, '2026-01-01')"))
        command.upgrade(cfg, "0002_finance_invoices")
        with engine.connect() as conn:
            row = conn.execute(sa.text(
                "SELECT name, parent_id, gmail_label_name FROM categories "
                "WHERE user_id='test-old' AND gmail_label_name='Finance/Invoices'")).one()
        engine.dispose()
        assert row.name == "Invoices" and row.parent_id == "test-c0"
