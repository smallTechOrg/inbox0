"""Transport (tools0 spec/mcp.md): initialize echo, ping, tools/list, notifications, GET 405, batches, bearer auth."""

from __future__ import annotations

import pytest

from tests.integration.mcp.conftest import ACCOUNT0_TOKEN, ZER0_TOKEN, rpc


@pytest.mark.parametrize("asked, answered", [("2025-06-18", "2025-06-18"), ("2025-03-26", "2025-03-26"),
                                             ("2024-11-05", "2025-06-18"), (None, "2025-06-18")])
def test_initialize_echoes_known_protocol_versions(client, asked, answered):
    params = {"capabilities": {}, "clientInfo": {"name": "zer0", "version": "1"}}
    if asked:
        params["protocolVersion"] = asked
    r = rpc(client, "initialize", params)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["protocolVersion"] == answered
    assert result["serverInfo"]["name"] == "inbox0"
    assert "tools" in result["capabilities"]
    assert r.json()["id"] == 1 and r.json()["jsonrpc"] == "2.0"


def test_notifications_initialized_is_202_without_body(client):
    r = rpc(client, "notifications/initialized", id_=None)
    assert r.status_code == 202
    assert r.content == b""


def test_ping(client):
    r = rpc(client, "ping", id_="p-1")
    assert r.json() == {"jsonrpc": "2.0", "id": "p-1", "result": {}}


def test_tools_list_has_exactly_the_read_only_tools_unfiltered(client):
    # no identity header at all: tools/list is not filtered
    for bearer in (ZER0_TOKEN, ACCOUNT0_TOKEN):
        tools = rpc(client, "tools/list", bearer=bearer).json()["result"]["tools"]
        assert [t["name"] for t in tools] == ["list_mailboxes", "find_invoices", "get_invoice_document",
                                             "search_mail", "read_mail"]
        for tool in tools:
            assert tool["annotations"] == {"readOnlyHint": True}
            assert tool["inputSchema"]["type"] == "object"
            assert tool["description"]
    by_name = {t["name"]: t for t in tools}
    assert "required" not in by_name["find_invoices"]["inputSchema"]
    assert {"from", "to", "limit"} <= set(by_name["find_invoices"]["inputSchema"]["properties"])
    assert set(by_name["get_invoice_document"]["inputSchema"]["properties"]) == {
        "mailbox", "message_id", "attachment_id", "body"}


def test_get_is_405(client):
    r = client.get("/mcp", headers={"Authorization": f"Bearer {ZER0_TOKEN}"})
    assert r.status_code == 405
    assert r.headers["allow"] == "POST"


def test_batch_is_a_json_rpc_error(client):
    batch = [{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 2, "method": "ping"}]
    r = client.post("/mcp", json=batch, headers={"Authorization": f"Bearer {ZER0_TOKEN}"})
    assert r.status_code == 400
    body = r.json()
    assert body["error"]["code"] == -32600 and "batch" in body["error"]["message"].lower()


def test_malformed_json_rpc_shapes(client):
    headers = {"Authorization": f"Bearer {ZER0_TOKEN}", "Content-Type": "application/json"}
    r = client.post("/mcp", content=b"{not json", headers=headers)
    assert r.status_code == 400 and r.json()["error"]["code"] == -32700
    r = client.post("/mcp", json={"id": 1, "method": "ping"}, headers=headers)  # no jsonrpc
    assert r.json()["error"]["code"] == -32600
    r = rpc(client, "resources/list")
    assert r.json()["error"]["code"] == -32601
    r = rpc(client, "tools/call", ["list_mailboxes"])  # type: ignore[arg-type]
    assert r.json()["error"]["code"] == -32602


def test_no_bearer_is_401_with_json_rpc_error(client):
    r = rpc(client, "ping", bearer=None)
    assert r.status_code == 401
    body = r.json()
    assert body["jsonrpc"] == "2.0" and body["error"]["code"] == -32001
    assert r.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("header", ["Bearer nope", f"Basic {ZER0_TOKEN}", f"Bearer {ZER0_TOKEN}x", "Bearer "])
def test_unknown_bearer_is_401(client, header):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Authorization": header})
    assert r.status_code == 401 and r.json()["error"]["code"] == -32001


def test_caller_with_empty_token_setting_cannot_call(client, monkeypatch):
    from config.settings import reset_settings

    monkeypatch.setenv("INBOX0_MCP_TOKEN_ACCOUNT0", "")
    reset_settings()
    assert rpc(client, "ping", bearer=ACCOUNT0_TOKEN).status_code == 401
    assert rpc(client, "ping", bearer="").status_code == 401
    assert rpc(client, "ping", bearer=ZER0_TOKEN).status_code == 200  # the other caller still works

    monkeypatch.setenv("INBOX0_MCP_TOKEN_ZER0", "   ")
    reset_settings()
    assert rpc(client, "ping", bearer=ZER0_TOKEN).status_code == 401
    assert rpc(client, "ping", bearer="   ").status_code == 401



def test_body_over_one_mib_is_413(client):
    import json as _json

    from tests.integration.mcp.conftest import ZER0_TOKEN

    padding = "x" * (1024 * 1024)
    body = _json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"pad": padding}})
    r = client.post("/mcp", content=body, headers={"Authorization": f"Bearer {ZER0_TOKEN}",
                                                    "Content-Type": "application/json"})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == -32600 and "1 MiB" in r.json()["error"]["message"]
    # just under the cap is still served
    small = _json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {"pad": "x" * 1000}})
    r = client.post("/mcp", content=small, headers={"Authorization": f"Bearer {ZER0_TOKEN}",
                                                     "Content-Type": "application/json"})
    assert r.status_code == 200 and r.json()["result"] == {}
