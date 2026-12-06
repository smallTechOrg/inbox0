"""Regenerate the fake Gmail fixture mailboxes (deterministic; output is committed).

    uv run python tests/fixtures/fake_gmail/_generate.py

Format (spec/architecture.md § Invoice finder — shared with account0's P14
fixtures): ``<dir>/<mailbox>/<message_id>.json`` = ``{thread_id, labels, date,
from, to, subject, snippet, html?, text?, attachments: [{part_id, filename,
mime, file}]}`` with ``file`` relative to ``<dir>/<mailbox>/``.

Fictional company "Acme" (``acme.test``); every counterparty uses a ``.test``
domain. Also writes ``expected_2026-11.json`` (what a find for 2026-11 must
return; read by tests/e2e/p13/mailboxes-invoices.spec.ts) and
``expected_2026-11.sha256.json`` (attachment path → sha256).
"""

from __future__ import annotations

import hashlib
import json
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOOLS = "tools@acme.test"
ADMIN = "admin@acme.test"

#: Distinctive byte sequence embedded in every fixture document — the scan test
#: searches the DB / data dir for it after a fetch.
MARKER = "ZIFIXTURE-7Q9X2-NOT-PERSISTED"


def make_pdf(lines: list[str]) -> bytes:
    """A tiny valid one-page PDF with an uncompressed text layer."""

    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    text_ops = ["BT", "/F1 12 Tf", "14 TL", "50 790 Td"]
    for line in lines + [MARKER]:
        text_ops.append(f"({esc(line)}) Tj T*")
    text_ops.append("ET")
    stream = "\n".join(text_ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def make_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """A tiny valid PNG (solid colour) with the marker in a tEXt chunk."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    row = b"\x00" + bytes(rgb) * width
    raw = row * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"tEXt", b"Comment\x00" + MARKER.encode())
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


RECEIPT_HTML = """<html><body style="font-family: sans-serif">
<img src="https://tracker.swiftpay.test/open.gif" width="1" height="1" alt="">
<h1>Payment received</h1>
<p>Hi Acme Tools Pvt Ltd,</p>
<p>We received your payment of <strong>INR 1,180.00</strong> for order SP-55120
(Cloud backup plan, November 2026). Rs. 1,000.00 + GST 180.00.</p>
<table><tr><td>Receipt no.</td><td>SP-55120</td></tr>
<tr><td>Amount paid</td><td>INR 1,180.00</td></tr>
<tr><td>Paid on</td><td>12 Nov 2026</td></tr></table>
<p>Thank you — Swiftpay Payments</p>
<p>Marker: ZIFIXTURE-BODY-RECEIPT-55120</p>
</body></html>"""

# (mailbox, message_id, message json without attachments, [(part_id, filename, mime, file, bytes)])
MESSAGES: list[tuple[str, str, dict, list]] = [
    # --- tools@acme.test -------------------------------------------------
    (
        TOOLS,
        "t-001-cloudnine-invoice",
        {
            "thread_id": "th-t-001",
            "labels": ["INBOX", "CATEGORY_UPDATES"],
            "date": "2026-11-03T10:15:00+05:30",
            "from": "Cloudnine Billing <billing@cloudnine.test>",
            "to": TOOLS,
            "subject": "Invoice INV-7781 for November 2026",
            "snippet": "Please find attached invoice INV-7781 for your Cloudnine server plan. Amount due INR 23,600.00.",
            "text": "Invoice INV-7781 attached. Amount due INR 23,600.00.",
        },
        [("2", "INV-7781.pdf", "application/pdf", "INV-7781.pdf",
          make_pdf(["Cloudnine Hosting", "TAX INVOICE INV-7781", "Billed to: Acme Tools Pvt Ltd",
                    "Period: November 2026", "Total: INR 23,600.00"]))],
    ),
    (
        TOOLS,
        "t-002-swiftpay-receipt",
        {
            "thread_id": "th-t-002",
            "labels": ["INBOX", "CATEGORY_UPDATES"],
            "date": "2026-11-12T18:40:00+05:30",
            "from": "Swiftpay Receipts <receipts@swiftpay.test>",
            "to": TOOLS,
            "subject": "Payment received — your receipt for order SP-55120",
            "snippet": "Payment received: INR 1,180.00 from Acme Tools Pvt Ltd. Receipt no. SP-55120.",
            "html": RECEIPT_HTML,
            "text": "Payment received: INR 1,180.00. Receipt no. SP-55120.",
        },
        [],
    ),
    (
        TOOLS,
        "t-003-widgetworld-brochure",
        {
            "thread_id": "th-t-003",
            "labels": ["INBOX", "CATEGORY_PROMOTIONS"],
            "date": "2026-11-07T09:00:00+05:30",
            "from": "WidgetWorld News <news@widgetworld.test>",
            "to": TOOLS,
            "subject": "New in November: the WidgetWorld product brochure",
            "snippet": "Discover our new range of industrial widgets — download the attached product brochure. Unsubscribe anytime.",
            "html": "<p>Our November product brochure is attached. Enjoy 10% off.</p>",
        },
        [("2", "WidgetWorld-Product-Brochure-2026.pdf", "application/pdf",
          "WidgetWorld-Product-Brochure-2026.pdf",
          make_pdf(["WidgetWorld", "Product brochure 2026", "Industrial widgets catalogue"]))],
    ),
    (
        TOOLS,
        "t-004-hostly-charges",
        {
            "thread_id": "th-t-004",
            "labels": ["INBOX"],
            "date": "2026-11-05T08:30:00+05:30",
            "from": "Hostly Accounts <accounts@hostly.test>",
            "to": TOOLS,
            "subject": "Your Hostly subscription charges for November 2026",
            "snippet": "Amount payable INR 4,720.00 (incl. 18% tax) for your November subscription, due 15 Dec 2026.",
            "text": "Your November subscription charges are attached. Amount payable INR 4,720.00.",
        },
        [("2", "HST-2026-11-0042.pdf", "application/pdf", "HST-2026-11-0042.pdf",
          make_pdf(["Hostly", "Subscription charges November 2026", "Amount payable INR 4,720.00"]))],
    ),
    (
        TOOLS,
        "t-005-old-invoice",
        {
            "thread_id": "th-t-005",
            "labels": ["INBOX"],
            "date": "2026-09-20T11:00:00+05:30",
            "from": "Cloudnine Billing <billing@cloudnine.test>",
            "to": TOOLS,
            "subject": "Invoice INV-7702 for September 2026",
            "snippet": "Please find attached invoice INV-7702 for September.",
        },
        [("2", "INV-7702.pdf", "application/pdf", "INV-7702.pdf",
          make_pdf(["Cloudnine Hosting", "TAX INVOICE INV-7702", "Period: September 2026"]))],
    ),
    (
        TOOLS,
        "t-006-spam-invoice",
        {
            "thread_id": "th-t-006",
            "labels": ["SPAM"],
            "date": "2026-11-09T02:00:00+05:30",
            "from": "Accounts Dept <pay-now@scam.test>",
            "to": TOOLS,
            "subject": "Invoice #99812 overdue — pay immediately",
            "snippet": "Your invoice is overdue. Open the attachment.",
        },
        [("2", "invoice-99812.pdf", "application/pdf", "invoice-99812.pdf",
          make_pdf(["Not a real invoice"]))],
    ),
    (
        TOOLS,
        "t-007-lunch",
        {
            "thread_id": "th-t-007",
            "labels": ["INBOX"],
            "date": "2026-11-14T13:00:00+05:30",
            "from": "Ravi <ravi@acme.test>",
            "to": TOOLS,
            "subject": "Lunch on Friday?",
            "snippet": "Shall we try the new place near the office on Friday?",
            "text": "Shall we try the new place near the office on Friday?",
        },
        [],
    ),
    (
        TOOLS,
        "t-008-courier-receipt",
        {
            "thread_id": "th-t-008",
            "labels": ["INBOX"],
            "date": "2026-10-29T16:20:00+05:30",
            "from": "QuickShip Couriers <support@quickship.test>",
            "to": TOOLS,
            "subject": "Your shipment booking R-3321",
            "snippet": "Booking confirmed. Your receipt is attached for INR 590.00.",
        },
        [("2", "receipt-R-3321.png", "image/png", "receipt-R-3321.png", make_png(4, 3, (200, 30, 30)))],
    ),
    (
        TOOLS,
        "t-009-cloudnine-late-invoice",
        {
            "thread_id": "th-t-009",
            "labels": ["INBOX"],
            "date": "2026-12-10T10:00:00+05:30",
            "from": "Cloudnine Billing <billing@cloudnine.test>",
            "to": TOOLS,
            "subject": "Invoice INV-7790 — November bandwidth overage",
            "snippet": "Invoice INV-7790 for November bandwidth overage is attached. Amount due INR 2,360.00.",
        },
        [("2", "INV-7790.pdf", "application/pdf", "INV-7790.pdf",
          make_pdf(["Cloudnine Hosting", "TAX INVOICE INV-7790", "November bandwidth overage",
                    "Total: INR 2,360.00"]))],
    ),
    # --- admin@acme.test -------------------------------------------------
    (
        ADMIN,
        "a-001-sales-invoice-sent",
        {
            "thread_id": "th-a-001",
            "labels": ["SENT"],
            "date": "2026-11-20T15:00:00+05:30",
            "from": f"Acme Admin <{ADMIN}>",
            "to": "Globex Purchases <purchases@globex.test>",
            "subject": "Tax Invoice ACME/2026-27/118 — November supplies",
            "snippet": "Please find our tax invoice ACME/2026-27/118 for November supplies, INR 1,18,000.00.",
            "text": "Please find our tax invoice attached.",
        },
        [("2", "ACME-INV-118.pdf", "application/pdf", "ACME-INV-118.pdf",
          make_pdf(["Acme Tools Pvt Ltd", "TAX INVOICE ACME/2026-27/118", "Bill to: Globex Ltd",
                    "Total: INR 1,18,000.00"]))],
    ),
    (
        ADMIN,
        "a-002-cleaning-bill",
        {
            "thread_id": "th-a-002",
            "labels": ["INBOX"],
            "date": "2026-11-28T11:30:00+05:30",
            "from": "Sparkle Cleaning <ops@sparkleclean.test>",
            "to": ADMIN,
            "subject": "Bill for office cleaning — November 2026",
            "snippet": "Attached is the bill for November office cleaning, INR 8,260.00.",
        },
        [("2", "cleaning-bill-nov.png", "image/png", "cleaning-bill-nov.png", make_png(5, 4, (30, 120, 200)))],
    ),
    (
        ADMIN,
        "a-003-trashed-invoice",
        {
            "thread_id": "th-a-003",
            "labels": ["TRASH"],
            "date": "2026-11-15T09:00:00+05:30",
            "from": "Old Vendor <billing@oldvendor.test>",
            "to": ADMIN,
            "subject": "Invoice OV-12 (duplicate)",
            "snippet": "Duplicate invoice, please ignore.",
        },
        [("2", "OV-12.pdf", "application/pdf", "OV-12.pdf", make_pdf(["Duplicate invoice OV-12"]))],
    ),
    (
        ADMIN,
        "a-004-meeting-invite",
        {
            "thread_id": "th-a-004",
            "labels": ["INBOX"],
            "date": "2026-11-18T10:00:00+05:30",
            "from": "Priya <priya@acme.test>",
            "to": ADMIN,
            "subject": "Quarterly review meeting",
            "snippet": "Invitation: Quarterly review, 25 Nov 2026 at 11:00.",
        },
        [("2", "invite.ics", "text/calendar", "invite.ics",
          b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n")],
    ),
]

#: Expected candidates of a 2026-11 find (default window 5/15, Asia/Kolkata).
EXPECTED = {
    TOOLS: [
        "t-001-cloudnine-invoice",  # rule (INV- filename + subject)
        "t-002-swiftpay-receipt",  # llm receipt → body_candidate
        "t-004-hostly-charges",  # llm invoice (no keyword anywhere)
        "t-008-courier-receipt",  # rule (receipt png), 29 Oct = inside days_before
        "t-009-cloudnine-late-invoice",  # rule, 10 Dec = inside days_after
    ],
    ADMIN: ["a-001-sales-invoice-sent", "a-002-cleaning-bill"],  # rule (sent) + rule (bill png)
}


def main() -> None:
    subjects: list[str] = []
    hashes: dict[str, str] = {}
    by_id = {}
    for mailbox, message_id, message, attachments in MESSAGES:
        box = ROOT / mailbox
        box.mkdir(parents=True, exist_ok=True)
        entries = []
        for part_id, filename, mime, file, data in attachments:
            (box / file).write_bytes(data)
            entries.append({"part_id": part_id, "filename": filename, "mime": mime, "file": file})
            hashes[f"{mailbox}/{file}"] = hashlib.sha256(data).hexdigest()
        doc = dict(message)
        doc["attachments"] = entries
        (box / f"{message_id}.json").write_text(
            json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        by_id[(mailbox, message_id)] = message
    for mailbox, ids in EXPECTED.items():
        subjects.extend(by_id[(mailbox, mid)]["subject"] for mid in ids)
    expected = {
        "mailboxes": {mailbox: len(ids) for mailbox, ids in EXPECTED.items()},
        "subjects": subjects,
        "message_ids": EXPECTED,
    }
    (ROOT / "expected_2026-11.json").write_text(
        json.dumps(expected, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (ROOT / "expected_2026-11.sha256.json").write_text(
        json.dumps(dict(sorted(hashes.items())), indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
