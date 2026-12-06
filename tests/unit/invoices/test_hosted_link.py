"""hosted_link.py — follow a body's hosted-invoice link (Stripe) to its PDF, no network.

spec/capabilities/invoice-finder.md › "Hosted invoice link": manual redirects (≤ 5 hops,
https, intermediate bodies unread), allowlisted final host, PDF at ``<url>/pdf``, strict
PDF checks, host-only logging, anything else → ``None`` (the caller falls back to rendering).
"""

from __future__ import annotations

import logging

import httpx
import pytest

PDF = b"%PDF-1.7\n stripe receipt bytes \n%%EOF"
TRACK = "https://click.figma.com/ls/click?upn=SECRETTOKEN123"
RECEIPT = "https://pay.stripe.com/receipts/invoices/CAcaFwoVYWNjdF9TRUNSRVQ?s=ap"
RECEIPT_PDF = "https://pay.stripe.com/receipts/invoices/CAcaFwoVYWNjdF9TRUNSRVQ/pdf?s=ap"
FILES = "https://files.stripe.com/links/MDB8YWNjdF9TRUNSRVQ"


def _figma_html(href: str = TRACK) -> str:
    return (
        '<html><body><a href="https://www.figma.com/">Figma</a>'
        "<p>Your payment of $15.00 was received. You can view your receipt "
        f'<a href="{href}">here</a>.</p>'
        '<a href="https://click.figma.com/unsub?u=X">Unsubscribe</a></body></html>'
    )


class FakeFetcher:
    """url → (status, headers, body); records every call (url, read_body)."""

    def __init__(self, routes: dict[str, tuple[int, dict, bytes]]):
        self.routes = routes
        self.calls: list[tuple[str, bool]] = []

    def __call__(self, url, *, read_body, max_bytes, timeout):
        from invoices.hosted_link import FetchTooLarge, HttpResponse

        self.calls.append((url, read_body))
        if url not in self.routes:
            raise ConnectionError("no route")
        status, headers, body = self.routes[url]
        if read_body and len(body) > max_bytes:
            raise FetchTooLarge()
        return HttpResponse(status, {k.lower(): v for k, v in headers.items()}, body if read_body else b"")


def _redirect(to: str):
    return (302, {"Location": to}, b"<html>tracking page body</html>")


def _pdf(body: bytes = PDF, ctype: str = "application/pdf", **extra):
    return (200, {"Content-Type": ctype, **extra}, body)


def _run(html, fetcher):
    from invoices.hosted_link import fetch_hosted_pdf

    return fetch_hosted_pdf(html, fetcher=fetcher)


# ---------------------------------------------------------------------------- happy path
def test_tracking_redirect_to_pay_stripe_is_followed_and_pdf_fetched(caplog):
    caplog.set_level(logging.DEBUG)
    fetcher = FakeFetcher({TRACK: _redirect(RECEIPT), RECEIPT_PDF: _redirect(FILES), FILES: _pdf(
        **{"Content-Disposition": 'attachment; filename="Receipt-2148-4573.pdf"'})})
    got = _run(_figma_html(), fetcher)
    assert got is not None
    assert got.data == PDF and got.host == "pay.stripe.com"
    assert got.filename == "Receipt-2148-4573.pdf"
    # the tracking hop's body is never read; the Stripe page itself is never fetched
    assert fetcher.calls == [(TRACK, False), (RECEIPT_PDF, True), (FILES, True)]
    # logs carry host + outcome only, never a URL or a token
    text = caplog.text
    assert "pay.stripe.com" in text
    for secret in ("SECRETTOKEN123", "CAcaFwoV", "MDB8", "https://", "upn="):
        assert secret not in text


def test_direct_invoice_stripe_link_needs_no_hop():
    url = "https://invoice.stripe.com/i/acct_1ABC/live_YWNjdA?s=ap"
    fetcher = FakeFetcher({"https://invoice.stripe.com/i/acct_1ABC/live_YWNjdA/pdf?s=ap": _pdf()})
    got = _run(f'<a href="{url}">Download invoice</a>', fetcher)
    assert got is not None and got.host == "invoice.stripe.com" and got.data == PDF
    assert got.filename is None  # no Content-Disposition → the caller names it


# ---------------------------------------------------------------------------- refusals → None
def test_non_allowlisted_final_host_is_refused_and_its_page_never_read():
    fetcher = FakeFetcher({TRACK: _redirect("https://evil.example/receipts/x"),
                           "https://evil.example/receipts/x": (200, {"Content-Type": "text/html"}, b"page")})
    assert _run(_figma_html(), fetcher) is None
    assert all(read is False for _url, read in fetcher.calls)


