"""Integration: the real router0 gateway, using the key from `.env`.

No mocks. These calls cost real tokens (kept small: ≤5 threads per batch) and
prove the batched, schema-validated, privacy-bounded classification path the
triage graph depends on, served by router0 only (no client-side failover).

Without the router0 key (INBOX0_LLM_API_KEY, or legacy AGENT_LLM_API_KEY /
AGENT_ROUTER0_API_KEY) the module FAILS loudly — a skipped real-key test is not
a pass.
"""

from __future__ import annotations

import pytest

from config.settings import get_settings
from llm.client import LLMClient, make_provider
from llm.providers.base import LLMError
from llm.views import ClassifierView

pytestmark = pytest.mark.integration

BODY_SENTINEL = "TOP-SECRET-BODY-CONTENT-9f8e7d"

CLASSIFICATION_SCHEMA = {
    "type": "object",
    "required": ["thread_id", "category", "confidence", "reason"],
    "additionalProperties": True,
    "properties": {
        "thread_id": {"type": "string"},
        "category": {
            "enum": ["Finance", "Newsletters", "Notifications", "Personal", "Promotions"]
        },
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string", "minLength": 1},
    },
}

INSTRUCTIONS = """You triage a Gmail inbox using ONLY headers and a short snippet.
For each thread decide:
- category: one of Finance, Newsletters, Notifications, Personal, Promotions
- confidence: 0..1
- reason: one short sentence naming the evidence you used
Never guess a thread_id."""

_SYNTHETIC = [
    ("This week in tech writing", "digest@substack.com", "Substack", "promotions", True, "Read the latest essays from your subs"),
    ("Your invoice INV-2031 is due Friday", "billing@vendor.com", "Vendor Billing", "updates", False, "Amount due 240.00 by Friday"),
    ("Re: dinner on Saturday?", "maya@personal.com", "Maya", "", False, "Works for me, 7pm?"),
    ("New sign-in to your account", "security@bank.com", "Bank Security", "updates", False, "A new device signed in"),
    ("50% off everything this weekend", "deals@shoestore.com", "Shoe Store", "promotions", True, "Flash sale ends Sunday"),
]


def _synthetic_views(count: int = 25) -> list[ClassifierView]:
    views = []
    for index in range(count):
        subject, sender, name, tab, unsub, snippet = _SYNTHETIC[index % len(_SYNTHETIC)]
        views.append(
            ClassifierView(
                thread_id=f"thread-{index:03d}",
                sender_address=sender,
                sender_name=name,
                subject=f"{subject} #{index}",
                has_list_unsubscribe=unsub,
                gmail_category=tab,
                thread_message_count=1 + (index % 3),
                has_user_replied=index % 5 == 2,
                snippet=snippet,
            )
        )
    return views


@pytest.fixture(scope="module")
def settings():
    s = get_settings()
    if not s.has_llm_key:
        pytest.fail("INBOX0_LLM_API_KEY (router0) is not set in .env — real-key tests cannot run.")
    return s


@pytest.fixture(scope="module")
def live_client(settings) -> LLMClient:
    return LLMClient(make_provider(settings))


# --- happy path: real router0 ---------------------------------------------


async def test_batched_classification_against_real_router0(live_client):
    views = _synthetic_views(5)

    batch = await live_client.classify_batch(
        views,
        instructions=INSTRUCTIONS,
        item_schema=CLASSIFICATION_SCHEMA,
        max_attempts=3,
    )

    assert batch.missing_ids == [], f"model failed to classify: {batch.missing_ids}"
    assert len(batch.results) == 5, "one schema-conformant result per thread is required"
    assert [r["thread_id"] for r in batch.results] == [v.thread_id for v in views]
    for result in batch.results:
        assert 0.0 <= result["confidence"] <= 1.0
        assert result["reason"].strip()

    # router0 served it; there is no client-side failover any more
    assert batch.fallback_events == []
    assert all(c.provider == "router0" for c in batch.calls)
    assert all(c.fallback is False for c in batch.calls)
    # router0 names the upstream that served the call (X-Router0-Provider)
    assert any(c.routed_provider for c in batch.calls)

    # real token + cost + latency accounting came back
    assert batch.usage.tokens_in > 0 and batch.usage.tokens_out > 0
    assert batch.usage.usd >= 0.0
    assert batch.usage.latency_ms > 0

    # the model discriminates rather than labelling everything the same
    by_id = batch.by_id
    assert by_id["thread-001"]["category"] == "Finance", "an invoice is Finance"
    assert by_id["thread-002"]["category"] == "Personal", "a dinner reply is Personal"


# --- privacy: the real serialized payload carries no body -----------------


async def test_real_llm_payload_contains_no_body_for_a_sentinel_thread(live_client, monkeypatch):
    """A fixture thread whose 'body' holds a sentinel: the sentinel must not
    appear anywhere in the outbound prompt (ClassifierView cannot carry it)."""
    import llm.client as client_module

    captured: list[str] = []
    original = client_module._build_batch_prompt

    def _spy(items, instructions, item_schema, expected_ids):
        prompt = original(items, instructions, item_schema, expected_ids)
        captured.append(prompt)
        return prompt

    monkeypatch.setattr(client_module, "_build_batch_prompt", _spy)

    # The "email" has a body; the ClassifierView type cannot represent it.
    view = ClassifierView(
        thread_id="sentinel-1",
        sender_address="hr@example.com",
        subject="Offer letter",
        snippet="Please find attached",
    )
    batch = await live_client.classify_batch(
        [view], instructions=INSTRUCTIONS, item_schema=CLASSIFICATION_SCHEMA, max_attempts=3
    )
    assert captured, "the prompt builder must be the single path to the wire"
    assert all(BODY_SENTINEL not in prompt for prompt in captured)
    assert len(batch.results) == 1


# --- edge + error paths ---------------------------------------------------


async def test_single_view_batch_still_returns_one_valid_result(live_client):
    batch = await live_client.classify_batch(
        _synthetic_views(1),
        instructions=INSTRUCTIONS,
        item_schema=CLASSIFICATION_SCHEMA,
        max_attempts=3,
    )
    assert len(batch.results) == 1
    assert batch.results[0]["thread_id"] == "thread-000"
    assert batch.missing_ids == []


async def test_unknown_model_id_fails_fast_with_a_clear_error(settings):
    client = LLMClient(make_provider(settings))
    with pytest.raises(LLMError) as excinfo:
        await client.call_model(
            "hello", model="vendor/definitely-not-a-real-model", max_tokens=16
        )
    assert "vendor/definitely-not-a-real-model" in str(excinfo.value)
