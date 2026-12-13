"""Scripted LLM used by the platform's own tests: exercises the orchestration, tools,
guards and failure handling deterministically without any network or cost."""
import json
import uuid

from resolver.llm.base import LLMClient, LLMError, LLMResponse, ToolCall


def call(name: str, **arguments) -> dict:
    return {"tool": name, "args": arguments}


class FakeLLM(LLMClient):
    """Each script step is either a str (final reply), a list of call(...) dicts (tool calls),
    an Exception instance (raised), or a callable(messages) -> one of those."""

    model = "fake-llm"

    def __init__(self, script: list):
        self.script = list(script)
        self.requests: list[list[dict]] = []

    def chat(self, messages, tools=None) -> LLMResponse:
        self.requests.append([dict(m) for m in messages])  # snapshot: the caller keeps mutating its list
        if not self.script:
            step = "(fake llm script exhausted)"
        else:
            step = self.script.pop(0)
        if callable(step):
            step = step(messages)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            return LLMResponse(content=step, tool_calls=[], assistant_message={"role": "assistant", "content": step},
                               prompt_tokens=100, completion_tokens=20, model=self.model)
        calls, raw = [], []
        for c in step:
            cid = f"call_{uuid.uuid4().hex[:8]}"
            raw_args = c["args"] if isinstance(c["args"], str) else json.dumps(c["args"])
            try:
                args, err = json.loads(raw_args), None
            except json.JSONDecodeError as e:
                args, err = None, f"invalid JSON arguments: {e}"
            calls.append(ToolCall(id=cid, name=c["tool"], arguments=args, raw_arguments=raw_args, parse_error=err))
            raw.append({"id": cid, "type": "function", "function": {"name": c["tool"], "arguments": raw_args}})
        return LLMResponse(content=None, tool_calls=calls,
                           assistant_message={"role": "assistant", "content": None, "tool_calls": raw},
                           prompt_tokens=100, completion_tokens=30, model=self.model)


__all__ = ["FakeLLM", "call", "LLMError"]
