"""get_invoice_document: exact bytes, body → PDF, refusals, audit, and the never-persisted scan."""

from __future__ import annotations

import base64
import hashlib
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.integration.invoices.support import (
    ADMIN,
    BODY_MARKER,
    FIXTURE_DIR,
    MARKER,
    TOOLS,
    USER_ID,
    expected_hashes,
    install_stub_llm,
    seed_invoice_user,
    use_fake_gmail,
)

REPO_DATA_DIR = Path(__file__).resolve().parents[3] / "data"


@pytest.fixture
def found(monkeypatch, db_session):
    """A completed 2026-11 find for the invoice user (fake Gmail + stub LLM)."""
    from invoices.finder import find_invoices

    use_fake_gmail(monkeypatch)
    seed_invoice_user(db_session)
    install_stub_llm(monkeypatch)
    return find_invoices(db_session, USER_ID, month="2026-11", caller="account0", act_sub="account0")


def _get(db, **kwargs):
    from invoices.documents import get_invoice_document

    kwargs.setdefault("caller", "account0")
    kwargs.setdefault("act_sub", "account0")
    return get_invoice_document(db, USER_ID, **kwargs)


def _fetch_rows(db):
    from db.models import DocumentFetch

    db.expire_all()
    return db.query(DocumentFetch).order_by(DocumentFetch.fetched_at).all()


def _snapshot(root: Path) -> dict[str, float]:
    if not root.exists():
        return {}
    return {str(p): p.stat().st_mtime for p in root.rglob("*") if p.is_file()}


