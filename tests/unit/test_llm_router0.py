"""router0-only client semantics (spec/architecture.md § LLM (Phase 4 / P13 change)).

No network. A scripted fake provider stands in for router0; the contract under
test: one provider, no client-side failover (router0 does it), errors surface
with accounting, settings resolve the INBOX0_LLM_* names with legacy fallbacks,
and `complete_json` (the invoice finder's entry) records an llm_calls row with
`purpose` + `routed_provider` and `run_id=None`.
"""

from __future__ import annotations

import json

import pytest

from llm.client import LLMClient
from llm.providers.base import LLMError, LLMResult
from llm.views import ClassifierView

SCHEMA = {
    "type": "object",
    "required": ["thread_id", "category", "confidence", "reason"],
    "properties": {
        "thread_id": {"type": "string"},
        "category": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string"},
    },
    "additionalProperties": True,
}


def _views(count: int) -> list[ClassifierView]:
    return [
        ClassifierView(
            thread_id=f"t-{i}",
            sender_address=f"sender{i}@example.com",
            subject=f"Subject {i}",
            snippet="hello",
        )
        for i in range(count)
    ]


def _answer(views) -> str:
    return json.dumps(
        {
            "results": [
                {
                    "thread_id": v.thread_id,
                    "category": "Newsletters",
                    "confidence": 0.9,
                    "reason": "looks like a newsletter",
                }
                for v in views
            ]
        }
    )


