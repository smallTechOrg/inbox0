"""The response_format schema sent to router0 must not carry limits Claude rejects."""

from __future__ import annotations

import json

from jsonschema import Draft202012Validator

from graph.runner import RESULT_ITEM_SCHEMA
from llm.client import _batch_schema, _wire_schema


def test_batch_schema_strips_limits_claude_rejects() -> None:
    wire = json.dumps(_batch_schema(RESULT_ITEM_SCHEMA))
    for kw in ("minimum", "maximum", "maxLength"):
        assert f'"{kw}"' not in wire
    item = _batch_schema(RESULT_ITEM_SCHEMA)["properties"]["results"]["items"]
    assert "minimum: 0" in item["properties"]["confidence"]["description"]
    assert item["required"] == RESULT_ITEM_SCHEMA["required"]
    assert item["additionalProperties"] is False


def test_original_schema_untouched_and_still_enforced() -> None:
    _batch_schema(RESULT_ITEM_SCHEMA)
    assert RESULT_ITEM_SCHEMA["properties"]["confidence"]["maximum"] == 1
    bad = {"thread_id": "t", "category": "c", "confidence": 1.5, "reason": "r"}
    assert list(Draft202012Validator(RESULT_ITEM_SCHEMA).iter_errors(bad))


def test_property_named_like_a_keyword_is_kept() -> None:
    schema = {"type": "object", "properties": {"minimum": {"type": "integer", "minimum": 1}}}
    out = _wire_schema(schema)
    assert "minimum" in out["properties"]
    assert "minimum" not in out["properties"]["minimum"]
