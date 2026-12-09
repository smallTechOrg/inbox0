"""Unit: HTML → text for read_mail, and the fake-Gmail query matcher (mail-access.md)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest


def test_html_to_text_drops_scripts_styles_and_tags():
    from mail_access.reader import html_to_text

    html = ("<html><head><style>p{color:red}</style><title>T</title></head><body>"
            "<script>alert(1)</script><h1>Hello&nbsp;there</h1><p>Line <b>one</b></p>"
            "<table><tr><td>A</td><td>B</td></tr></table><a href='https://x.test/secret'>Pay now</a></body></html>")
    text = html_to_text(html)
    assert "alert" not in text and "color" not in text and "<" not in text
    assert "Hello there" in text and "Line one" in text and "A B" in text and "Pay now" in text
    assert "\n\n\n" not in text


def test_html_to_text_survives_malformed_html():
    from mail_access.reader import html_to_text

    assert "ok" in html_to_text("<p>ok<div><<>>")


MSG = {"from": "Cloudnine Billing <billing@cloudnine.test>", "to": "tools@acme.test",
       "subject": "Invoice INV-7781 for November", "snippet": "Please find attached",
       "labels": ["INBOX", "CATEGORY_UPDATES"],
       "attachments": [{"filename": "INV-7781.pdf", "mime": "application/pdf", "size": 10}]}
DATE = datetime(2026, 11, 3, 4, 45, tzinfo=timezone.utc)


@pytest.mark.parametrize("query, expected", [
    ("from:cloudnine", True), ("from:aws", False), ("-from:aws", True), ("-from:cloudnine", False),
    ("subject:invoice has:attachment", True), ('"find attached"', True), ('"attached find"', False),
    ("filename:inv-7781", True), ("in:inbox", True), ("in:sent", False), ("in:anywhere", True),
    ("label:category_updates", True), ("after:2026/11/01 before:2026/12/01", True), ("after:2026/11/04", False),
    ("invoice november", True), ("invoice december", False),
])
def test_fake_query(query, expected):
    from mail_access.fake_query import matches

    assert matches(query, MSG, DATE) is expected


def test_fake_query_never_matches_spam_or_trash():
    from mail_access.fake_query import matches

    assert not matches("invoice", {**MSG, "labels": ["SPAM"]}, DATE)
    assert not matches("in:anywhere", {**MSG, "labels": ["TRASH"]}, DATE)
