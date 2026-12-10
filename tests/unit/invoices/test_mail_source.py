"""MailSource implementations: real Gmail (against a scripted service) and the JSON fake."""

from __future__ import annotations

import json

import pytest

FIXTURES = __import__("pathlib").Path(__file__).resolve().parents[2] / "fixtures" / "fake_gmail"


def _http_error(status: int, body: bytes = b"{}"):
    import httplib2
    from googleapiclient.errors import HttpError

    return HttpError(httplib2.Response({"status": status}), body)


class _Req:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class ScriptedGmail:
    """Minimal googleapiclient look-alike: users().messages().list/get."""

    def __init__(self, pages, messages, errors=None):
        self.pages = pages
        self.store = messages
        self.errors = list(errors or [])
        self.list_calls: list[dict] = []
        self.get_calls: list[dict] = []

    def users(self):
        return self

    def messages(self):
        return self

    def _maybe_fail(self):
        if self.errors:
            err = self.errors.pop(0)
            if err is not None:
                raise err

    def list(self, **kwargs):
        self.list_calls.append(kwargs)

        def run():
            self._maybe_fail()
            return self.pages[kwargs.get("pageToken") or ""]

        return _Req(run)

    def get(self, **kwargs):
        self.get_calls.append(kwargs)

        def run():
            self._maybe_fail()
            return self.store[kwargs["id"]]

        return _Req(run)


def _q():
    from invoices.search_query import SearchQuery, month_window

    return SearchQuery(*month_window("2026-11"))


MESSAGE = {
    "id": "m1",
    "threadId": "t1",
    "labelIds": ["INBOX", "CATEGORY_UPDATES"],
    "snippet": "Invoice attached",
    "internalDate": "1793700000000",
    "payload": {
        "partId": "",
        "mimeType": "multipart/mixed",
        "headers": [
            {"name": "From", "value": "Billing <billing@v.test>"},
            {"name": "To", "value": "me@acme.test"},
            {"name": "Subject", "value": "Invoice 7"},
            {"name": "List-Unsubscribe", "value": "<mailto:x@v.test>"},
        ],
        "body": {"size": 0},
        "parts": [
            {"partId": "0", "mimeType": "text/plain", "filename": "", "body": {"size": 20}},
            {"partId": "1", "mimeType": "application/pdf", "filename": "INV-7.pdf",
             "body": {"size": 1234}},
        ],
    },
}


def test_gmail_search_pages_with_spam_trash_excluded():
    from invoices.mail_source import GmailMailSource

    service = ScriptedGmail(
        pages={"": {"messages": [{"id": "m1"}, {"id": "m2"}], "nextPageToken": "p2"},
               "p2": {"messages": [{"id": "m3"}, {"id": "m1"}]}},
        messages={},
    )
    ids = GmailMailSource(service, "me@acme.test").search(_q())
    assert ids == ["m1", "m2", "m3"]
    assert len(service.list_calls) == 2
    for call in service.list_calls:
        assert call["includeSpamTrash"] is False and call["userId"] == "me"
        assert call["q"] == _q().to_gmail_q()
    assert service.list_calls[1]["pageToken"] == "p2"


def test_gmail_metadata_uses_fields_masked_full_and_maps_parts():
    from invoices.mail_source import METADATA_FIELDS, GmailMailSource

    service = ScriptedGmail(pages={}, messages={"m1": MESSAGE})
    meta = GmailMailSource(service, "me@acme.test").get_metadata("m1")
    call = service.get_calls[0]
    assert call["format"] == "full" and call["fields"] == METADATA_FIELDS
    assert "data" not in METADATA_FIELDS and "attachmentId" not in METADATA_FIELDS
    assert meta.thread_id == "t1" and meta.subject == "Invoice 7"
    assert meta.from_email == "billing@v.test" and meta.has_list_unsubscribe
    assert meta.labels == ("INBOX", "CATEGORY_UPDATES")
    assert [(a.attachment_id, a.filename, a.mime, a.size) for a in meta.attachments] == [
        ("1", "INV-7.pdf", "application/pdf", 1234)]
    assert meta.date.year == 2026


def test_gmail_429_backs_off_then_succeeds():
    from invoices.mail_source import GmailMailSource

    sleeps = []
    service = ScriptedGmail(pages={"": {"messages": [{"id": "m1"}]}}, messages={},
                            errors=[_http_error(429), _http_error(429)])
    ids = GmailMailSource(service, "x", sleep=sleeps.append, backoff=1.0).search(_q())
    assert ids == ["m1"] and sleeps == [1.0, 2.0]


