"""`/auth/zer0/*` sign-in routes (spec/capabilities/zer0-signin.md).

Skeleton: the router is mounted by `api.app` with NO prefix, so the zer0-identity
slice declares full paths here (e.g. `/auth/zer0/login`, `/auth/zer0/callback`).
"""

from fastapi import APIRouter

router = APIRouter()
