from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class LLMError(Exception):
    """The provider failed after retries (network, rate limit, 5xx, malformed response).

    `retryable` says whether trying again later can help: an outage or a rate limit can clear, a rejected key or an
    unknown model cannot (retrying those only repeats the error and fills the logs). `retry_after_s` is a hint for
    when to try again (e.g. a daily quota resets hours later)."""

    def __init__(self, message: str, *, retryable: bool = True, retry_after_s: float | None = None,
                 attempts: int = 1):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after_s = retry_after_s
        self.attempts = attempts  # HTTP requests made, retries included (counted against usage budgets)


class LLMNotConfigured(LLMError):
    def __init__(self, message: str):
        super().__init__(message, retryable=False)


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
    attempts: int = 1                # HTTP requests made for this answer, retries included


class LLMClient(ABC):
    model: str = "unknown"

    @abstractmethod
    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        """messages and tools use the OpenAI chat-completions format."""