def test_stripe_host_with_wrong_path_is_not_allowlisted():
    fetcher = FakeFetcher({TRACK: _redirect("https://pay.stripe.com/login"),
                           "https://pay.stripe.com/login": (200, {}, b"")})
    assert _run(_figma_html(), fetcher) is None
    assert not any(url.endswith("/pdf") for url, _ in fetcher.calls)


def test_lookalike_host_is_not_allowlisted():
    fetcher = FakeFetcher({TRACK: _redirect("https://pay.stripe.com.evil.example/receipts/x")})
    assert _run(_figma_html(), fetcher) is None


def test_redirect_loop_falls_back():
    a, b = "https://t.example/a", "https://t.example/b"
    fetcher = FakeFetcher({TRACK: _redirect(a), a: _redirect(b), b: _redirect(a)})
    assert _run(_figma_html(), fetcher) is None
    assert len(fetcher.calls) <= 6


def test_more_than_five_hops_falls_back():
    hops = [f"https://t.example/{i}" for i in range(7)]
    routes = {TRACK: _redirect(hops[0])}
    routes.update({hops[i]: _redirect(hops[i + 1]) for i in range(6)})
    routes[hops[6]] = _redirect(RECEIPT)
    fetcher = FakeFetcher(routes)
    assert _run(_figma_html(), fetcher) is None
    assert len(fetcher.calls) == 5  # TRACK + 4 more hops, then the 5-hop cap stops it


def test_exactly_five_hops_is_accepted():
    hops = [f"https://t.example/{i}" for i in range(4)]
    routes = {TRACK: _redirect(hops[0]), hops[3]: _redirect(RECEIPT), RECEIPT_PDF: _pdf()}
    routes.update({hops[i]: _redirect(hops[i + 1]) for i in range(3)})
    got = _run(_figma_html(), FakeFetcher(routes))
    assert got is not None and got.host == "pay.stripe.com"


def test_http_link_is_refused_without_any_request():
    fetcher = FakeFetcher({})
    assert _run(_figma_html(TRACK.replace("https://", "http://")), fetcher) is None
    assert fetcher.calls == []


def test_redirect_to_http_is_refused():
    fetcher = FakeFetcher({TRACK: _redirect(RECEIPT.replace("https://", "http://"))})
    assert _run(_figma_html(), fetcher) is None
    assert fetcher.calls == [(TRACK, False)]


def test_pdf_download_redirect_off_stripe_is_refused():
    fetcher = FakeFetcher({TRACK: _redirect(RECEIPT), RECEIPT_PDF: _redirect("https://cdn.example/x.pdf"),
                           "https://cdn.example/x.pdf": _pdf()})
    assert _run(_figma_html(), fetcher) is None
    assert ("https://cdn.example/x.pdf", True) not in fetcher.calls


@pytest.mark.parametrize("response", [
    _pdf(ctype="text/html; charset=utf-8"),
    _pdf(body=b"<html>not a pdf</html>"),
    (404, {"Content-Type": "application/pdf"}, PDF),
    _pdf(body=b""),
], ids=["html-content-type", "no-pdf-magic", "404", "empty"])
def test_non_pdf_content_falls_back(response):
    fetcher = FakeFetcher({TRACK: _redirect(RECEIPT), RECEIPT_PDF: response})
    assert _run(_figma_html(), fetcher) is None


def test_oversize_pdf_is_refused(monkeypatch):
    import invoices.hosted_link as hosted_link

    monkeypatch.setattr(hosted_link, "MAX_BYTES", 20)
    fetcher = FakeFetcher({TRACK: _redirect(RECEIPT), RECEIPT_PDF: _pdf()})
    assert _run(_figma_html(), fetcher) is None


def test_network_error_falls_back():
    def broken(url, **_):
        raise httpx.ConnectTimeout("timed out")

    assert _run(_figma_html(), broken) is None


def test_no_html_or_no_links_is_none():
    fetcher = FakeFetcher({})
    assert _run(None, fetcher) is None
    assert _run("<p>Paid INR 1,180.00</p>", fetcher) is None
    assert fetcher.calls == []