def test_attachment_bytes_exact_audited_and_never_persisted(found, db_session, tmp_path, _isolated_db):
    data_before = _snapshot(REPO_DATA_DIR)
    tmp_before = _snapshot(tmp_path)

    result = _get(db_session, mailbox=TOOLS, message_id="t-001-cloudnine-invoice", attachment_id="2")

    fixture = (FIXTURE_DIR / TOOLS / "INV-7781.pdf").read_bytes()
    assert base64.b64decode(result["data_base64"]) == fixture
    assert result["sha256"] == expected_hashes()[f"{TOOLS}/INV-7781.pdf"]
    assert result["sha256"] == hashlib.sha256(fixture).hexdigest()
    assert result == {
        "filename": "INV-7781.pdf", "mime": "application/pdf", "size": len(fixture),
        "sha256": result["sha256"], "data_base64": result["data_base64"],
        "rendered_from_body": False, "source": "attachment", "link_host": None,
    }
    rows = _fetch_rows(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert (row.outcome, row.part, row.caller, row.act_sub) == ("ok", "2", "account0", "account0")
    assert (row.source, row.link_host) == ("attachment", None)
    assert (row.size_bytes, row.sha256, row.mime) == (len(fixture), result["sha256"], "application/pdf")

    # --- the scan: no DB column, no file under the data dir / tmp DB dir holds the bytes
    db_session.commit()
    needles = [MARKER, fixture[:64], result["data_base64"][:64].encode(),
               base64.b64encode(MARKER)]
    if _isolated_db.dialect.name == "postgresql":
        # Postgres mode: scan every row of every table (the DB is not a tmp file).
        from sqlalchemy import text

        from db.models import Base

        with _isolated_db.connect() as conn:
            for table in Base.metadata.sorted_tables:
                for row in conn.execute(text(f'SELECT * FROM "{table.name}"')):
                    blob = repr(tuple(row)).encode("utf-8", "backslashreplace")
                    for needle in needles:
                        assert needle not in blob, f"document bytes found in table {table.name}"
    _isolated_db.dispose()
    for path in [p for p in tmp_path.rglob("*") if p.is_file()]:
        blob = path.read_bytes()
        for needle in needles:
            assert needle not in blob, f"document bytes found in {path}"
    if _isolated_db.dialect.name == "sqlite":
        db_file = Path(str(_isolated_db.url).replace("sqlite:///", ""))
        assert db_file.exists()
    new_tmp = set(_snapshot(tmp_path)) - set(tmp_before)
    assert all(Path(p).name.startswith("test.db") for p in new_tmp), new_tmp
    data_after = _snapshot(REPO_DATA_DIR)
    changed = {p for p, m in data_after.items() if data_before.get(p) != m}
    for path in changed:
        blob = Path(path).read_bytes()
        assert MARKER not in blob and fixture[:64] not in blob, f"bytes leaked into {path}"


def test_image_attachment_from_second_mailbox(found, db_session):
    result = _get(db_session, mailbox=ADMIN, message_id="a-002-cleaning-bill", attachment_id="2")
    assert result["mime"] == "image/png"
    assert result["sha256"] == expected_hashes()[f"{ADMIN}/cleaning-bill-nov.png"]


def test_html_receipt_body_renders_to_pdf_with_amount(found, db_session, monkeypatch):
    import urllib.request

    from pypdf import PdfReader

    def no_network(*_a, **_k):
        raise AssertionError("rendering must never fetch a remote URL")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", no_network)
    result = _get(db_session, mailbox=TOOLS, message_id="t-002-swiftpay-receipt", body=True)
    pdf = base64.b64decode(result["data_base64"])
    assert pdf.startswith(b"%PDF")
    assert result["rendered_from_body"] is True and result["mime"] == "application/pdf"
    assert result["filename"] == "t-002-swiftpay-receipt.pdf"
    assert result["sha256"] == hashlib.sha256(pdf).hexdigest() and result["size"] == len(pdf)
    text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    assert "1,180.00" in text
    assert "Payment received" in text  # header block subject / body heading
    assert "receipts@swiftpay.test" in text  # header block From
    assert (result["source"], result["link_host"]) == ("body_render", None)
    row = _fetch_rows(db_session)[-1]
    assert (row.outcome, row.part, row.size_bytes) == ("ok", "body", len(pdf))
    assert (row.source, row.link_host) == ("body_render", None)
    # the rendered text never lands in the DB
    db_session.expire_all()
    from db.models import DocumentFetch

    assert BODY_MARKER not in repr([vars(r) for r in db_session.query(DocumentFetch).all()])


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"mailbox": TOOLS, "message_id": "t-003-widgetworld-brochure", "attachment_id": "2"},
         "not an invoice candidate"),
        ({"mailbox": TOOLS, "message_id": "t-005-old-invoice", "attachment_id": "2"},
         "not an invoice candidate"),
        ({"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "attachment_id": "9"},
         "not one of this candidate's"),
        ({"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "attachment_id": "2",
          "body": True}, "exactly one"),
        ({"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice"}, "exactly one"),
        ({"mailbox": TOOLS, "message_id": "t-001-cloudnine-invoice", "body": True},
         "email-body receipt"),
        ({"mailbox": ADMIN, "message_id": "t-001-cloudnine-invoice", "attachment_id": "2"},
         "not an invoice candidate"),
    ],
)
def test_refusals_are_audited(found, db_session, kwargs, reason):
    from invoices.documents import DocumentRefused

    with pytest.raises(DocumentRefused) as info:
        _get(db_session, **kwargs)
    assert reason in info.value.reason
    rows = _fetch_rows(db_session)
    assert len(rows) == 1 and rows[0].outcome == "refused" and rows[0].reason == info.value.reason
    assert rows[0].sha256 is None


def test_candidate_older_than_24h_is_refused(found, db_session):
    from db.models import InvoiceCandidate
    from invoices.documents import DocumentRefused

    for row in db_session.query(InvoiceCandidate).all():
        row.created_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=25)
    db_session.commit()
    with pytest.raises(DocumentRefused, match="last 24 hours"):
        _get(db_session, mailbox=TOOLS, message_id="t-001-cloudnine-invoice", attachment_id="2")


def test_other_users_candidate_is_refused(found, db_session):
    from invoices.documents import DocumentRefused, get_invoice_document

    seed_invoice_user(db_session, user_id="test-user-mallory", mailboxes=())
    with pytest.raises(DocumentRefused, match="not an invoice candidate"):
        get_invoice_document(db_session, "test-user-mallory", mailbox=TOOLS,
                             message_id="t-001-cloudnine-invoice", attachment_id="2",
                             caller="account0", act_sub="account0")


@pytest.mark.parametrize(
    "attachment, reason",
    [
        ({"attachment_id": "2", "filename": "x.pdf", "mime": "application/zip", "size": 10},
         "Only PDF and image"),
        ({"attachment_id": "2", "filename": "x.gif", "mime": "image/gif", "size": 10},
         "Only PDF and image"),
        ({"attachment_id": "2", "filename": "big.pdf", "mime": "application/pdf",
          "size": 15_000_001}, "larger than 15 MB"),
    ],
)
def test_bad_mime_or_oversize_is_refused(found, db_session, attachment, reason):
    from db.models import InvoiceCandidate
    from invoices.documents import DocumentRefused

    row = db_session.query(InvoiceCandidate).filter_by(message_id="t-001-cloudnine-invoice").one()
    row.attachments_json = [attachment]
    db_session.commit()
    with pytest.raises(DocumentRefused, match=reason):
        _get(db_session, mailbox=TOOLS, message_id="t-001-cloudnine-invoice", attachment_id="2")
    assert _fetch_rows(db_session)[-1].outcome == "refused"


