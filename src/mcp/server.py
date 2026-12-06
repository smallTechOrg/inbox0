"""`POST /mcp` JSON-RPC transport (spec/capabilities/mcp-server.md).

Skeleton: mounted by `api.app` with NO prefix; the mcp slice declares `/mcp`.
"""

from fastapi import APIRouter

router = APIRouter()
