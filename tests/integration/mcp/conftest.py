"""Fixtures for the MCP server tests: fake Zer0 issuer, fake Gmail, stub LLM, two bearer tokens."""

from __future__ import annotations

from typing import Any

import pytest

from tests.fakes.fake_zer0 import fake_zer0  # noqa: F401
from tests.integration.invoices.support import install_stub_llm, seed_invoice_user, use_fake_gmail

ZER0_TOKEN = "mcp-test-token-zer0-" + "z" * 24
ACCOUNT0_TOKEN = "mcp-test-token-account0-" + "a" * 24
SUB = "sub-test-user-invoices"  # seed_invoice_user's zer0_sub
TENANT = "acme"
SCOPE = "inbox0:invoices.read"


@pytest.fixture
def mcp_env(monkeypatch, fake_zer0, db_session):  # noqa: F811
    from config.settings import reset_settings

    monkeypatch.setenv("INBOX0_MCP_TOKEN_ZER0", ZER0_TOKEN)
    monkeypatch.setenv("INBOX0_MCP_TOKEN_ACCOUNT0", ACCOUNT0_TOKEN)
    use_fake_gmail(monkeypatch)  # also resets settings
    reset_settings()
    install_stub_llm(monkeypatch)
    seed_invoice_user(db_session)
    return fake_zer0


@pytest.fixture
def client(mcp_env, api_client):
    return api_client


def rpc(client, method: str, params: dict[str, Any] | None = None, *, bearer: str | None = ZER0_TOKEN,
        identity: str | None = None, id_: Any = 1):
    headers = {}
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    if identity is not None:
        headers["X-Zer0-Identity"] = identity
    body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if id_ is not None:
        body["id"] = id_
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers=headers)


def call(client, name: str, args: dict[str, Any] | None = None, *, bearer: str = ZER0_TOKEN,
         identity: str | None = None) -> dict[str, Any]:
    """tools/call → the result. Refusals must be tool results, never JSON-RPC errors."""
    r = rpc(client, "tools/call", {"name": name, "arguments": args or {}}, bearer=bearer, identity=identity)
    assert r.status_code == 200, r.text
    body = r.json()
    assert "error" not in body, body
    return body["result"]


def error_text(result: dict[str, Any]) -> str:
    assert result["isError"] is True, result
    return result["structuredContent"]["error"]


def ok(result: dict[str, Any]) -> dict[str, Any]:
    import json

    assert result["isError"] is False, result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def delegated(fake, **kw) -> str:
    """account0's identity for the seeded person (act account0 + scope)."""
    kw.setdefault("act_sub", "account0")
    kw.setdefault("scope", SCOPE)
    kw.setdefault("linked", True)
    return fake.mint_identity(SUB, TENANT, **kw)


def plain(fake, **kw) -> str:
    """Zer0's own identity for the seeded person (no act)."""
    kw.setdefault("linked", True)
    return fake.mint_identity(SUB, TENANT, **kw)