def test_actual_bytes_over_cap_are_refused(found, db_session, monkeypatch):
    import invoices.documents as documents
    from invoices.documents import DocumentRefused

    from db.models import InvoiceCandidate

    # metadata claims a small size; the real bytes are bigger than the cap
    row = db_session.query(InvoiceCandidate).filter_by(message_id="t-001-cloudnine-invoice").one()
    row.attachments_json = [dict(row.attachments_json[0], size=50)]
    db_session.commit()
    monkeypatch.setattr(documents, "MAX_BYTES", 100)
    with pytest.raises(DocumentRefused, match="larger than 15 MB"):
        _get(db_session, mailbox=TOOLS, message_id="t-001-cloudnine-invoice", attachment_id="2")
    row = _fetch_rows(db_session)[-1]
    assert row.outcome == "refused" and row.size_bytes > 100 and row.sha256 is None


def test_disconnected_mailbox_is_refused(found, db_session):
    from db.models import GmailAccount
    from invoices.documents import DocumentRefused

    db_session.query(GmailAccount).filter_by(google_email=TOOLS).delete()
    db_session.commit()
    with pytest.raises(DocumentRefused, match="no longer connected"):
        _get(db_session, mailbox=TOOLS, message_id="t-001-cloudnine-invoice", attachment_id="2")


def test_missing_file_is_an_error_outcome(found, db_session, monkeypatch, tmp_path):
    import shutil

    from invoices.documents import DocumentFetchError

    root = tmp_path / "copy"
    shutil.copytree(FIXTURE_DIR, root)
    (root / TOOLS / "INV-7781.pdf").unlink()
    use_fake_gmail(monkeypatch, root)
    with pytest.raises(DocumentFetchError):
        _get(db_session, mailbox=TOOLS, message_id="t-001-cloudnine-invoice", attachment_id="2")
    assert _fetch_rows(db_session)[-1].outcome == "error"


def test_unexpected_failure_still_writes_an_error_row(found, db_session, monkeypatch):
    import invoices.documents as documents
    from invoices.documents import DocumentFetchError

    def boom(*_a, **_k):
        raise KeyError("internal detail")

    monkeypatch.setattr(documents, "_read_attachment", boom)
    with pytest.raises(DocumentFetchError) as exc:
        _get(db_session, mailbox=TOOLS, message_id="t-001-cloudnine-invoice", attachment_id="2")
    assert str(exc.value) == "The document could not be fetched (KeyError)"
    row = _fetch_rows(db_session)[-1]
    assert row.outcome == "error" and row.reason == "The document could not be fetched (KeyError)"
    assert "internal detail" not in row.reason


# ---------------------------------------------------------------------------
# Real-Gmail branch (scripted googleapiclient service; no network)
# ---------------------------------------------------------------------------


class _Req:
    def __init__(self, value):
        self.value = value

    def execute(self):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class _ScriptedGmail:
    def __init__(self, message, attachments):
        self.message = message
        self.attachment_store = attachments
        self.calls: list[tuple[str, dict]] = []

    def users(self):
        return self

    def messages(self):
        return self

    def attachments(self):
        return _Attachments(self)

    def get(self, **kwargs):
        self.calls.append(("messages.get", kwargs))
        return _Req(self.message)


class _Attachments:
    def __init__(self, parent):
        self.parent = parent

    def get(self, **kwargs):
        self.parent.calls.append(("attachments.get", kwargs))
        data = self.parent.attachment_store[kwargs["id"]]
        return _Req({"data": base64.urlsafe_b64encode(data).decode().rstrip("=")})


