"""Public surface of the LLM layer.

Import from here: ``from llm import LLMClient, ClassifierView, get_llm_client``.
router0 (smallTech's OpenAI-compatible gateway) is the only provider; the input
type (:class:`ClassifierView`) makes email bodies unrepresentable in a
classification prompt.
"""

from llm.client import (
    BatchClassification,
    ClassifierView,
    FallbackEvent,
    LLMClient,
    LLMError,
    LLMResult,
    LLMSchemaError,
    get_llm_client,
    make_provider,
    reset_llm_client,
)
from llm.ledger import LLMCallRecord, record_llm_call

__all__ = [
    "BatchClassification",
    "ClassifierView",
    "FallbackEvent",
    "LLMCallRecord",
    "LLMClient",
    "LLMError",
    "LLMResult",
    "LLMSchemaError",
    "get_llm_client",
    "make_provider",
    "record_llm_call",
    "reset_llm_client",
]
