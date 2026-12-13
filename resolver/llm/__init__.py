from resolver.llm.base import LLMClient, LLMError, LLMNotConfigured, LLMResponse, ToolCall  # noqa: F401

_override = None


def set_llm(client) -> None:
    """Inject an LLM client (tests, evals). Pass None to go back to the configured provider."""
    global _override
    _override = client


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