# ---------------------------------------------------------------------------- link choice
def test_anchor_preference_order_and_three_link_cap():
    from invoices.hosted_link import candidate_links

    html = (
        '<a href="https://a.example/1">Home</a>'
        '<a href="https://a.example/2">Download your invoice</a>'
        '<a href="mailto:x@y.test">mail</a>'
        '<a href="https://a.example/3">View receipt</a>'
        '<a href="http://a.example/4">here</a>'
        '<a href="https://a.example/5"><span>click </span><b>here</b></a>'
        '<a href="https://a.example/6">Receipt again</a>'
        '<a href="https://a.example/2">Download your invoice</a>'
        '<a href="https://a.example/unsubscribe?x=1">View preferences</a>'
        '<a href="https://pay.stripe.com/receipts/invoices/T">Stripe</a>'
        '<a href="https://a.example/7">Somewhere else</a>'
    )
    # an anchor already on the allowlist needs no third-party hop → first; then preferred text, document order
    assert candidate_links(html) == [
        "https://pay.stripe.com/receipts/invoices/T", "https://a.example/2", "https://a.example/3",
    ]
    assert candidate_links(html.replace("pay.stripe.com", "b.example")) == [
        "https://a.example/2", "https://a.example/3", "https://a.example/5",
    ]


def test_non_preferred_anchor_only_when_already_allowlisted():
    from invoices.hosted_link import candidate_links

    html = ('<a href="https://a.example/track">Account</a>'
            '<a href="https://pay.stripe.com/receipts/invoices/T?s=ap">Stripe</a>')
    assert candidate_links(html) == ["https://pay.stripe.com/receipts/invoices/T?s=ap"]


def test_first_link_failing_tries_the_next():
    other = "https://click.example/2"
    html = f'<a href="https://click.example/1">here</a><a href="{other}">View receipt</a>'
    fetcher = FakeFetcher({"https://click.example/1": (200, {}, b""), other: _redirect(RECEIPT),
                           RECEIPT_PDF: _pdf()})
    got = _run(html, fetcher)
    assert got is not None and got.data == PDF


def test_pdf_url_appends_to_path_and_keeps_query():
    from invoices.hosted_link import pdf_url

    assert pdf_url(RECEIPT) == RECEIPT_PDF
    assert pdf_url("https://invoice.stripe.com/i/acct_1/live_2/") == "https://invoice.stripe.com/i/acct_1/live_2/pdf"
    assert pdf_url("https://invoice.stripe.com/i/acct_1/live_2/pdf?s=ap") == (
        "https://invoice.stripe.com/i/acct_1/live_2/pdf?s=ap")


# ---------------------------------------------------------------------------- the real httpx fetcher
def test_httpx_fetcher_sends_no_cookies_or_auth_and_never_auto_follows():
    from invoices.hosted_link import FetchTooLarge, httpx_fetcher

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/hop":
            return httpx.Response(302, headers={"Location": "https://pay.stripe.com/receipts/x",
                                                "Set-Cookie": "sid=SECRET; Path=/"}, content=b"tracking")
        return httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=PDF)

    transport = httpx.MockTransport(handler)
    hop = httpx_fetcher("https://t.example/hop", read_body=False, max_bytes=100, timeout=20, transport=transport)
    assert hop.status == 302 and hop.headers["location"] == "https://pay.stripe.com/receipts/x"
    assert hop.body == b""
    assert len(seen) == 1  # no auto-follow
    doc = httpx_fetcher("https://t.example/hop2", read_body=True, max_bytes=100, timeout=20, transport=transport)
    assert doc.body == PDF
    for request in seen:
        assert "cookie" not in request.headers and "authorization" not in request.headers
    with pytest.raises(FetchTooLarge):
        httpx_fetcher("https://t.example/big", read_body=True, max_bytes=5, timeout=20, transport=transport)


def test_suite_default_fetcher_never_touches_the_network(_no_hosted_link_network):
    """tests/conftest.py swaps the default fetcher for one that refuses — a body test can never go online."""
    import invoices.hosted_link as hosted_link

    assert hosted_link.FETCHER is _no_hosted_link_network
    assert hosted_link.fetch_hosted_pdf(_figma_html()) is None
    assert _no_hosted_link_network.calls == [TRACK]


def test_http_client_loggers_never_log_urls_at_info():
    """httpx logs full request URLs (Stripe receipt tokens) at INFO; logging setup must mute it."""
    import logging

    from observability.logging import configure_logging

    configure_logging("INFO", force=True)
    for name in ("httpx", "httpcore"):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO)
