"""Mail search & read for Zer0 (spec/capabilities/mail-access.md; SMA-175).

* :mod:`mail_access.search` — ``search_mail``: Gmail ``q`` per connected mailbox, metadata only.
* :mod:`mail_access.reader` — ``read_mail``: one message's text (the only body read besides
  ``invoices/documents.py``; never imports ``llm``).
* :mod:`mail_access.audit`  — one ``mail_accesses`` row per call, never a body.
"""