def _real_candidate(db, *, body_candidate=False):
    from db.models import InvoiceCandidate, InvoiceFindRun

    seed_invoice_user(db, mailboxes=("real@example.com",))
    run = InvoiceFindRun(user_id=USER_ID, month="2026-11", window_from=datetime(2026, 10, 27),
                         window_to=datetime(2026, 12, 16), caller="account0", mailboxes_json=[])
    db.add(run)
    db.flush()
    db.add(InvoiceCandidate(
        user_id=USER_ID, find_run_id=run.id, mailbox="real@example.com", message_id="gm1",
        thread_id="gt1", subject="Payment received", from_addr="shop@shop.test",
        to_addrs="real@example.com", body_candidate=body_candidate,
        attachments_json=[] if body_candidate else
        [{"attachment_id": "1", "filename": "INV-9.pdf", "mime": "application/pdf", "size": 30}]))
    db.commit()


def test_real_gmail_attachment_resolves_fresh_attachment_id(monkeypatch, db_session):
    import invoices.documents as documents

    monkeypatch.setenv("INBOX0_GMAIL_FAKE_DIR", "")
    _real_candidate(db_session)
    pdf = b"%PDF-1.4 real gmail bytes " + MARKER
    service = _ScriptedGmail(
        message={"id": "gm1", "payload": {"partId": "", "mimeType": "multipart/mixed", "parts": [
            {"partId": "0", "mimeType": "text/plain", "filename": "", "body": {"size": 3}},
            {"partId": "1", "mimeType": "application/pdf", "filename": "INV-9.pdf",
             "body": {"size": len(pdf), "attachmentId": "FRESH-ID"}}]}},
        attachments={"FRESH-ID": pdf},
    )
    monkeypatch.setattr(documents, "gmail_service_for", lambda db, account: service)
    result = _get(db_session, mailbox="real@example.com", message_id="gm1", attachment_id="1")
    assert base64.b64decode(result["data_base64"]) == pdf
    assert ("attachments.get", {"userId": "me", "messageId": "gm1", "id": "FRESH-ID"}) in service.calls


def test_real_gmail_body_with_inline_cid_image(monkeypatch, db_session):
    import invoices.documents as documents

    monkeypatch.setenv("INBOX0_GMAIL_FAKE_DIR", "")
    _real_candidate(db_session, body_candidate=True)
    html = '<p>Paid INR 777.00</p><img src="cid:logo123">'
    png = (FIXTURE_DIR / ADMIN / "cleaning-bill-nov.png").read_bytes()
    service = _ScriptedGmail(
        message={"id": "gm1", "payload": {"mimeType": "multipart/related", "parts": [
            {"partId": "0", "mimeType": "text/html", "filename": "",
             "body": {"data": base64.urlsafe_b64encode(html.encode()).decode()}},
            {"partId": "1", "mimeType": "image/png", "filename": "logo.png",
             "headers": [{"name": "Content-ID", "value": "<logo123>"}],
             "body": {"attachmentId": "IMG"}}]}},
        attachments={"IMG": png},
    )
    monkeypatch.setattr(documents, "gmail_service_for", lambda db, account: service)
    result = _get(db_session, mailbox="real@example.com", message_id="gm1", body=True)
    from pypdf import PdfReader

    text = PdfReader(io.BytesIO(base64.b64decode(result["data_base64"]))).pages[0].extract_text()
    assert "INR 777.00" in text
    assert any(c[0] == "attachments.get" and c[1]["id"] == "IMG" for c in service.calls)


def test_real_gmail_needs_reconnect_is_error_outcome(monkeypatch, db_session):
    import invoices.documents as documents
    from invoices.documents import DocumentFetchError
    from invoices.mail_source import MailSourceError

    monkeypatch.setenv("INBOX0_GMAIL_FAKE_DIR", "")
    _real_candidate(db_session)

    def reauth(db, account):
        raise MailSourceError("needs_reconnect")

    monkeypatch.setattr(documents, "gmail_service_for", reauth)
    with pytest.raises(DocumentFetchError, match="Reconnect"):
        _get(db_session, mailbox="real@example.com", message_id="gm1", attachment_id="1")
    assert _fetch_rows(db_session)[-1].outcome == "error"


# ---------------------------------------------------------------------------
# Hosted invoice link (Stripe) for body candidates — fake fetcher, no network
# ---------------------------------------------------------------------------

STRIPE_PDF = b"%PDF-1.7\nZIFIXTURE-STRIPE-RECEIPT-PDF\n%%EOF"
TRACK = "https://click.swiftpay.test/ls/click?upn=TRACKTOKEN77"
RECEIPT = "https://pay.stripe.com/receipts/invoices/CAcaSECRETRECEIPT?s=ap"


