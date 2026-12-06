"""Opt-in live checks against the REAL configured database and mailboxes.

Never part of the gate. Every module here skips unless its explicit opt-in env
var is set (e.g. ``INBOX0_LIVE_FINDER=1``).
"""
