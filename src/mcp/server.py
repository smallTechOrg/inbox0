"""``POST /mcp`` — inbox0's MCP server (spec/capabilities/mcp-server.md; transport as tools0 ``spec/mcp.md``).

Streamable HTTP, stateless, JSON responses only (no SSE, no session id), no batches. Methods: ``initialize``,
``notifications/initialized`` (202, no body), ``ping``, ``tools/list`` (unfiltered), ``tools/call``. ``GET /mcp`` → 405.

Auth, in this order:

1. **Bearer → caller.** ``Authorization: Bearer <token>`` is compared in constant time against every NON-EMPTY
   per-caller token (``INBOX0_MCP_TOKEN_ZER0`` → ``zer0``, ``INBOX0_MCP_TOKEN_ACCOUNT0`` → ``account0``). Missing or
   unknown → HTTP 401 with a JSON-RPC error. A caller whose token setting is empty cannot call.
2. **Identity on every tools/call** (no legacy mode): ``X-Zer0-Identity`` verified by
   :func:`zer0.tokens.verify_identity` (contract A + v1.1).
3. **Per-tool policy**: ``viewer``+; ``linked: false`` refused; delegated-only tools (``get_invoice_document``)
   need ``act.sub == "account0"`` AND the account0 bearer, else "Only account0 can fetch invoice documents";
   Zer0-only tools (``search_mail``, ``read_mail``) need the zer0 bearer and NO ``act``, else "Only Zer0 can search
   or read mail"; with
   ``act`` → ``act.sub`` = bearer caller and the tool's scope in ``scope``; without ``act`` → caller must be ``zer0``.

Refusals are ``isError: true`` tool results with a plain reason, never JSON-RPC errors. One structured log line per
tool call (``sub``, ``tenant``, ``caller``, ``act``, ``tool``, ``decision``, ``latency_ms``) — never a token, never
document bytes (``get_invoice_document`` logs size + sha256 only).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from mcp.tools import BY_NAME, TOOLS, CallContext, Tool, ToolError, audit_mail_refusal, audit_refusal
from observability.logging import get_logger

router = APIRouter()
log = get_logger("inbox0.mcp")

SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26")
SERVER_NAME = "inbox0"
IDENTITY_HEADER = "x-zer0-identity"
_HEADERS = {"Cache-Control": "no-store"}
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB: a JSON-RPC request never needs more

NEEDS_IDENTITY = "inbox0 needs to know who is asking: this call carried no Zer0 identity (X-Zer0-Identity)."
NO_ACCESS = "You don't have access to inbox0. Ask a Zer0 admin."
NOT_LINKED = "Link your Slack account to Zer0 first: inbox0 only serves people Zer0 has identified."
ACT_MISMATCH = "The Zer0 identity was issued for {act}, but this call was made by {caller}."
MISSING_SCOPE = "The Zer0 identity does not grant {scope}, which {tool} needs."
NOT_DELEGATED = "{caller} must call inbox0 with a delegated Zer0 identity (act + scope)."
ONLY_ACCOUNT0 = "Only account0 can fetch invoice documents"
ONLY_ZER0 = "Only Zer0 can search or read mail"
FAILED = "The tool failed unexpectedly."


# ---------------------------------------------------------------------------- bearer → caller
def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def bearer_caller(header: str) -> str | None:
    """``zer0`` / ``account0`` for a known bearer token, else None. Constant work per configured token."""
    from config.settings import get_settings

    settings = get_settings()
    scheme, _, supplied = (header or "").partition(" ")
    supplied = supplied.strip()
    if scheme.lower() != "bearer" or not supplied:
        return None
    given = _digest(supplied)
    found: str | None = None
    for caller, token in (("zer0", settings.mcp_token_zer0), ("account0", settings.mcp_token_account0)):
        token = (token or "").strip()
        if not token:  # empty setting → that caller cannot call
            continue
        if hmac.compare_digest(given, _digest(token)) and found is None:
            found = caller
    return found


# ---------------------------------------------------------------------------- JSON-RPC helpers
def _rpc_error(id_: Any, code: int, message: str, status: int = 200,
               headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}},
                        status_code=status, headers={**_HEADERS, **(headers or {})})


def _result(id_: Any, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": id_, "result": result}, headers=_HEADERS)


def tool_result(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    """``structuredContent`` + the same JSON as one text content item."""
    text = json.dumps(payload, ensure_ascii=False, default=str)
    return {"content": [{"type": "text", "text": text}], "structuredContent": json.loads(text),
            "isError": is_error}


def _error(reason: str) -> dict[str, Any]:
    return tool_result({"error": reason}, is_error=True)


class Refusal(Exception):
    def __init__(self, reason: str, decision: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.decision = decision


# ---------------------------------------------------------------------------- identity + policy
def _verify(header: str | None):
    from zer0.tokens import IdentityError, IssuerUnavailable, verify_identity

    if header is None or not header.strip():
        raise Refusal(NEEDS_IDENTITY, "refused_no_identity")
    try:
        return verify_identity(header.strip(), audience="inbox0")
    except IssuerUnavailable as exc:
        raise Refusal(exc.reason, "refused_issuer_unavailable") from None
    except IdentityError as exc:
        raise Refusal(exc.reason, "refused_invalid_identity") from None


def _authorize(identity, caller: str, tool: Tool) -> None:
    from zer0.tokens import role_at_least

    if identity.linked is False:
        raise Refusal(NOT_LINKED, "refused_unlinked")
    if not role_at_least(identity.roles, "viewer"):
        raise Refusal(NO_ACCESS, "refused_no_role")
    if identity.act_sub is not None and identity.act_sub != caller:
        raise Refusal(ACT_MISMATCH.format(act=identity.act_sub, caller=caller), "refused_act_mismatch")
    if tool.delegated_only and not (identity.act_sub == "account0" and caller == "account0"):
        # get_invoice_document: act.sub must be account0 AND the bearer must be account0's — a caller
        # delegating to itself (zer0 bearer + act.sub=zer0) never reaches document bytes.
        raise Refusal(ONLY_ACCOUNT0, "refused_delegated_only")
    if tool.zer0_only and (caller != "zer0" or identity.act_sub is not None):
        # search_mail / read_mail: the person asking Zer0 directly — never a delegated agent (mail-access.md).
        raise Refusal(ONLY_ZER0, "refused_zer0_only")
    if identity.act_sub is not None:
        if tool.scope not in identity.scopes:
            raise Refusal(MISSING_SCOPE.format(scope=tool.scope, tool=tool.name), "refused_scope")
        return
    if caller != "zer0":
        raise Refusal(NOT_DELEGATED.format(caller=caller), "refused_no_act")


def _call_tool(params: dict[str, Any], caller: str, identity_header: str | None) -> dict[str, Any]:
    """Synchronous (threadpool): identity, policy, then the tool. Always returns a tool result."""
    from db.session import create_db_session
    from zer0.users import find_user_by_zer0

    started = time.perf_counter()
    fields: dict[str, Any] = {"caller": caller, "sub": None, "tenant": None, "act": None}

    def done(result: dict[str, Any], decision: str, **extra: Any) -> dict[str, Any]:
        latency = round((time.perf_counter() - started) * 1000)
        level = log.info if decision in ("allowed", "unknown_person") else log.warning
        level("mcp_tool_call", decision=decision, latency_ms=latency, **fields, **extra)
        return result

    name = params.get("name")
    tool = BY_NAME.get(name) if isinstance(name, str) else None
    fields["tool"] = name if isinstance(name, str) else None
    if tool is None:
        return done(_error(f"Unknown tool: {name!r}"), "unknown_tool")
    args = params.get("arguments")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return done(_error("arguments must be an object"), "bad_arguments")

    try:
        identity = _verify(identity_header)
    except Refusal as refused:
        return done(_error(refused.reason), refused.decision)
    fields.update(sub=identity.sub, tenant=identity.tenant, act=identity.act_sub)

    try:
        with create_db_session() as db:
            user = None if identity.linked is False else find_user_by_zer0(db, identity.tenant, identity.sub)
            ctx = CallContext(user=user, caller=caller, act_sub=identity.act_sub)
            try:
                _authorize(identity, caller, tool)
            except Refusal as refused:
                if tool.delegated_only:
                    audit_refusal(db, ctx, args, refused.reason)
                elif tool.zer0_only:
                    audit_mail_refusal(db, ctx, tool.name, args, refused.reason)
                return done(_error(refused.reason), refused.decision)
            try:
                payload = tool.run(db, ctx, args)
            except ToolError as exc:
                return done(_error(exc.reason), "tool_error", person_known=user is not None)
            extra: dict[str, Any] = {}
            if tool.name == "get_invoice_document":
                extra = {"size": payload.get("size"), "sha256": payload.get("sha256")}
            elif tool.name == "find_invoices":
                extra = {"candidates": len(payload.get("candidates") or [])}
            elif tool.name == "search_mail":
                extra = {"results": len(payload.get("messages") or [])}
            elif tool.name == "read_mail":  # never the text itself
                extra = {"body_chars": payload.get("body_chars"), "truncated": payload.get("truncated")}
            decision = "allowed" if user is not None else "unknown_person"
            return done(tool_result(payload), decision, **extra)
    except Exception as exc:  # noqa: BLE001 — a tool failure is a tool error, never a transport error
        return done(_error(FAILED), "failed", error=type(exc).__name__)


# ---------------------------------------------------------------------------- routes
@router.get("/mcp")
def mcp_get() -> Response:
    return Response(status_code=405, headers={"Allow": "POST", **_HEADERS})


@router.post("/mcp")
async def mcp_post(request: Request) -> Response:
    from config.settings import get_settings

    caller = bearer_caller(request.headers.get("authorization", ""))
    if caller is None:
        if get_settings().mcp_callers:
            log.warning("mcp_auth_rejected", client=request.client.host if request.client else "unknown")
        return _rpc_error(None, -32001, "Unauthorized: a valid bearer token is required.", 401,
                          {"WWW-Authenticate": "Bearer"})
    body = await _read_capped(request)
    if body is None:
        return _rpc_error(None, -32600, "Request too large: the body is limited to 1 MiB", 413)
    try:
        msg = json.loads(body)
    except ValueError:
        return _rpc_error(None, -32700, "Parse error", 400)
    if isinstance(msg, list):
        return _rpc_error(None, -32600, "Invalid request: batches are not supported", 400)
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid request", 400)
    method, id_ = msg["method"], msg.get("id")
    raw_params = msg.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        if "id" not in msg:
            return Response(status_code=202, headers=_HEADERS)
        return _rpc_error(id_, -32602, "Invalid params: params must be an object")
    params = raw_params or {}
    if "id" not in msg:  # a notification (notifications/initialized, …): accepted, no body
        return Response(status_code=202, headers=_HEADERS)
    if method == "initialize":
        asked = params.get("protocolVersion")
        return _result(id_, {
            "protocolVersion": asked if asked in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": _version()},
        })
    if method == "ping":
        return _result(id_, {})
    if method == "tools/list":
        return _result(id_, {"tools": [
            {"name": t.name, "description": t.description, "inputSchema": t.input_schema,
             "annotations": {"readOnlyHint": True}}
            for t in TOOLS
        ]})
    if method == "tools/call":
        header = request.headers.get(IDENTITY_HEADER)
        return _result(id_, await run_in_threadpool(_call_tool, params, caller, header))
    return _rpc_error(id_, -32601, f"Method not found: {method}")


async def _read_capped(request: Request) -> bytes | None:
    """The request body, or None once it exceeds :data:`MAX_BODY_BYTES` (stops reading there)."""
    declared = request.headers.get("content-length", "")
    if declared.strip().isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _version() -> str:
    try:
        from api.app import VERSION

        return str(VERSION)
    except Exception:  # noqa: BLE001
        return "0"
