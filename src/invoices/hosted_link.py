"""Hosted invoice link → PDF, for one ``get_invoice_document(body=true)`` request.

spec/capabilities/invoice-finder.md › "Hosted invoice link" and spec/architecture.md ›
Privacy Boundary › Amendment rule 4a. A receipt email without an attachment (e.g. Figma's
Stripe receipt) often links to the hosted Stripe receipt through a click-tracking redirect.
:func:`fetch_hosted_pdf` gets that PDF, or returns ``None`` so the caller falls back to
rendering the HTML body:

* links come from ``<a href>`` of the HTML the caller already read; only ``https``;
  an anchor already on the allowlist first, then anchors whose text matches
  ``here|invoice|receipt|download|view``; links mentioning ``unsubscribe`` are never
  followed; at most :data:`MAX_LINKS` are tried;
* redirects are followed **manually** (≤ :data:`MAX_HOPS`, ``https`` only, no cookies or
  auth, a GET whose body is never read — only ``Location``) until the URL is allowlisted:
  ``pay.stripe.com/receipts/…`` or ``invoice.stripe.com/i/…`` (the page itself is not
  fetched);
* the PDF is requested at ``<url path>/pdf`` (query kept); its redirects may only stay
  on allowlisted hosts or ``*.stripe.com``; the answer must be ``application/pdf`` with
  ``%PDF`` magic, ≤ :data:`MAX_BYTES`, within :data:`TIMEOUT_S`.

Logs carry the host and the outcome only — never a URL (URLs carry tokens). This module
never imports ``llm`` (import-lint test) and stores nothing.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Callable, Mapping
from urllib.parse import urljoin, urlsplit, urlunsplit

__all__ = [
    "FetchTooLarge",
    "HttpResponse",
    "HostedPdf",
    "candidate_links",
    "fetch_hosted_pdf",
    "httpx_fetcher",
    "pdf_url",
    "FETCHER",
]

log = logging.getLogger("inbox0.invoices.hosted_link")

MAX_HOPS = 5
MAX_LINKS = 3
MAX_BYTES = 15 * 1000 * 1000  # same cap as documents.MAX_BYTES
TIMEOUT_S = 20.0
_REDIRECTS = {301, 302, 303, 307, 308}
#: host → required path prefix for the resolved (final) link
ALLOWLIST: dict[str, str] = {"pay.stripe.com": "/receipts/", "invoice.stripe.com": "/i/"}
#: hosts the PDF download may redirect to (besides the allowlist)
PDF_HOST_SUFFIX = ".stripe.com"
_PREFERRED = re.compile(r"\b(?:here|invoices?|receipts?|download|view)\b", re.IGNORECASE)
_UNSUBSCRIBE = re.compile(r"unsubscribe", re.IGNORECASE)
_SAFE_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,96}\.pdf$", re.IGNORECASE)
_USER_AGENT = "inbox0-invoice-fetch/1.0"


class FetchTooLarge(Exception):
    """The response body is larger than the allowed size."""


@dataclass
class HttpResponse:
    status: int
    headers: Mapping[str, str]  # lower-case names
    body: bytes = b""


@dataclass
class HostedPdf:
    data: bytes = field(repr=False)
    host: str
    filename: str | None = None


#: ``fetcher(url, *, read_body, max_bytes, timeout) -> HttpResponse``; must never follow
#: redirects, send cookies or auth, and must not read the body when ``read_body`` is false.
Fetcher = Callable[..., HttpResponse]


# ---------------------------------------------------------------------------- the real fetcher
def httpx_fetcher(url: str, *, read_body: bool, max_bytes: int, timeout: float, transport=None) -> HttpResponse:
    """One GET, no redirect auto-follow, a fresh cookie-less client, no env auth/proxies (``trust_env=False``)."""
    import httpx

    deadline = time.monotonic() + timeout
    with httpx.Client(
        follow_redirects=False,
        timeout=timeout,
        trust_env=False,
        transport=transport,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/pdf, */*;q=0.5"},
    ) as client:
        with client.stream("GET", url) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            if not read_body or resp.status_code in _REDIRECTS:
                return HttpResponse(resp.status_code, headers)
            declared = headers.get("content-length", "")
            if declared.isdigit() and int(declared) > max_bytes:
                raise FetchTooLarge()
            buf = bytearray()
            for chunk in resp.iter_bytes():
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise FetchTooLarge()
                if time.monotonic() > deadline:
                    raise TimeoutError("download exceeded the time budget")
            return HttpResponse(resp.status_code, headers, bytes(buf))


#: The default fetcher (the test suite swaps it for one that refuses — no network in tests).
FETCHER: Fetcher = httpx_fetcher


# ---------------------------------------------------------------------------- link choice
class _Anchors(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.anchors: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self._flush()
            self._href = (dict(attrs).get("href") or "").strip()
            self._text = []

    def handle_endtag(self, tag):
        if tag.lower() == "a":
            self._flush()

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def _flush(self) -> None:
        if self._href is not None:
            self.anchors.append((self._href, " ".join("".join(self._text).split())))
        self._href, self._text = None, []

    def close(self) -> None:
        super().close()
        self._flush()


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _is_https(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    # userinfo in the URL would be credentials — never sent
    return parts.scheme.lower() == "https" and bool(parts.hostname) and "@" not in parts.netloc


def _allowlisted(url: str) -> bool:
    if not _is_https(url):
        return False
    prefix = ALLOWLIST.get(_host(url))
    return prefix is not None and urlsplit(url).path.startswith(prefix)


def _pdf_host_ok(url: str) -> bool:
    host = _host(url)
    return _is_https(url) and (host in ALLOWLIST or host.endswith(PDF_HOST_SUFFIX))


def candidate_links(html: str | None) -> list[str]:
    """At most :data:`MAX_LINKS` https links worth trying: allowlisted first, then preferred anchor text."""
    if not html:
        return []
    parser = _Anchors()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 — malformed HTML → whatever was parsed
        pass
    direct: list[str] = []
    preferred: list[str] = []
    for href, text in parser.anchors:
        if not _is_https(href) or _UNSUBSCRIBE.search(href) or _UNSUBSCRIBE.search(text):
            continue
        if _allowlisted(href):
            direct.append(href)
        elif _PREFERRED.search(text):
            preferred.append(href)
        # any other anchor is never followed: a GET on an arbitrary link can have side effects
    out: list[str] = []
    for href in direct + preferred:
        if href not in out:
            out.append(href)
    return out[:MAX_LINKS]


def pdf_url(url: str) -> str:
    """``<scheme://host/path>/pdf?<query>`` (idempotent when the path already ends in ``/pdf``)."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if not path.endswith("/pdf"):
        path += "/pdf"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


