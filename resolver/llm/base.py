from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class LLMError(Exception):
    """The provider failed after retries (network, rate limit, 5xx, malformed response)."""


class LLMNotConfigured(LLMError):
    pass


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict | None
    raw_arguments: str = ""
    parse_error: str | None = None


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCall]
    assistant_message: dict          # message to append to the conversation, provider format
    finish_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    model: str = ""
    extra: dict = field(default_factory=dict)


class LLMClient(ABC):
    model: str = "unknown"

    @abstractmethod
    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        """messages and tools use the OpenAI chat-completions format."""
