"""Hard timeouts: a stalled provider is impossible by construction.

An earlier build hung on a provider — a slowly-streaming model ran far past the
httpx read timeout. These tests stall the transport at the SDK boundary and
assert the `asyncio.wait_for` deadline cuts the router0 call off within budget.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from llm.client import LLMClient
from llm.providers.base import LLMError
from llm.providers.router0 import Router0Provider


class _StallingCompletions:
    async def create(self, **kwargs):
        await asyncio.sleep(3600)  # a provider that never answers


class _StallingClient:
    class chat:  # noqa: N801 - mimics the openai SDK surface
        completions = _StallingCompletions()


def _stalling_router0(timeout_s: float = 0.2) -> Router0Provider:
    return Router0Provider(
        api_key="test-key",
        default_model="claude-haiku-5-5",
        timeout_s=timeout_s,
        max_retries=1,
        client=_StallingClient(),
    )


@pytest.mark.timeout(10)
async def test_a_stalled_router0_call_is_cut_off_at_the_hard_deadline():
    provider = Router0Provider(
        api_key="test-key",
        default_model="claude-haiku-5-5",
        timeout_s=0.2,
        max_retries=1,
        client=_StallingClient(),
    )
    started = time.monotonic()
    with pytest.raises(LLMError):
        await provider.call_model("hello", max_tokens=16)
    assert time.monotonic() - started < 5.0


@pytest.mark.timeout(10)
async def test_a_stalled_router0_batch_fails_fast_through_the_client():
    client = LLMClient(_stalling_router0(0.2))
    started = time.monotonic()
    with pytest.raises(LLMError):
        await client.call_model("ping", max_tokens=8)
    assert time.monotonic() - started < 5.0


def test_missing_api_key_fails_fast_with_the_env_var_name():
    with pytest.raises(LLMError, match="INBOX0_LLM_API_KEY"):
        Router0Provider(api_key="", default_model="m")
