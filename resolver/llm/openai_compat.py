"""Adapter for any OpenAI-compatible /chat/completions endpoint.

Covers Google Gemini (free tier, via its OpenAI compatibility layer), Groq (free tier),
Ollama (local, free) and any other compatible server. Handles client-side rate limiting
for free tiers, retries with backoff, and tolerant parsing of tool calls.
"""
import json
import random
import threading
import time
import uuid

import httpx

from resolver.llm.base import LLMClient, LLMError, LLMResponse, ToolCall

RETRYABLE = {408, 409, 425, 429, 500, 502, 503, 504}


def _is_daily_quota(text: str) -> bool:
    t = text.lower()
    return "perday" in t or "per day" in t or "requests per day" in t or "tokens per day" in t


def _quota_summary(text: str) -> str:
    import re
    found = re.findall(r"(Quota exceeded for metric[^\\\n]*|limit: \d+[^\\\n]*|retry in [0-9hms.]+)", text)
    return " | ".join(dict.fromkeys(found))[:400] or text[:400]


class OpenAICompatClient(LLMClient):
    attempt_hook = True  # chat() asks `before_attempt` before every HTTP request, retries included
    _instances: dict = {}
    _instances_lock = threading.Lock()

    def __init__(self, base_url: str, model: str, api_key: str, *, timeout_s=90.0, max_retries=4,
                 min_interval_s=0.0, temperature=None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.max_retries = max_retries
        self.min_interval_s = min_interval_s
        self.temperature = temperature
        # No redirects: the key was given for this address, so it must not follow a "moved" answer to another one.
        self._http = httpx.Client(timeout=timeout_s, follow_redirects=False)
        self._rate_lock = threading.Lock()
        self._last_call = 0.0

    @classmethod
    def shared(cls, s, model: str | None = None) -> "OpenAICompatClient":
        model = model or s.llm_model
        key = (s.llm_base_url, model, s.llm_api_key)
        with cls._instances_lock:
            if key not in cls._instances:
                cls._instances[key] = cls(s.llm_base_url, model, s.llm_api_key, timeout_s=s.llm_timeout_s,
                                          max_retries=s.llm_max_retries, min_interval_s=s.llm_min_interval_s,
                                          temperature=s.llm_temperature)
            return cls._instances[key]

    # -- rate limiting: free tiers allow ~10-30 requests/minute ---------------
    def _wait_turn(self):
        with self._rate_lock:
            wait = self._last_call + self.min_interval_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()

    def list_models(self) -> list[str]:
        r = self._http.get(f"{self.base_url}/models", headers=self._headers())
        r.raise_for_status()
        return sorted(m.get("id", "") for m in r.json().get("data", []))

    def _headers(self):
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def chat(self, messages, tools=None, before_attempt=None) -> LLMResponse:
        """`before_attempt(n)` runs before HTTP request number n (0 = the first). It may raise an LLMError to forbid the
        request; the error then says how many requests had already been made."""
        body = {"model": self.model, "messages": messages}
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        last_err = None
        for attempt in range(self.max_retries + 1):
            if before_attempt:
                try:
                    before_attempt(attempt)
                except LLMError as e:
                    e.attempts = attempt
                    raise
            self._wait_turn()
            started = time.monotonic()
            try:
                r = self._http.post(f"{self.base_url}/chat/completions", headers=self._headers(), json=body)
            except httpx.HTTPError as e:
                last_err = f"network error: {e}"
            else:
                if r.status_code == 200:
                    try:
                        resp = self._parse(r.json(), int((time.monotonic() - started) * 1000))
                        resp.attempts = attempt + 1
                        return resp
                    except (ValueError, KeyError, IndexError, TypeError) as e:
                        last_err = f"malformed provider response: {e}: {r.text[:300]}"
                elif r.status_code == 429 and _is_daily_quota(r.text):
                    # Retrying cannot help until the quota resets (hours away): fail fast with a clear message.
                    raise LLMError(f"Daily free-tier quota exhausted for model '{self.model}'. Switch LLM_MODEL or "
                                   f"provider in .env, or wait for the reset. Provider said: {_quota_summary(r.text)}",
                                   retry_after_s=3600, attempts=attempt + 1)
                elif r.status_code in RETRYABLE:
                    last_err = f"HTTP {r.status_code}: {r.text[:300]}"
                    retry_after = r.headers.get("retry-after")
                    if retry_after and attempt < self.max_retries:
                        try:
                            time.sleep(min(float(retry_after), 60))
                            continue
                        except ValueError:
                            pass
                else:  # 400/401/403/404...: a bad key, an unknown model or a rejected request will not fix itself
                    raise LLMError(f"HTTP {r.status_code} from LLM provider: {r.text[:500]}", retryable=False,
                                   attempts=attempt + 1)
            if attempt < self.max_retries:
                time.sleep(min(2 ** attempt * 2 + random.random(), 45))
        raise LLMError(f"LLM call failed after {self.max_retries + 1} attempts: {last_err}",
                       attempts=self.max_retries + 1)

    def _parse(self, data: dict, latency_ms: int) -> LLMResponse:
        choice = data["choices"][0]
        msg = choice["message"]
        content = msg.get("content")
        if isinstance(content, list):  # some providers return content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        calls: list[ToolCall] = []
        raw_calls = []
        for tc in msg.get("tool_calls") or []:
            tc = dict(tc)
            if not tc.get("id"):
                tc["id"] = f"call_{uuid.uuid4().hex[:12]}"
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments")
            args, err = None, None
            if isinstance(raw_args, dict):
                args, raw_args = raw_args, json.dumps(raw_args)
            else:
                try:
                    args = json.loads(raw_args or "{}")
                    if not isinstance(args, dict):
                        err, args = "arguments must be a JSON object", None
                except json.JSONDecodeError as e:
                    err = f"invalid JSON arguments: {e}"
            calls.append(ToolCall(id=tc["id"], name=fn.get("name", ""), arguments=args,
                                  raw_arguments=raw_args or "", parse_error=err))
            raw_calls.append(tc)  # keep provider extras (e.g. Gemini thought signatures) intact
        assistant = {"role": "assistant", "content": content or None}
        if raw_calls:
            assistant["tool_calls"] = raw_calls
        usage = data.get("usage") or {}
        return LLMResponse(
            content=content, tool_calls=calls, assistant_message=assistant,
            finish_reason=choice.get("finish_reason"),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=latency_ms, model=data.get("model") or self.model,
        )
