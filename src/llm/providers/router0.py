"""router0 provider — the ONLY LLM provider (spec/architecture.md § LLM).

router0 does the upstream provider failover itself; the upstream that served a
call comes back in the ``X-Router0-Provider`` header (``LLMResult.routed_provider``).
router0 is smallTech's OpenAI-compatible LLM gateway
(``https://api.router0.smalltech.in/v1``, ``POST /chat/completions``, Bearer
token), so the shared OpenAI-compatible wrapper serves it unchanged.
``disable_thinking`` is a no-op here (no ``chat_template_kwargs`` toggle), and a
400 on the ``json_schema`` response format is retried once without it — the
client's own schema validation is the real gate, never the endpoint's grammar.
"""

from __future__ import annotations

from llm.providers.openai_compat import OpenAICompatProvider

__all__ = ["Router0Provider", "ROUTER0_BASE_URL", "ROUTER0_DEFAULT_MODEL"]

ROUTER0_BASE_URL = "https://api.router0.smalltech.in/v1"
ROUTER0_DEFAULT_MODEL = "claude-haiku-5-5"


class Router0Provider(OpenAICompatProvider):
    """OpenAI-compatible router0 gateway chat provider (the only provider)."""

    provider_name = "router0"
    supports_thinking_toggle = False
    #: router0's default Claude models answer 400 "`temperature` is deprecated".
    sends_temperature = False

    def __init__(
        self,
        *,
        api_key: str,
        default_model: str = ROUTER0_DEFAULT_MODEL,
        base_url: str = ROUTER0_BASE_URL,
        timeout_s: float = 30.0,
        max_retries: int = 2,
        client=None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            default_model=default_model,
            timeout_s=timeout_s,
            max_retries=max_retries,
            client=client,
            api_key_env_var="INBOX0_LLM_API_KEY",
        )
