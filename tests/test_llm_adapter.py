"""OpenAI-compatible adapter: parsing, provider extras, retries; tested offline with a mocked transport."""
import json

import httpx
import pytest

from resolver.llm import LLMError
from resolver.llm.openai_compat import OpenAICompatClient


def client_with(handler):
    c = OpenAICompatClient("https://example.test/v1", "m", "k", max_retries=2)
    c._http = httpx.Client(transport=httpx.MockTransport(handler))
    return c


def ok_body(message, usage=None):
    return {"model": "m", "choices": [{"message": message, "finish_reason": "stop"}],
            "usage": usage or {"prompt_tokens": 11, "completion_tokens": 7}}


def test_parses_tool_calls_and_preserves_provider_extras():
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        seen["auth"] = req.headers["authorization"]
        return httpx.Response(200, json=ok_body({"role": "assistant", "content": None, "tool_calls": [
            {"id": "", "type": "function", "function": {"name": "query_database", "arguments": '{"sql": "SELECT 1"}'},
             "extra_content": {"google": {"thought_signature": "sig123"}}},
            {"id": "c2", "type": "function", "function": {"name": "read_logs", "arguments": "{bad"}}]}))

    r = client_with(handler).chat([{"role": "user", "content": "hi"}], [{"type": "function", "function": {"name": "x"}}])
    assert seen["auth"] == "Bearer k" and seen["body"]["tool_choice"] == "auto" and "temperature" not in seen["body"]
    assert r.tool_calls[0].name == "query_database" and r.tool_calls[0].arguments == {"sql": "SELECT 1"}
    assert r.tool_calls[0].id.startswith("call_")  # generated when the provider omits it
    assert r.tool_calls[1].parse_error and r.tool_calls[1].arguments is None
    # thought signature must be echoed back verbatim (Gemini 3 requirement)
    assert r.assistant_message["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "sig123"
    assert (r.prompt_tokens, r.completion_tokens) == (11, 7)


def test_retries_rate_limit_then_succeeds():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": "quota"})
        return httpx.Response(200, json=ok_body({"role": "assistant", "content": "hello"}))

    r = client_with(handler).chat([{"role": "user", "content": "hi"}])
    assert r.content == "hello" and calls["n"] == 2


def test_daily_quota_fails_fast_with_clear_message():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429, json=[{"error": {"code": 429, "message": (
            "You exceeded your current quota.\n* Quota exceeded for metric: generate_content_free_tier_requests, "
            "limit: 20, model: gemini-x\nPlease retry in 10h55m24s."), "details": [
            {"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}])

    with pytest.raises(LLMError, match="Daily free-tier quota exhausted.*limit: 20"):
        client_with(handler).chat([{"role": "user", "content": "hi"}])
    assert calls["n"] == 1


def test_non_retryable_error_raises_immediately():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(400, json={"error": "bad model"})

    with pytest.raises(LLMError, match="400"):
        client_with(handler).chat([{"role": "user", "content": "hi"}])
    assert calls["n"] == 1