def test_gmail_429_three_times_is_rate_limited():
    from invoices.mail_source import GmailMailSource, MailSourceError

    sleeps = []
    service = ScriptedGmail(pages={"": {}}, messages={}, errors=[_http_error(429)] * 3)
    with pytest.raises(MailSourceError) as info:
        GmailMailSource(service, "x", sleep=sleeps.append).search(_q())
    assert info.value.reason == "rate_limited" and len(sleeps) == 2


@pytest.mark.parametrize("status, reason", [(401, "needs_reconnect"), (500, "gmail_error"),
                                            (404, "gmail_error")])
def test_gmail_errors_map_to_reasons(status, reason):
    from invoices.mail_source import GmailMailSource, MailSourceError

    service = ScriptedGmail(pages={"": {}}, messages={}, errors=[_http_error(status)])
    with pytest.raises(MailSourceError) as info:
        GmailMailSource(service, "x", sleep=lambda s: None).search(_q())
    assert info.value.reason == reason


def test_mail_source_for_real_mailbox_reauth_is_needs_reconnect(monkeypatch):
    from channels.base import ReauthRequired
    from invoices import mail_source

    monkeypatch.setenv("INBOX0_GMAIL_FAKE_DIR", "")

    def boom(db, account):
        raise ReauthRequired("revoked")

    monkeypatch.setattr("channels.gmail.store.mailbox_credentials", boom)

    class Account:
        google_email = "me@acme.test"

    with pytest.raises(mail_source.MailSourceError) as info:
        mail_source.mail_source_for(None, Account())
    assert info.value.reason == "needs_reconnect"


def test_mail_source_for_picks_fake_when_dir_set(monkeypatch):
    from invoices import mail_source

    monkeypatch.setenv("INBOX0_GMAIL_FAKE_DIR", str(FIXTURES))

    class Account:
        google_email = "tools@acme.test"

    source = mail_source.mail_source_for(None, Account())
    assert isinstance(source, mail_source.FakeMailSource)
    assert source.address == "tools@acme.test"


def test_fake_adapter_metadata_never_carries_body(tmp_path):
    from channels.gmail.adapter import FakeGmailAdapter

    adapter = FakeGmailAdapter(FIXTURES, "tools@acme.test")
    meta = adapter.message_metadata("t-002-swiftpay-receipt")
    assert "html" not in meta and "text" not in meta
    assert meta["labels"] == ["INBOX", "CATEGORY_UPDATES"]
    pdf_meta = adapter.message_metadata("t-001-cloudnine-invoice")
    size = (FIXTURES / "tools@acme.test" / "INV-7781.pdf").stat().st_size
    assert pdf_meta["attachments"] == [{"part_id": "2", "filename": "INV-7781.pdf",
                                        "mime": "application/pdf", "size": size}]


def test_fake_adapter_rejects_traversal_and_unknown(tmp_path):
    from channels.base import ChannelError
    from channels.gmail.adapter import FakeGmailAdapter

    box = tmp_path / "x@example.com"
    box.mkdir()
    (tmp_path / "secret.pdf").write_bytes(b"%PDF secret")
    (box / "m1.json").write_text(json.dumps({
        "thread_id": "t", "labels": [], "date": "2026-11-01T00:00:00Z", "from": "a@b.test",
        "to": "x@example.com", "subject": "s", "snippet": "",
        "attachments": [{"part_id": "2", "filename": "s.pdf", "mime": "application/pdf",
                         "file": "../secret.pdf"}]}))
    adapter = FakeGmailAdapter(tmp_path, "x@example.com")
    with pytest.raises(ChannelError):
        adapter.read_attachment_bytes("m1", "2")
    with pytest.raises(ChannelError):
        adapter.message_metadata("../x@example.com/m1")
    with pytest.raises(ChannelError):
        adapter.message_metadata("missing")
    with pytest.raises(ChannelError):
        FakeGmailAdapter(tmp_path, "../etc")
    with pytest.raises(ChannelError):
        FakeGmailAdapter(tmp_path, "nobody@example.com").list_message_ids()


def test_fake_source_applies_the_query(monkeypatch):
    from channels.gmail.adapter import FakeGmailAdapter
    from invoices.mail_source import FakeMailSource

    ids = FakeMailSource(FakeGmailAdapter(FIXTURES, "tools@acme.test")).search(_q())
    assert ids == ["t-001-cloudnine-invoice", "t-002-swiftpay-receipt",
                   "t-003-widgetworld-brochure", "t-004-hostly-charges",
                   "t-008-courier-receipt", "t-009-cloudnine-late-invoice"]
