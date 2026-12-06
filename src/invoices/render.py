"""HTML receipt → PDF, in memory, for one ``get_invoice_document(body=true)`` request.

spec/capabilities/invoice-finder.md › "HTML receipt → PDF": the message's
``text/html`` part (else ``text/plain`` in a ``<pre>``) is rendered with
**WeasyPrint**; remote URLs are blocked by a custom URL fetcher — only ``cid:``
inline images of the same message are embedded; a header block shows From, To,
Date and Subject. Nothing is written to disk; the PDF bytes are returned.

This module never imports ``llm`` (import-lint test): a rendering can never
reach a prompt.

**Native libraries.** WeasyPrint needs Pango/GObject/HarfBuzz/Fontconfig (the
container installs them). On macOS with Homebrew the libraries live in
``/opt/homebrew/lib`` (or ``/usr/local/lib``), which ``dlopen`` does not search
unless ``DYLD_FALLBACK_LIBRARY_PATH`` was set *before* the process started. So
:func:`_weasyprint` retries the import with bare library names resolved against
``WEASYPRINT_DLL_DIRECTORIES`` (``:``/``;``-separated) plus those Homebrew
prefixes — no environment setup is needed on a Homebrew mac.
"""

from __future__ import annotations

import html as html_lib
import logging
import os
import sys
from typing import Mapping

__all__ = ["RenderError", "render_email_pdf", "BlockedFetch"]

_HOMEBREW_LIB_DIRS = ("/opt/homebrew/lib", "/usr/local/lib")


class RenderError(RuntimeError):
    """The body could not be rendered to PDF."""


class BlockedFetch(ValueError):
    """A non-``cid:`` resource was requested — remote resources are never fetched."""


_WEASY = None

#: Loggers that would echo body fragments (invalid CSS values, blocked URLs with their tokens,
#: font/glyph detail) to the app's stdout log. Silenced permanently: a rendering never logs.
_SILENCED_LOGGERS = ("weasyprint", "weasyprint.progress", "fontTools", "fontTools.subset")


def _silence_renderer_logs() -> None:
    """Idempotent; re-applied per render because a later ``dictConfig`` can re-enable loggers."""
    for name in _SILENCED_LOGGERS:
        logger = logging.getLogger(name)
        logger.setLevel(logging.CRITICAL + 10)
        logger.propagate = False
        logger.disabled = True
        if not any(isinstance(h, logging.NullHandler) for h in logger.handlers):
            logger.addHandler(logging.NullHandler())


_silence_renderer_logs()


def _lib_dirs() -> list[str]:
    raw = os.environ.get("WEASYPRINT_DLL_DIRECTORIES", "")
    dirs = [d for d in raw.replace(";", ":").split(":") if d.strip()]
    return dirs + [d for d in _HOMEBREW_LIB_DIRS if d not in dirs]


def _weasyprint():
    """Import WeasyPrint, resolving native libs in Homebrew dirs when needed."""
    global _WEASY
    if _WEASY is not None:
        return _WEASY
    try:
        import weasyprint  # noqa: F401
    except OSError:
        for name in [m for m in sys.modules if m == "weasyprint" or m.startswith("weasyprint.")]:
            del sys.modules[name]
        import cffi

        original = cffi.FFI.dlopen

        def dlopen(self, name, flags=0):
            if isinstance(name, str) and "/" not in name:
                for directory in _lib_dirs():
                    candidate = os.path.join(directory, name)
                    if os.path.exists(candidate):
                        return original(self, candidate, flags)
            return original(self, name, flags)

        cffi.FFI.dlopen = dlopen
        try:
            import weasyprint  # noqa: F811
        except OSError as exc:
            raise RenderError(
                "WeasyPrint's native libraries (Pango) are not installed"
            ) from exc
        finally:
            cffi.FFI.dlopen = original
    import weasyprint

    _WEASY = weasyprint
    return weasyprint


def _make_fetcher(weasyprint, inline_images: Mapping[str, tuple[str, bytes]]):
    from weasyprint.urls import URLFetcher, URLFetcherResponse

    images = {str(k).strip("<>"): v for k, v in (inline_images or {}).items()}

    class CidOnlyFetcher(URLFetcher):
        """Serves ``cid:`` parts of the same message; refuses everything else."""

        blocked: list[str]

        def __init__(self) -> None:
            super().__init__(allowed_protocols=("cid",), allow_redirects=False)
            self.blocked = []

        def fetch(self, url, headers=None):  # noqa: D401 — weasyprint API
            if isinstance(url, str) and url.lower().startswith("cid:"):
                key = url[4:].strip("<>")
                if key in images:
                    mime, data = images[key]
                    return URLFetcherResponse(url, body=data, headers={"Content-Type": mime})
            self.blocked.append(str(url)[:200])
            raise BlockedFetch("blocked a non-cid resource")  # never the URL: it may carry a token

    return CidOnlyFetcher()


_HEADER_CSS = """
@page { size: A4; margin: 16mm; }
body { font-family: sans-serif; font-size: 11pt; }
.zi-hdr { border-bottom: 1px solid #999; margin-bottom: 12pt; padding-bottom: 6pt; }
.zi-hdr div { margin: 2pt 0; }
.zi-hdr b { display: inline-block; min-width: 60pt; }
pre { white-space: pre-wrap; font-family: monospace; }
"""


def _header_block(headers: Mapping[str, str]) -> str:
    rows = []
    for label in ("From", "To", "Date", "Subject"):
        value = headers.get(label.lower()) or headers.get(label) or ""
        rows.append(f"<div><b>{label}:</b> {html_lib.escape(str(value))}</div>")
    return f'<div class="zi-hdr">{"".join(rows)}</div>'


def render_email_pdf(
    *,
    html: str | None,
    text: str | None,
    headers: Mapping[str, str],
    inline_images: Mapping[str, tuple[str, bytes]] | None = None,
    fetcher_out: list | None = None,
) -> bytes:
    """Render the email (HTML, else plain text in ``<pre>``) to PDF bytes in memory.

    ``headers`` supplies From/To/Date/Subject for the header block.
    ``inline_images`` maps ``cid`` → ``(mime, bytes)`` of the same message.
    ``fetcher_out`` (tests) receives the fetcher so blocked URLs can be inspected.
    """
    if not (html and html.strip()) and not (text and text.strip()):
        raise RenderError("the message has no text/html or text/plain body")
    weasyprint = _weasyprint()
    _silence_renderer_logs()
    if html and html.strip():
        content = html
    else:
        content = f"<pre>{html_lib.escape(text or '')}</pre>"
    document = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<style>{_HEADER_CSS}</style></head><body>"
        f"{_header_block(headers)}<div class='zi-body'>{content}</div></body></html>"
    )
    fetcher = _make_fetcher(weasyprint, inline_images or {})
    if fetcher_out is not None:
        fetcher_out.append(fetcher)
    try:
        pdf = weasyprint.HTML(string=document, url_fetcher=fetcher).write_pdf()
    except Exception as exc:  # noqa: BLE001 — any renderer failure is one plain reason
        raise RenderError(f"could not render the email body: {type(exc).__name__}") from exc
    if not pdf:
        raise RenderError("the renderer produced an empty PDF")
    return bytes(pdf)