# ---------------------------------------------------------------------------- resolution + download
class _Fail(Exception):
    def __init__(self, outcome: str, host: str = "") -> None:
        super().__init__(outcome)
        self.outcome, self.host = outcome, host


def _resolve(url: str, fetcher: Fetcher) -> str:
    """Follow redirects (bodies unread) until the URL is allowlisted; the allowlisted page is not fetched."""
    seen: set[str] = set()
    hops = 0
    while True:
        if not _is_https(url):
            raise _Fail("not_https", _host(url))
        if _allowlisted(url):
            return url
        if url in seen:
            raise _Fail("redirect_loop", _host(url))
        if hops >= MAX_HOPS:
            raise _Fail("too_many_hops", _host(url))
        seen.add(url)
        resp = fetcher(url, read_body=False, max_bytes=0, timeout=TIMEOUT_S)
        location = resp.headers.get("location")
        if resp.status not in _REDIRECTS or not location:
            raise _Fail("not_allowlisted", _host(url))
        url = urljoin(url, location.strip())
        hops += 1


def _filename(headers: Mapping[str, str]) -> str | None:
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', headers.get("content-disposition", ""), re.I)
    if not match:
        return None
    name = match.group(1).strip().replace("\\", "/").rsplit("/", 1)[-1]
    return name if _SAFE_FILENAME.match(name) else None


def _download(url: str, fetcher: Fetcher) -> HttpResponse:
    seen: set[str] = set()
    for _ in range(MAX_HOPS + 1):
        if not _pdf_host_ok(url):
            raise _Fail("pdf_host_refused", _host(url))
        if url in seen:
            raise _Fail("redirect_loop", _host(url))
        seen.add(url)
        resp = fetcher(url, read_body=True, max_bytes=MAX_BYTES, timeout=TIMEOUT_S)
        location = resp.headers.get("location")
        if resp.status in _REDIRECTS and location:
            url = urljoin(url, location.strip())
            continue
        if resp.status != 200:
            raise _Fail(f"http_{resp.status}", _host(url))
        mime = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        if mime != "application/pdf" or not resp.body.startswith(b"%PDF"):
            raise _Fail("not_pdf", _host(url))
        if len(resp.body) > MAX_BYTES:
            raise _Fail("too_large", _host(url))
        return resp
    raise _Fail("too_many_hops", _host(url))


def fetch_hosted_pdf(html: str | None, *, fetcher: Fetcher | None = None) -> HostedPdf | None:
    """The hosted invoice PDF behind the body's links, or ``None`` (caller renders the body). Never raises."""
    fetch = fetcher or FETCHER
    try:
        links = candidate_links(html)
    except Exception:  # noqa: BLE001
        links = []
    if not links:
        log.info("hosted_link outcome=no_link")
        return None
    for link in links:
        try:
            final = _resolve(link, fetch)
            resp = _download(pdf_url(final), fetch)
        except _Fail as exc:
            log.info("hosted_link outcome=%s host=%s", exc.outcome, exc.host or "-")
            continue
        except FetchTooLarge:
            log.info("hosted_link outcome=too_large")
            continue
        except Exception as exc:  # noqa: BLE001 — network/timeout/anything: fall back; the message may hold a URL
            log.info("hosted_link outcome=fetch_error error=%s", type(exc).__name__)
            continue
        host = _host(final)
        log.info("hosted_link outcome=ok host=%s size=%d", host, len(resp.body))
        return HostedPdf(data=resp.body, host=host, filename=_filename(resp.headers))
    return None