def _with_receipt_link(monkeypatch, tmp_path, href=TRACK):
    """A copy of the fake Gmail fixtures whose Swiftpay receipt links its hosted receipt ("here")."""
    import json
    import shutil

    root = tmp_path / "fake_gmail_links"
    shutil.copytree(FIXTURE_DIR, root)
    path = root / TOOLS / "t-002-swiftpay-receipt.json"
    msg = json.loads(path.read_text(encoding="utf-8"))
    msg["html"] = msg["html"].replace(
        "<p>Thank you", f'<p>You can view your receipt <a href="{href}">here</a>.</p><p>Thank you')
    path.write_text(json.dumps(msg), encoding="utf-8")
    use_fake_gmail(monkeypatch, root)


def stripe_fetcher(final=RECEIPT, pdf=STRIPE_PDF, ctype="application/pdf"):
    from invoices.hosted_link import HttpResponse, pdf_url

    calls = []

    def fetch(url, *, read_body, max_bytes, timeout):
        calls.append((url, read_body))
        if url == TRACK:
            return HttpResponse(302, {"location": final})
        if url == pdf_url(final):
            return HttpResponse(200, {"content-type": ctype}, pdf)
        raise ConnectionError("unexpected url")

    fetch.calls = calls
    return fetch


def test_body_candidate_follows_tracking_link_to_stripe_pdf(found, db_session, monkeypatch, tmp_path, caplog):
    import logging

    import invoices.hosted_link as hosted_link

    caplog.set_level(logging.DEBUG)
    _with_receipt_link(monkeypatch, tmp_path)
    fetcher = stripe_fetcher()
    monkeypatch.setattr(hosted_link, "FETCHER", fetcher)
    result = _get(db_session, mailbox=TOOLS, message_id="t-002-swiftpay-receipt", body=True)
    assert base64.b64decode(result["data_base64"]) == STRIPE_PDF
    assert (result["source"], result["link_host"]) == ("hosted_link", "pay.stripe.com")
    assert result["rendered_from_body"] is False and result["mime"] == "application/pdf"
    assert result["filename"] == "t-002-swiftpay-receipt.pdf"
    assert result["sha256"] == hashlib.sha256(STRIPE_PDF).hexdigest()
    assert fetcher.calls[0] == (TRACK, False)
    row = _fetch_rows(db_session)[-1]
    assert (row.outcome, row.part, row.source, row.link_host) == ("ok", "body", "hosted_link", "pay.stripe.com")
    # no URL / token in the audit or the logs
    from db.models import DocumentFetch

    db_session.expire_all()
    dump = repr([vars(r) for r in db_session.query(DocumentFetch).all()]) + caplog.text
    for secret in ("TRACKTOKEN77", "CAcaSECRETRECEIPT", "https://", BODY_MARKER):
        assert secret not in dump


@pytest.mark.parametrize("fetcher_kwargs", [
    {"final": "https://evil.example/receipts/x"},
    {"ctype": "text/html"},
    {"pdf": b"<html>login</html>"},
], ids=["non-allowlisted-host", "non-pdf-type", "no-pdf-magic"])
def test_hosted_link_failure_falls_back_to_body_render(found, db_session, monkeypatch, tmp_path, fetcher_kwargs):
    import invoices.hosted_link as hosted_link

    _with_receipt_link(monkeypatch, tmp_path)
    monkeypatch.setattr(hosted_link, "FETCHER", stripe_fetcher(**fetcher_kwargs))
    result = _get(db_session, mailbox=TOOLS, message_id="t-002-swiftpay-receipt", body=True)
    assert (result["source"], result["link_host"], result["rendered_from_body"]) == ("body_render", None, True)
    assert base64.b64decode(result["data_base64"]).startswith(b"%PDF")
    assert base64.b64decode(result["data_base64"]) != STRIPE_PDF
    row = _fetch_rows(db_session)[-1]
    assert (row.outcome, row.source, row.link_host) == ("ok", "body_render", None)


def test_attachment_request_never_follows_links(found, db_session, monkeypatch, tmp_path):
    import invoices.hosted_link as hosted_link

    _with_receipt_link(monkeypatch, tmp_path)
    fetcher = stripe_fetcher()
    monkeypatch.setattr(hosted_link, "FETCHER", fetcher)
    result = _get(db_session, mailbox=TOOLS, message_id="t-001-cloudnine-invoice", attachment_id="2")
    assert result["source"] == "attachment" and fetcher.calls == []
