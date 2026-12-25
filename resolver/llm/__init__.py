from resolver.llm.base import LLMClient, LLMError, LLMNotConfigured, LLMResponse, ToolCall  # noqa: F401

_override = None
_fallback_override = None


def set_llm(client, fallback=None) -> None:
    """Inject an LLM client (tests, evals), optionally with a fallback client. None = the configured provider."""
    global _override, _fallback_override
    _override, _fallback_override = client, fallback


def get_fallback_llm(primary) -> "LLMClient | None":
    """The optional same-provider fallback model (LLM_FALLBACK_MODEL), or None. Off unless explicitly configured."""
    if _override is not None:
        return _fallback_override
    from resolver import config
    from resolver.llm.openai_compat import OpenAICompatClient

    s = config.settings
    if not s.llm_fallback_model or s.llm_fallback_model == getattr(primary, "model", None) or not s.llm_configured:
        return None
    return OpenAICompatClient.shared(s, model=s.llm_fallback_model)


def get_llm() -> LLMClient:
    if _override is not None:
        return _override
    from resolver import config
    from resolver.llm.openai_compat import OpenAICompatClient

    s = config.settings
    if not s.llm_configured:
        raise LLMNotConfigured(
            f"LLM provider '{s.llm_provider}' is not configured. Set GEMINI_API_KEY (free key from "
            f"https://aistudio.google.com/apikey) or GROQ_API_KEY with LLM_PROVIDER=groq in .env, then restart."
        )
    return OpenAICompatClient.shared(s)
