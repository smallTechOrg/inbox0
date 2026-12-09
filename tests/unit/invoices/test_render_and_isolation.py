"""render.py (HTML/text → PDF, remote blocked, cid embedded) and the code-path isolation lint."""

from __future__ import annotations

import ast
import io
import struct
import zlib
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[3] / "src"


def _png() -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = (b"\x00" + b"\x10\x20\x30" * 2) * 2
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


HEADERS = {"from": "a@shop.test", "to": "me@acme.test", "date": "2026-11-12", "subject": "Receipt 9"}


def _text(pdf: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)


def test_html_renders_with_header_block_and_blocks_remote(monkeypatch):
    import urllib.request

    from invoices.render import render_email_pdf

    def no_network(*_a, **_k):
        raise AssertionError("remote fetch attempted")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", no_network)
    fetchers: list = []
    html = ('<p>Paid <b>INR 1,180.00</b></p><img src="https://evil.test/p.gif">'
            '<link rel="stylesheet" href="http://evil.test/s.css"><img src="cid:logo">')
    pdf = render_email_pdf(html=html, text=None, headers=HEADERS,
                           inline_images={"logo": ("image/png", _png())}, fetcher_out=fetchers)
    assert pdf.startswith(b"%PDF")
    text = _text(pdf)
    for needle in ("INR 1,180.00", "From:", "a@shop.test", "To:", "Date:", "Subject:", "Receipt 9"):
        assert needle in text
    blocked = fetchers[0].blocked
    assert any("evil.test/p.gif" in b for b in blocked)
    assert any("evil.test/s.css" in b for b in blocked)
    assert not any(b.startswith("cid:logo") for b in blocked)  # inline image was served


def test_unknown_cid_is_blocked_not_fetched():
    from invoices.render import render_email_pdf

    fetchers: list = []
    render_email_pdf(html='<img src="cid:other">hi', text=None, headers=HEADERS, fetcher_out=fetchers)
    assert fetchers[0].blocked == ["cid:other"]


def test_plain_text_goes_into_pre_and_is_escaped():
    from invoices.render import render_email_pdf

    pdf = render_email_pdf(html=None, text="Total <INR 590.00>\nThanks", headers=HEADERS)
    assert "Total <INR 590.00>" in _text(pdf)


def test_empty_body_is_a_render_error():
    from invoices.render import RenderError, render_email_pdf

    with pytest.raises(RenderError):
        render_email_pdf(html="  ", text=None, headers=HEADERS)


# ---------------------------------------------------------------------------
# import-lint: code-path isolation (architecture.md › Amendment rule 5)
# ---------------------------------------------------------------------------

DOCUMENTS = SRC / "invoices" / "documents.py"
RENDER = SRC / "invoices" / "render.py"
#: Phase 6 (architecture.md › Amendment 2): read_mail's body reader for Zer0.
MAIL_READER = SRC / "mail_access" / "reader.py"
#: The ONLY modules that may read a body or attachment bytes.
BODY_READERS = {DOCUMENTS, MAIL_READER}
#: The raw-content readers of the fake Gmail — only BODY_READERS may call them.
RAW_READERS = {"read_body", "read_attachment_bytes", "fetch_thread_body"}
#: Pre-existing Phase-1 method with a body read (no caller anywhere — asserted below).
LEGACY_BODY_READ = ("channels/gmail/adapter.py", "fetch_thread_body")


def _modules():
    for path in sorted(SRC.rglob("*.py")):
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _enclosing_functions(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _func_name(node, parents):
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node.name
    return None


def test_only_documents_calls_attachments_or_reads_bodies():
    offenders = []
    for path, tree in _modules():
        rel = path.relative_to(SRC).as_posix()
        if path in BODY_READERS:
            continue
        parents = _enclosing_functions(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            name = node.func.attr
            if name == "attachments" and not node.args and not node.keywords:
                offenders.append(f"{rel}:{node.lineno} calls .attachments()")
            if name in RAW_READERS:
                offenders.append(f"{rel}:{node.lineno} calls .{name}()")
            if name == "get":
                kw = {k.arg: k.value for k in node.keywords}
                fmt = kw.get("format")
                if (isinstance(fmt, ast.Constant) and fmt.value in ("full", "raw")
                        and "fields" not in kw):
                    where = (rel, _func_name(node, parents))
                    if where != LEGACY_BODY_READ:
                        offenders.append(f"{rel}:{node.lineno} unmasked format={fmt.value} read")
    assert offenders == [], "body/attachment reads outside the body readers:\n" + "\n".join(offenders)


def test_documents_actually_holds_the_reads():
    tree = ast.parse(DOCUMENTS.read_text(encoding="utf-8"))
    calls = {n.func.attr for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert {"attachments", "read_body", "read_attachment_bytes"} <= calls


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_mail_reader_actually_holds_the_reads():
    tree = ast.parse(MAIL_READER.read_text(encoding="utf-8"))
    calls = {n.func.attr for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert {"attachments", "read_body"} <= calls
    # read_mail never touches attachment BYTES — only text parts (attachments() serves large text parts)
    assert "read_attachment_bytes" not in calls


@pytest.mark.parametrize("path", [DOCUMENTS, RENDER, MAIL_READER], ids=["documents", "render", "mail_reader"])
def test_documents_and_render_never_import_llm(path):
    bad = {m for m in _imports(path) if m == "llm" or m.startswith("llm.") or ".llm" in m}
    assert bad == set()
    # nor transitively through the invoices / mail_access modules they import
    for module in _imports(path):
        if module.startswith(("invoices.", "mail_access.")):
            sub = SRC / (module.replace(".", "/") + ".py")
            assert not {m for m in _imports(sub) if m == "llm" or m.startswith("llm.")}, sub


def test_legacy_body_reader_has_no_caller():
    callers = []
    for path, tree in _modules():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "fetch_thread_body"):
                callers.append(f"{path}:{node.lineno}")
    assert callers == []


def test_render_never_logs_body_fragments_or_blocked_urls(caplog, capsys):
    """WeasyPrint logs invalid CSS values and blocked URLs; none of that may reach a log or stdout."""
    import logging

    # Mirror the app's routing (stdlib root → stdout at DEBUG) without rebinding the global config.
    root = logging.getLogger()
    sink = io.StringIO()
    handler = logging.StreamHandler(sink)
    stdout_handler = logging.StreamHandler()  # stderr of this test (capsys)
    old_level = root.level
    root.addHandler(handler)
    root.addHandler(stdout_handler)
    root.setLevel(logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    from invoices.render import BlockedFetch, render_email_pdf

    html = ('<p><span style="color: secretvalue123">Paid</span></p>'
            '<img src="https://tracker.example/u?token=SECRET42">')
    try:
        pdf = render_email_pdf(html=html, text=None, headers=HEADERS)
    finally:
        root.removeHandler(handler)
        root.removeHandler(stdout_handler)
        root.setLevel(old_level)
    assert pdf.startswith(b"%PDF")
    out = capsys.readouterr()
    for needle in ("secretvalue123", "SECRET42", "tracker.example"):
        for record in caplog.records:
            assert needle not in record.getMessage(), record.name
        assert needle not in caplog.text
        assert needle not in out.out
        assert needle not in out.err
        assert needle not in sink.getvalue()
    fetchers: list = []
    render_email_pdf(html=html, text=None, headers=HEADERS, fetcher_out=fetchers)
    with pytest.raises(BlockedFetch) as blocked:
        fetchers[0].fetch("https://tracker.example/u?token=SECRET42")
    assert "SECRET42" not in str(blocked.value) and "tracker.example" not in str(blocked.value)
