"""mail_access against a scripted Gmail service (the real-Gmail code paths; no network)."""

from __future__ import annotations

import base64

import pytest

from tests.unit.invoices.test_mail_source import ScriptedGmail, _http_error, _Req


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


class MailGmail(ScriptedGmail):
    """+ attachments().get for large text parts."""

    def __init__(self, *a, attachments=None, **kw):
        super().__init__(*a, **kw)
        self.attachment_store = attachments or {}

    def attachments(self):
        outer = self

        class _A:
            def get(self, **kwargs):
                return _Req(lambda: outer.attachment_store[kwargs["id"]])

        return _A()


FULL = {
    "id": "m1", "threadId": "t1", "labelIds": ["INBOX"], "internalDate": "1793700000000",
    "payload": {
        "mimeType": "multipart/mixed",
        "headers": [{"name": "From", "value": "AWS <billing@aws.test>"}, {"name": "To", "value": "me@x.test"},
                    {"name": "Cc", "value": "fin@x.test"}, {"name": "Subject", "value": "Your bill"}],
        "parts": [
            {"partId": "0", "mimeType": "multipart/alternative", "filename": "", "parts": [
                {"partId": "0.0", "mimeType": "text/plain", "filename": "", "body": {"attachmentId": "big-text"}},
                {"partId": "0.1", "mimeType": "text/html", "filename": "", "body": {"data": _b64("<p>HTML</p>")}},
            ]},
            {"partId": "1", "mimeType": "application/pdf", "filename": "bill.pdf",
             "body": {"attachmentId": "pdf-bytes", "size": 999}},
        ],
    },
}


def test_gmail_searcher_passes_query_and_paging():
    from mail_access.search import _GmailSearcher

    svc = MailGmail({"": {"messages": [{"id": "a"}, {"id": "b"}], "nextPageToken": "P2"},
                     "P2": {"messages": [{"id": "c"}]}}, {})
    searcher = _GmailSearcher(svc, "me@x.test", sleep=lambda s: None)
    assert searcher.page("from:aws", 2, None)[:2] == (["a", "b"], "P2")
    assert searcher.page("from:aws", 2, "P2")[:2] == (["c"], None)
    assert svc.list_calls[0] == {"userId": "me", "q": "from:aws", "includeSpamTrash": False, "maxResults": 2}
    assert svc.list_calls[1]["pageToken"] == "P2"


def test_read_gmail_prefers_plain_text_even_when_served_as_attachment(monkeypatch):
    import mail_access.reader as reader

    svc = MailGmail({}, {"m1": FULL}, attachments={"big-text": {"data": _b64("Plain body")},
                                                   "pdf-bytes": {"data": _b64("%PDF-never-read")}})
    monkeypatch.setattr(reader, "gmail_service_for", lambda db, account: svc)
    msg = reader._read_gmail(None, None, "m1")
    assert msg["text"] == "Plain body" and msg["html"] == "<p>HTML</p>"
    assert (msg["from"], msg["cc"], msg["subject"]) == ("AWS <billing@aws.test>", "fin@x.test", "Your bill")
    assert msg["attachments"] == [{"filename": "bill.pdf", "mime": "application/pdf", "size": 999}]
    assert svc.get_calls == [{"userId": "me", "id": "m1", "format": "full"}]


@pytest.mark.parametrize("status, reason", [(404, "not found"), (500, "Gmail could not return")])
def test_read_mail_gmail_errors_are_plain_and_audited(monkeypatch, db_session, status, reason):
    import mail_access.reader as reader
    from config.settings import reset_settings
    from db.models import MailAccess
    from mail_access.audit import MailAccessRefused
    from tests.integration.invoices.support import TOOLS, USER_ID, seed_invoice_user

    monkeypatch.setenv("INBOX0_GMAIL_FAKE_DIR", "")
    reset_settings()
    seed_invoice_user(db_session)
    svc = MailGmail({}, {}, errors=[_http_error(status)] * 3)
    monkeypatch.setattr(reader, "gmail_service_for", lambda db, account: svc)
    monkeypatch.setattr("time.sleep", lambda s: None)
    with pytest.raises(MailAccessRefused) as exc:
        reader.read_mail(db_session, USER_ID, mailbox=TOOLS, message_id="m1", caller="zer0", act_sub=None)
    assert reason in exc.value.reason
    row = db_session.query(MailAccess).one()
    assert row.outcome == ("refused" if status == 404 else "error") and reason in row.reason


def test_missing_google_client_id_is_a_per_mailbox_error_not_a_crash(monkeypatch, db_session):
    """Prod regression (2026-12-09): INBOX0_GOOGLE_CLIENT_ID unset → 'The tool failed unexpectedly'."""
    import channels.gmail.oauth as oauth
    from config.settings import reset_settings
    from mail_access.audit import MailAccessFailed
    from mail_access.reader import read_mail
    from mail_access.search import search_mail
    from security.crypto import TokenCipher
    from tests.integration.invoices.support import TOOLS, USER_ID, seed_invoice_user

    monkeypatch.setenv("INBOX0_GMAIL_FAKE_DIR", "")
    reset_settings()
    seed_invoice_user(db_session, mailboxes=(TOOLS,))
    from db.models import GmailAccount

    acct = db_session.query(GmailAccount).one()
    acct.refresh_token_encrypted = TokenCipher().encrypt("refresh-token")
    db_session.commit()

    def unconfigured(*a, **k):
        raise oauth.OAuthConfigError("INBOX0_GOOGLE_CLIENT_ID is not set — add it to .env")

    monkeypatch.setattr(oauth, "google_oauth_config", unconfigured)
    result = search_mail(db_session, USER_ID, query="from:x", caller="zer0", act_sub=None)
    assert result["mailboxes"] == [{"address": TOOLS, "searched": False, "results": 0,
                                    "error": "oauth_unconfigured"}]
    with pytest.raises(MailAccessFailed) as exc:
        read_mail(db_session, USER_ID, mailbox=TOOLS, message_id="m1", caller="zer0", act_sub=None)
    assert "not configured" in exc.value.reason
