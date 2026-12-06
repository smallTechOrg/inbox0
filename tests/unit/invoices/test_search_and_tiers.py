"""Pure units: month window, Gmail query, keyword match, tiers, verdict parsing, prompt."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest


def test_month_window_default_asia_kolkata():
    from invoices.search_query import month_window

    start, end = month_window("2026-11")
    assert start.isoformat() == "2026-10-27T00:00:00+05:30"
    assert end.isoformat() == "2026-12-16T00:00:00+05:30"


def test_month_window_december_rolls_the_year_and_custom_tz():
    from invoices.search_query import month_window

    start, end = month_window("2026-12", days_before=0, days_after=0, timezone_name="UTC")
    assert start == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert end == datetime(2027, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"month": "2026-1"},
        {"month": "2026-00"},
        {"month": None},
        {"month": "2026-11", "days_before": 32},
        {"month": "2026-11", "days_after": True},
        {"month": "2026-11", "timezone_name": "Nowhere/Land"},
        {"month": "2026-11", "timezone_name": ""},
    ],
)
def test_month_window_rejects_bad_input(kwargs):
    from invoices.search_query import WindowError, month_window

    month = kwargs.pop("month")
    with pytest.raises(WindowError):
        month_window(month, **kwargs)


def test_gmail_query_is_exactly_the_spec_string():
    from invoices.search_query import SearchQuery, month_window

    q = SearchQuery(*month_window("2026-11")).to_gmail_q()
    start = int(datetime(2026, 10, 26, 18, 30, tzinfo=timezone.utc).timestamp())
    end = int(datetime(2026, 12, 15, 18, 30, tzinfo=timezone.utc).timestamp())
    assert q == (
        f"after:{start} before:{end} (has:attachment OR subject:(invoice OR receipt OR bill "
        'OR "tax invoice" OR "payment received"))'
    )


@pytest.mark.parametrize(
    "subject, hit",
    [
        ("Invoice INV-1", True),
        ("Your receipts", True),
        ("Bill for November", True),
        ("Payment received — thanks", True),
        ("Tax Invoice 118", True),
        ("Billing address changed", False),
        ("Lunch on Friday?", False),
        ("", False),
    ],
)
def test_subject_keywords(subject, hit):
    from invoices.search_query import subject_matches_keywords

    assert subject_matches_keywords(subject) is hit


def test_local_match_excludes_spam_trash_and_out_of_window():
    from invoices.search_query import SearchQuery, month_window

    q = SearchQuery(*month_window("2026-11"))
    inside = datetime(2026, 11, 3, tzinfo=timezone.utc)
    assert q.matches(date=inside, labels=["INBOX"], has_attachment=True, subject="x")
    assert not q.matches(date=inside, labels=["SPAM"], has_attachment=True, subject="Invoice")
    assert not q.matches(date=inside, labels=["TRASH"], has_attachment=True, subject="Invoice")
    assert not q.matches(date=datetime(2026, 9, 1, tzinfo=timezone.utc), labels=[],
                         has_attachment=True, subject="Invoice")
    assert not q.matches(date=inside, labels=[], has_attachment=False, subject="Hello")
    assert q.matches(date=inside, labels=["SENT"], has_attachment=False, subject="Receipt")


def _meta(**kw):
    from invoices.mail_source import AttachmentMeta, MessageMeta

    attachments = tuple(AttachmentMeta(*a) for a in kw.pop("attachments", ()))
    base = dict(message_id="m1", thread_id="t1", date=datetime(2026, 11, 3, tzinfo=timezone.utc),
                from_header="Vendor <billing@vendor.test>", to_header="me@acme.test",
                subject="Hello", snippet="", labels=("INBOX",))
    base.update(kw)
    return MessageMeta(attachments=attachments, **base)


def test_direction_hint_sent_label_or_from_mailbox():
    from invoices.tiers import direction_hint

    assert direction_hint(_meta(labels=("SENT",)), "me@acme.test") == "sent"
    assert direction_hint(_meta(from_header="Me <ME@acme.test>"), "me@acme.test") == "sent"
    assert direction_hint(_meta(), "me@acme.test") == "received"


def test_rule_tier_needs_document_attachment_and_keyword():
    from invoices.tiers import qualifying_attachments, rule_tier

    pdf = ("2", "INV-1.pdf", "application/pdf", 10)
    assert rule_tier(_meta(attachments=[pdf]))
    assert not rule_tier(_meta(attachments=[("2", "brochure.pdf", "application/pdf", 10)],
                               from_header="news@shop.test"))
    assert not rule_tier(_meta(subject="Invoice 1", attachments=[("2", "x.ics", "text/calendar", 3)]))
    assert qualifying_attachments(_meta(attachments=[("2", "x.ics", "text/calendar", 3)])) == []


def test_prompt_carries_only_classifier_view_fields_plus_direction():
    from invoices.tiers import build_prompt
    from llm.views import ALLOWED_PROMPT_FIELDS

    meta = _meta(subject="Charges", snippet="x" * 300,
                 attachments=[("2", "doc.pdf", "application/pdf", 10)])
    prompt = build_prompt([(meta, "received")])
    assert "{{ITEMS}}" not in prompt
    items = json.loads(prompt[prompt.index("[", prompt.index("## Messages")):])
    assert set(items[0]) == set(ALLOWED_PROMPT_FIELDS) | {"direction_hint"}
    assert items[0]["thread_id"] == "m1" and len(items[0]["snippet"]) == 90
    assert items[0]["attachments"] == ["doc.pdf|application/pdf"]


@pytest.mark.parametrize(
    "parsed, expected",
    [
        ([{"thread_id": "a", "kind": "invoice", "confidence": 0.9}], {"a": ("invoice", 0.9)}),
        ({"results": [{"thread_id": "a", "kind": "RECEIPT", "confidence": "0.7"}]},
         {"a": ("receipt", 0.7)}),
        ([{"thread_id": "a", "kind": "banana", "confidence": 2}], {"a": ("other", 1.0)}),
        ([{"thread_id": "zzz", "kind": "invoice", "confidence": 1}], {}),
        ([{"thread_id": "a", "kind": "invoice"}], {"a": ("invoice", 0.0)}),
        ("not json", None),
        (None, None),
        ({"nothing": 1}, None),
    ],
)
def test_parse_verdicts(parsed, expected):
    from invoices.tiers import parse_verdicts

    assert parse_verdicts(parsed, {"a", "b"}) == expected


def test_screen_batches_25_and_caps_8_calls(monkeypatch):
    from invoices import tiers
    from llm.ledger import LLMCallRecord

    calls = []

    class Client:
        def complete_json_sync(self, prompt, **kwargs):
            items = json.loads(prompt[prompt.index("[", prompt.index("## Messages")):])
            calls.append(len(items))
            assert kwargs["purpose"] == "invoice_finder" and kwargs["run_id"] is None
            return ([{"thread_id": i["thread_id"], "kind": "invoice", "confidence": 0.8}
                     for i in items],
                    LLMCallRecord(user_id="u", run_id=None, purpose="invoice_finder",
                                  provider="router0", model="m"))

    monkeypatch.setattr("llm.record_llm_call", lambda record, db=None: record)
    entries = [(_meta(message_id=f"m{i}"), "received") for i in range(230)]
    result = tiers.screen_with_llm(entries, user_id="u", client=Client())
    assert calls == [25] * 8 and result.calls == 8
    assert len(result.verdicts) == 200 and len(result.over_budget) == 30
    assert result.accepted("m0") and not result.accepted("m229")
