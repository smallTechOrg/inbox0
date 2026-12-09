"""Reuse the MCP fixtures (fake Zer0 issuer, fake Gmail with tools@ + admin@, two bearers)."""

from tests.fakes.fake_zer0 import fake_zer0  # noqa: F401
from tests.integration.mcp.conftest import client, mcp_env  # noqa: F401