class FakeProvider:
    """Scripted provider: each entry is a response text or an exception."""

    def __init__(self, name: str, script: list):
        self.provider_name = name
        self._script = list(script)
        self.calls: list[dict] = []

    @property
    def name(self) -> str:
        return self.provider_name

    @property
    def default_model(self) -> str:
        return f"{self.provider_name}/model"

    async def call_model(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        step = self._script.pop(0)
        if isinstance(step, Exception):
            raise step
        return LLMResult(
            text=step,
            model=kwargs.get("model") or self.default_model,
            provider=self.provider_name,
            tokens_in=100,
            tokens_out=50,
            latency_ms=12,
            usd=0.001,
            routed_provider="anthropic",
        )


async def test_batch_is_served_by_router0_with_no_fallback_events():
    views = _views(3)
    provider = FakeProvider("router0", [_answer(views)])
    batch = await LLMClient(provider).classify_batch(
        views, instructions="classify", item_schema=SCHEMA
    )
    assert [r["thread_id"] for r in batch.results] == ["t-0", "t-1", "t-2"]
    assert batch.fallback_events == []
    assert not batch.used_fallback
    assert [c.provider for c in batch.calls] == ["router0"]
    assert batch.usage.routed_provider == "anthropic"


async def test_a_router0_failure_surfaces_as_llm_error_with_no_second_provider():
    provider = FakeProvider("router0", [LLMError("router0 down")])
    with pytest.raises(LLMError, match="router0 down"):
        await LLMClient(provider).classify_batch(
            _views(2), instructions="c", item_schema=SCHEMA, max_attempts=1
        )
    assert len(provider.calls) == 1


async def test_per_call_model_override_reaches_router0():
    provider = FakeProvider("router0", ["PONG"])
    result = await LLMClient(provider).call_model("ping", model="claude-other")
    assert result.text == "PONG"
    assert provider.calls[0]["model"] == "claude-other"


async def test_empty_batch_returns_an_empty_result_without_any_call():
    provider = FakeProvider("router0", [])
    batch = await LLMClient(provider).classify_batch(
        [], instructions="c", item_schema=SCHEMA
    )
    assert batch.results == [] and batch.missing_ids == []
    assert provider.calls == []


async def test_malformed_entries_degrade_to_missing_or_invalid_never_a_crash():
    views = _views(2)
    text = json.dumps(
        {
            "results": [
                {"thread_id": "t-0", "category": "Finance", "confidence": 0.8, "reason": "ok"},
                {"thread_id": "t-1", "category": "Finance", "confidence": 7},  # invalid
            ]
        }
    )
    provider = FakeProvider("router0", [text, text])  # retry replays the same flaw
    batch = await LLMClient(provider).classify_batch(
        views, instructions="c", item_schema=SCHEMA, max_attempts=2
    )
    assert [r["thread_id"] for r in batch.results] == ["t-0"]
    assert batch.missing_ids == ["t-1"]
    assert batch.invalid  # the malformed entry is reported, not guessed


# --- settings + wiring (no network) ---------------------------------------


_LLM_ENV = (
    "INBOX0_LLM_API_KEY",
    "AGENT_LLM_API_KEY",
    "AGENT_ROUTER0_API_KEY",
    "INBOX0_LLM_BASE_URL",
    "AGENT_ROUTER0_BASE_URL",
    "INBOX0_LLM_MODEL",
    "AGENT_ROUTER0_FALLBACK_MODEL",
)


def _settings(monkeypatch, **env):
    from config.settings import Settings

    for name in _LLM_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings(_env_file=None)


def test_defaults_are_router0_and_claude_haiku(monkeypatch):
    s = _settings(monkeypatch)
    assert s.llm_base_url == "https://api.router0.smalltech.in/v1"
    assert s.llm_model == "claude-haiku-5-5"
    assert s.has_llm_key is False


def test_new_names_win_over_legacy_names(monkeypatch):
    s = _settings(
        monkeypatch,
        INBOX0_LLM_API_KEY="new-key",
        AGENT_ROUTER0_API_KEY="old-key",
        INBOX0_LLM_BASE_URL="https://new.example/v1",
        AGENT_ROUTER0_BASE_URL="https://old.example/v1",
        INBOX0_LLM_MODEL="new-model",
        AGENT_ROUTER0_FALLBACK_MODEL="old-model",
    )
    assert (s.llm_api_key, s.llm_base_url, s.llm_model) == (
        "new-key", "https://new.example/v1", "new-model"
    )


def test_legacy_names_fill_in_even_when_an_earlier_alias_is_empty(monkeypatch):
    s = _settings(
        monkeypatch,
        INBOX0_LLM_API_KEY="",
        AGENT_LLM_API_KEY="",
        AGENT_ROUTER0_API_KEY="legacy-key",
        AGENT_ROUTER0_BASE_URL="https://legacy.example/v1",
        AGENT_ROUTER0_FALLBACK_MODEL="legacy-model",
    )
    assert s.has_llm_key
    assert s.llm_api_key == "legacy-key"
    assert s.llm_base_url == "https://legacy.example/v1"
    assert s.llm_model == "legacy-model"


def test_inbox0_llm_api_key_is_accepted(monkeypatch):
    s = _settings(monkeypatch, INBOX0_LLM_API_KEY="inbox0-key")
    assert s.llm_api_key == "inbox0-key"


def test_make_provider_builds_router0_from_settings(monkeypatch):
    from llm.client import make_provider
    from llm.providers.router0 import Router0Provider

    provider = make_provider(_settings(monkeypatch, INBOX0_LLM_API_KEY="test-key"))
    assert isinstance(provider, Router0Provider)
    assert provider.name == "router0"
    assert provider.default_model == "claude-haiku-5-5"


def test_make_provider_without_a_key_names_the_env_var(monkeypatch):
    from llm.client import make_provider

    with pytest.raises(LLMError, match="INBOX0_LLM_API_KEY"):
        make_provider(_settings(monkeypatch))


def test_nvidia_provider_is_gone():
    import importlib.util

    assert importlib.util.find_spec("llm.providers.nvidia") is None


# --- routed provider header ------------------------------------------------


class _RawResponse:
    def __init__(self, parsed, headers):
        self._parsed = parsed
        self.headers = headers

    def parse(self):
        return self._parsed


def _fake_completion(text="{}"):
    from types import SimpleNamespace

    return SimpleNamespace(
        model="claude-haiku-5-5",
        usage=SimpleNamespace(prompt_tokens=11, completion_tokens=3),
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=text, reasoning_content=None),
                finish_reason="stop",
            )
        ],
    )


async def test_x_router0_provider_header_is_captured():
    import httpx

    from llm.providers.router0 import Router0Provider

    class _Raw:
        async def create(self, **kwargs):
            return _RawResponse(
                _fake_completion('{"ok": true}'), httpx.Headers({"X-Router0-Provider": "bedrock"})
            )

    class _Completions:
        with_raw_response = _Raw()

    class _Client:
        class chat:  # noqa: N801 - mimics the openai SDK surface
            completions = _Completions()

    provider = Router0Provider(api_key="test-key", client=_Client(), max_retries=1)
    result = await provider.call_model("hi", max_tokens=8)
    assert result.provider == "router0"
    assert result.routed_provider == "bedrock"
    assert (result.tokens_in, result.tokens_out) == (11, 3)


