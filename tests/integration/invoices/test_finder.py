"""find_invoices against the committed fake Gmail (2 mailboxes) with a deterministic LLM.

The real router0 call of the same tier is gated in tests/integration/p13/test_router0_live.py.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone

import pytest

from tests.integration.invoices.support import (
    ADMIN,
    BODY_MARKER,
    FIXTURE_DIR,
    MARKER,
    TOOLS,
    USER_ID,
    StubProvider,
    expected,
    install_stub_llm,
    prompt_items,
    seed_invoice_user,
    use_fake_gmail,
)


@pytest.fixture
def fake_env(monkeypatch, db_session):
    use_fake_gmail(monkeypatch)
    seed_invoice_user(db_session)
    return db_session


def _find(db, **kwargs):
    from invoices.finder import find_invoices

    kwargs.setdefault("month", "2026-11")
    kwargs.setdefault("caller", "dashboard")
    return find_invoices(db, USER_ID, **kwargs)


def _by_id(result):
    return {(c["mailbox"], c["message_id"]): c for c in result["candidates"]}


def test_find_returns_exactly_the_expected_candidates(fake_env, monkeypatch):
    from db.models import GmailAccount, InvoiceCandidate, InvoiceFindRun, LlmCall

    spy = install_stub_llm(monkeypatch)
    result = _find(fake_env)
    exp = expected()

    got = _by_id(result)
    want = {(mb, mid) for mb, ids in exp["message_ids"].items() for mid in ids}
    assert set(got) == want
    assert sorted(c["subject"] for c in result["candidates"]) == sorted(exp["subjects"])

    stats = {s["address"]: s for s in result["mailboxes"]}
    assert stats[TOOLS] == {"address": TOOLS, "searched": True, "messages_scanned": 6,
                            "candidates": 5, "error": None}
    assert stats[ADMIN] == {"address": ADMIN, "searched": True, "messages_scanned": 3,
                            "candidates": 2, "error": None}
    assert {a: s["candidates"] for a, s in stats.items()} == exp["mailboxes"]

    # tiers, Sent hint, HTML receipt body candidate
    sales = got[(ADMIN, "a-001-sales-invoice-sent")]
    assert sales["direction_hint"] == "sent" and sales["tier"] == "rule"
    assert sales["attachments"][0]["filename"] == "ACME-INV-118.pdf"
    assert sales["attachments"][0]["attachment_id"] == "2"
    assert sales["attachments"][0]["mime"] == "application/pdf"
    assert sales["attachments"][0]["size"] > 0
    receipt = got[(TOOLS, "t-002-swiftpay-receipt")]
    assert receipt["body_candidate"] is True and receipt["attachments"] == []
    assert receipt["tier"] == "llm" and receipt["direction_hint"] == "received"
    assert got[(TOOLS, "t-004-hostly-charges")]["tier"] == "llm"
    for mid in ("t-001-cloudnine-invoice", "t-008-courier-receipt", "t-009-cloudnine-late-invoice"):
        assert got[(TOOLS, mid)]["tier"] == "rule"
        assert got[(TOOLS, mid)]["body_candidate"] is False
    assert (TOOLS, "t-003-widgetworld-brochure") not in got
    assert got[(TOOLS, "t-001-cloudnine-invoice")]["email_link"] == (
        "https://mail.google.com/mail/u/?authuser=tools@acme.test#all/th-t-001"
    )
    assert got[(TOOLS, "t-001-cloudnine-invoice")]["date"].startswith("2026-11-03T04:45:00")

    # result shape (mcp-server.md)
    assert set(result) == {"find_id", "month", "window", "mailboxes", "candidates",
                           "next_page_token", "total", "truncated", "url"}
    assert result["total"] == len(result["candidates"]) and result["truncated"] is False
    assert result["month"] == "2026-11" and result["next_page_token"] is None
    assert result["window"]["from"].startswith("2026-10-26T18:30:00")  # 27 Oct 00:00 IST
    assert result["window"]["to"].startswith("2026-12-15T18:30:00")  # 16 Dec 00:00 IST
    assert result["url"].endswith("/#invoices")
    assert set(result["candidates"][0]) == {
        "mailbox", "message_id", "thread_id", "date", "from", "to", "subject", "direction_hint",
        "tier", "attachments", "body_candidate", "email_link", "url"}

    # exactly ONE batched LLM call for the 3 leftovers (receipt, brochure, hostly)
    assert len(spy.prompts) == 1
    assert {i["thread_id"] for i in prompt_items(spy.prompts[0])} == {
        "t-002-swiftpay-receipt", "t-003-widgetworld-brochure", "t-004-hostly-charges"}

    fake_env.expire_all()
    run = fake_env.query(InvoiceFindRun).one()
    assert run.id == result["find_id"] and run.candidates == 7 and run.llm_calls == 1
    assert run.caller == "dashboard" and run.month == "2026-11"
    assert fake_env.query(InvoiceCandidate).count() == 7
    calls = fake_env.query(LlmCall).all()
    assert len(calls) == 1 and calls[0].purpose == "invoice_finder" and calls[0].run_id is None
    assert all(a.last_used_at is not None for a in fake_env.query(GmailAccount).all())


def test_payload_spy_no_body_bytes_or_rendering_reaches_the_llm(fake_env, monkeypatch,
                                                                llm_payload_capture):
    from channels.gmail.adapter import FakeGmailAdapter
    from llm.views import ALLOWED_PROMPT_FIELDS

    def forbidden(*_a, **_k):
        raise AssertionError("the finder must never read a body or attachment bytes")

    monkeypatch.setattr(FakeGmailAdapter, "read_body", forbidden)
    monkeypatch.setattr(FakeGmailAdapter, "read_attachment_bytes", forbidden)
    spy = install_stub_llm(monkeypatch)
    _find(fake_env)

    assert spy.prompts, "the LLM tier must have been exercised"
    sent = "\n".join(spy.prompts + spy.systems + llm_payload_capture)
    receipt_html = json.loads((FIXTURE_DIR / TOOLS / "t-002-swiftpay-receipt.json").read_text())["html"]
    for needle in (BODY_MARKER, "Cloud backup plan", "Swiftpay Payments", receipt_html[:60],
                   MARKER.decode(), "%PDF", "JVBERi0", "Industrial widgets catalogue",
                   "Our November product brochure is attached"):
        assert needle not in sent, f"leaked into an LLM request: {needle!r}"
    for item in prompt_items(spy.prompts[0]):
        assert set(item) <= set(ALLOWED_PROMPT_FIELDS) | {"direction_hint"}


@pytest.mark.parametrize("mode", ["garbage", "error"])
def test_llm_failure_degrades_to_unscreened(fake_env, monkeypatch, mode):
    from db.models import LlmCall

    install_stub_llm(monkeypatch, StubProvider(mode=mode))
    got = _by_id(_find(fake_env))
    # with an attachment → unscreened (recall); the attachment-less receipt is dropped
    assert got[(TOOLS, "t-004-hostly-charges")]["tier"] == "unscreened"
    assert got[(TOOLS, "t-003-widgetworld-brochure")]["tier"] == "unscreened"
    assert (TOOLS, "t-002-swiftpay-receipt") not in got
    assert got[(TOOLS, "t-001-cloudnine-invoice")]["tier"] == "rule"
    call = fake_env.query(LlmCall).one()
    assert call.purpose == "invoice_finder" and call.error


def test_llm_reply_missing_items_are_unscreened(fake_env, monkeypatch):
    install_stub_llm(monkeypatch, StubProvider(mode="partial"))
    got = _by_id(_find(fake_env))
    # batch order is t-002, t-003, t-004; the stub answers items[::2] → t-003 omitted.
    assert got[(TOOLS, "t-003-widgetworld-brochure")]["tier"] == "unscreened"
    assert got[(TOOLS, "t-004-hostly-charges")]["tier"] == "llm"
    assert got[(TOOLS, "t-002-swiftpay-receipt")]["body_candidate"] is True


def test_low_confidence_and_non_invoice_kinds_are_excluded(fake_env, monkeypatch):
    install_stub_llm(monkeypatch, StubProvider(overrides={
        "t-004-hostly-charges": ("invoice", 0.4),
        "t-002-swiftpay-receipt": ("statement", 0.99),
    }))
    got = _by_id(_find(fake_env))
    assert (TOOLS, "t-004-hostly-charges") not in got
    assert (TOOLS, "t-002-swiftpay-receipt") not in got
    assert len(got) == 5


def test_sender_history_tier_skips_the_llm(fake_env, monkeypatch):
    from db import models

    db = fake_env
    db.add(models.Category(id="test-cat-inv-fin", user_id=USER_ID, name="Finance", rule="label_only",
                           position=0))
    db.add(models.Category(id="test-cat-inv", user_id=USER_ID, name="Invoices", rule="label_only",
                           position=1, parent_id="test-cat-inv-fin",
                           gmail_label_name="Finance/Invoices"))
    db.add(models.Run(id="test-run-inv", user_id=USER_ID, status="completed"))
    for n in range(2):
        db.add(models.ThreadDecision(user_id=USER_ID, run_id="test-run-inv", gmail_thread_id=f"old-{n}",
                                     sender="accounts@hostly.test", category_id="test-cat-inv",
                                     source="rule"))
    db.commit()
    spy = install_stub_llm(monkeypatch)
    got = _by_id(_find(db))
    assert got[(TOOLS, "t-004-hostly-charges")]["tier"] == "profile"
    sent_ids = {i["thread_id"] for p in spy.prompts for i in prompt_items(p)}
    assert "t-004-hostly-charges" not in sent_ids


def test_needs_reconnect_mailbox_is_skipped_and_reported(monkeypatch, db_session):
    use_fake_gmail(monkeypatch)
    seed_invoice_user(db_session, mailboxes=(TOOLS,))
    seed_invoice_user(db_session, mailboxes=(ADMIN,), status="needs_reconnect")
    install_stub_llm(monkeypatch)
    result = _find(db_session)
    stats = {s["address"]: s for s in result["mailboxes"]}
    assert stats[ADMIN] == {"address": ADMIN, "searched": False, "messages_scanned": 0,
                            "candidates": 0, "error": "needs_reconnect"}
    assert stats[TOOLS]["candidates"] == 5
    assert {c["mailbox"] for c in result["candidates"]} == {TOOLS}


def test_mailboxes_argument_limits_and_unknown_is_refused(fake_env, monkeypatch):
    from invoices.finder import FinderInputError

    install_stub_llm(monkeypatch)
    result = _find(fake_env, mailboxes=["ADMIN@acme.test"])
    assert [s["address"] for s in result["mailboxes"]] == [ADMIN]
    assert len(result["candidates"]) == 2
    with pytest.raises(FinderInputError, match="not one of your connected mailboxes"):
        _find(fake_env, mailboxes=["someone@else.test"])


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"month": "2026-13"}, "YYYY-MM"),
        ({"month": "Nov 2026"}, "YYYY-MM"),
        ({"month": ""}, "YYYY-MM"),
        ({"days_before": -1}, "days_before"),
        ({"days_after": 32}, "days_after"),
        ({"timezone": "Mars/Olympus"}, "timezone"),
        ({"caller": "someone"}, "caller"),
        ({"page_token": "not-a-token"}, "page_token"),
        ({"mailboxes": "tools@acme.test"}, "mailboxes"),
    ],
)
def test_bad_input_raises_finder_input_error(fake_env, monkeypatch, kwargs, message):
    from invoices.finder import FinderInputError

    install_stub_llm(monkeypatch)
    with pytest.raises(FinderInputError) as info:
        _find(fake_env, **kwargs)
    assert message in info.value.reason


def test_narrow_window_excludes_the_edges(fake_env, monkeypatch):
    install_stub_llm(monkeypatch)
    got = _by_id(_find(fake_env, days_before=0, days_after=0))
    assert (TOOLS, "t-008-courier-receipt") not in got  # 29 Oct
    assert (TOOLS, "t-009-cloudnine-late-invoice") not in got  # 10 Dec
    assert (TOOLS, "t-001-cloudnine-invoice") in got


def _bulk_mailbox(root, mailbox: str, n: int, *, keyword: bool) -> None:
    box = root / mailbox
    box.mkdir(parents=True)
    (box / "doc.pdf").write_bytes(b"%PDF-1.4\n% bulk\n")
    base = datetime(2026, 11, 1, 6, 0)
    for i in range(n):
        subject = f"Invoice BULK-{i:04d}" if keyword else f"Monthly document {i:04d}"
        (box / f"m-{i:04d}.json").write_text(json.dumps({
            "thread_id": f"th-{i:04d}", "labels": ["INBOX"],
            "date": (base + timedelta(minutes=i)).isoformat() + "+05:30",
            "from": "vendor@bulk.test", "to": mailbox, "subject": subject, "snippet": "",
            "attachments": [{"part_id": "2", "filename": "doc.pdf", "mime": "application/pdf",
                             "file": "doc.pdf"}],
        }))


def test_paging_100_per_page_without_re_searching(tmp_path, monkeypatch, db_session):
    import invoices.finder as finder_module

    root = tmp_path / "fake"
    _bulk_mailbox(root, "bulk@example.com", 230, keyword=True)
    use_fake_gmail(monkeypatch, root)
    seed_invoice_user(db_session, mailboxes=("bulk@example.com",))
    spy = install_stub_llm(monkeypatch)

    first = _find(db_session)
    assert len(first["candidates"]) == 100 and first["next_page_token"]
    assert first["mailboxes"][0]["candidates"] == 230
    assert spy.prompts == []  # all rule tier

    def no_search(*_a, **_k):
        raise AssertionError("page_token must not re-search Gmail")

    monkeypatch.setattr(finder_module, "mail_source_for", no_search)
    second = _find(db_session, page_token=first["next_page_token"])
    third = _find(db_session, page_token=second["next_page_token"])
    assert second["find_id"] == first["find_id"] == third["find_id"]
    assert len(second["candidates"]) == 100 and len(third["candidates"]) == 30
    assert third["next_page_token"] is None
    ids = [c["message_id"] for page in (first, second, third) for c in page["candidates"]]
    assert len(set(ids)) == 230


def test_page_token_of_another_user_or_expired_is_refused(tmp_path, monkeypatch, db_session):
    from db.models import InvoiceFindRun
    from invoices.finder import FinderInputError

    root = tmp_path / "fake"
    _bulk_mailbox(root, "bulk@example.com", 120, keyword=True)
    use_fake_gmail(monkeypatch, root)
    seed_invoice_user(db_session, mailboxes=("bulk@example.com",))
    seed_invoice_user(db_session, user_id="test-user-other", mailboxes=())
    install_stub_llm(monkeypatch)
    first = _find(db_session)
    from invoices.finder import find_invoices

    with pytest.raises(FinderInputError):
        find_invoices(db_session, "test-user-other", month="2026-11", caller="dashboard",
                      page_token=first["next_page_token"])
    run = db_session.get(InvoiceFindRun, first["find_id"])
    run.created_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=25)
    db_session.commit()
    with pytest.raises(FinderInputError):
        _find(db_session, page_token=first["next_page_token"])


def test_cap_500_and_llm_budget_8_calls(tmp_path, monkeypatch, db_session):
    from db.models import InvoiceCandidate

    root = tmp_path / "fake"
    _bulk_mailbox(root, "bulk@example.com", 520, keyword=False)  # nothing for the rule tier
    use_fake_gmail(monkeypatch, root)
    seed_invoice_user(db_session, mailboxes=("bulk@example.com",))
    spy = install_stub_llm(monkeypatch, StubProvider(overrides={}))
    # stub: "Monthly document" → other 0.7; force invoice for every item
    spy.overrides = {f"m-{i:04d}": ("invoice", 0.9) for i in range(520)}
    result = _find(db_session)
    assert len(spy.prompts) == 8  # 8 × 25 = 200 screened
    assert all(len(prompt_items(p)) <= 25 for p in spy.prompts)
    tiers = {}
    for row in db_session.query(InvoiceCandidate).all():
        tiers[row.tier] = tiers.get(row.tier, 0) + 1
    assert sum(tiers.values()) == 500  # capped
    assert tiers["llm"] == 200 and tiers["unscreened"] == 300
    assert result["mailboxes"][0]["messages_scanned"] == 520
    assert result["mailboxes"][0]["candidates"] == 500


def test_rate_limited_mailbox_is_reported_others_continue(fake_env, monkeypatch):
    import invoices.finder as finder_module
    from invoices.mail_source import MailSourceError

    original = finder_module.mail_source_for

    def flaky(db, account):
        if account.google_email == ADMIN:
            raise MailSourceError("rate_limited")
        return original(db, account)

    monkeypatch.setattr(finder_module, "mail_source_for", flaky)
    install_stub_llm(monkeypatch)
    result = _find(fake_env)
    stats = {s["address"]: s for s in result["mailboxes"]}
    assert stats[ADMIN]["error"] == "rate_limited" and stats[ADMIN]["candidates"] == 0
    assert stats[TOOLS]["error"] is None and stats[TOOLS]["candidates"] == 5


def test_no_mailboxes_returns_empty_result(monkeypatch, db_session):
    use_fake_gmail(monkeypatch)
    seed_invoice_user(db_session, mailboxes=())
    spy = install_stub_llm(monkeypatch)
    result = _find(db_session)
    assert result["mailboxes"] == [] and result["candidates"] == []
    assert spy.prompts == []


def test_fixture_dir_is_copied_untouched(tmp_path, monkeypatch, db_session):
    """A find never writes into the mail source directory."""
    root = tmp_path / "copy"
    shutil.copytree(FIXTURE_DIR, root)
    before = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
    use_fake_gmail(monkeypatch, root)
    seed_invoice_user(db_session)
    install_stub_llm(monkeypatch)
    _find(db_session)
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) == before