# --- complete_json: the invoice finder's entry -----------------------------


def _seed_user(db_session):
    from db import models

    db_session.add(models.User(id="test-user-json", email="json@example.com"))
    db_session.commit()


async def test_complete_json_parses_and_records_an_invoice_finder_call(db_session):
    from db.models import LlmCall

    _seed_user(db_session)
    provider = FakeProvider("router0", ['```json\n{"verdicts": [{"id": "m1", "invoice": true}]}\n```'])
    parsed, call = await LLMClient(provider).complete_json(
        "metadata only", purpose="invoice_finder", user_id="test-user-json", run_id=None
    )
    assert parsed == {"verdicts": [{"id": "m1", "invoice": True}]}
    assert call.error is None and call.id
    row = db_session.get(LlmCall, call.id)
    assert row.purpose == "invoice_finder"
    assert row.run_id is None
    assert row.provider == "router0"
    assert row.routed_provider == "anthropic"
    assert (row.tokens_in, row.tokens_out) == (100, 50)


async def test_complete_json_non_json_reply_returns_none_and_still_records(db_session):
    from db.models import LlmCall

    _seed_user(db_session)
    provider = FakeProvider("router0", ["I am not JSON"])
    parsed, call = await LLMClient(provider).complete_json(
        "metadata only", purpose="invoice_finder", user_id="test-user-json"
    )
    assert parsed is None
    assert "not valid JSON" in call.error
    assert db_session.get(LlmCall, call.id).error


async def test_complete_json_provider_failure_never_raises(db_session):
    _seed_user(db_session)
    provider = FakeProvider("router0", [LLMError("router0 timed out")])
    parsed, call = await LLMClient(provider).complete_json(
        "metadata only", purpose="invoice_finder", user_id="test-user-json", record=False
    )
    assert parsed is None and call.id is None
    assert "router0 timed out" in call.error


async def test_complete_json_rejects_an_unknown_purpose(db_session):
    _seed_user(db_session)
    provider = FakeProvider("router0", ["{}"])
    with pytest.raises(ValueError, match="purpose"):
        await LLMClient(provider).complete_json(
            "x", purpose="marketing", user_id="test-user-json"
        )


# --- request shape (no network) --------------------------------------------


class _RecordingCompletions:
    def __init__(self, failures=()):
        self.requests = []
        self._failures = list(failures)

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        if self._failures:
            raise self._failures.pop(0)
        return _fake_completion('{"results": []}')


def _recording_client(completions):
    class _Client:
        class chat:  # noqa: N801
            pass

    _Client.chat.completions = completions
    return _Client()


async def test_router0_requests_never_carry_temperature():
    from llm.providers.router0 import Router0Provider

    completions = _RecordingCompletions()
    provider = Router0Provider(api_key="k", client=_recording_client(completions), max_retries=1)
    await provider.call_model("hi", temperature=0.7, max_tokens=8)
    assert "temperature" not in completions.requests[0]


async def test_a_rejected_json_schema_is_dropped_free_and_remembered():
    import httpx
    from openai import BadRequestError

    from llm.providers.router0 import Router0Provider

    request = httpx.Request("POST", "https://router0.test.invalid/v1/chat/completions")
    rejection = BadRequestError(
        "schema unsupported", response=httpx.Response(400, request=request), body=None
    )
    completions = _RecordingCompletions(failures=[rejection])
    provider = Router0Provider(api_key="k", client=_recording_client(completions), max_retries=1)
    schema = {"type": "object"}
    result = await provider.call_model("hi", json_schema=schema, max_tokens=8)
    assert result.attempts == 1, "dropping the schema is a request fix, not a retry"
    assert "response_format" in completions.requests[0]
    assert "response_format" not in completions.requests[1]
    await provider.call_model("again", json_schema=schema, max_tokens=8)
    assert "response_format" not in completions.requests[2], "the rejection is remembered"
