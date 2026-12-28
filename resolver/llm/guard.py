"""Usage limits around every model call the agent makes.

* Public mode: no model call at all (a public demo must not spend anyone's quota).
* Rolling 24-hour budgets for calls and tokens. Every HTTP request counts, retries included (each llm_calls row
  stores how many attempts it took), and the call budget is checked again before every retry. Over budget, the call fails as a retryable LLMError with the time at which
  the budget frees up, so the normal failure path keeps the user's message and shows when it will retry.
* An optional fallback model on the SAME provider, tried once if the primary is unavailable after its own retries.
  It is off unless LLM_FALLBACK_MODEL is set, never switches providers, and is logged with the model that actually
  answered. A fallback re-sends the same request before any tool has run, so no action can happen twice.
"""
from datetime import datetime, timedelta, timezone

from resolver import config, db
from resolver.llm.base import LLMClient, LLMError, LLMResponse


def usage_last_24h() -> dict:
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    row = db.q1("SELECT COALESCE(SUM(attempts), 0) AS calls, COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS "
                "tokens, MIN(ts) AS oldest FROM llm_calls WHERE ts >= ?", (since,))
    return {"calls": row["calls"], "tokens": row["tokens"], "oldest": row["oldest"]}


def budget_status() -> dict:
    s = config.settings
    used = usage_last_24h()
    return {"calls": used["calls"], "call_budget": s.llm_daily_call_budget or None,
            "tokens": used["tokens"], "token_budget": s.llm_daily_token_budget or None,
            "exhausted": _exhausted(used) is not None}


def _exhausted(used: dict) -> str | None:
    s = config.settings
    if s.llm_daily_call_budget and used["calls"] >= s.llm_daily_call_budget:
        return f"{used['calls']}/{s.llm_daily_call_budget} model requests"
    if s.llm_daily_token_budget and used["tokens"] >= s.llm_daily_token_budget:
        return f"{used['tokens']}/{s.llm_daily_token_budget} tokens"
    return None


def check_budget(unrecorded: int = 0) -> None:
    """`unrecorded`: requests of the current call that are not in the log yet (it is written when the call ends)."""
    if config.settings.public_mode:
        raise LLMError("This is a read-only public demo: the AI model is not called here. Run Resolver locally to "
                       "try the agent.", retryable=False)
    used = usage_last_24h()
    used["calls"] += unrecorded
    what = _exhausted(used)
    if what:
        wait_s = 3600.0
        if used["oldest"]:
            frees = datetime.strptime(used["oldest"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) + timedelta(hours=24)
            wait_s = max(60.0, (frees - datetime.now(timezone.utc)).total_seconds())
        err = LLMError(f"The model usage budget for the last 24 hours is used up ({what}).", retry_after_s=wait_s,
                       attempts=0)
        err.kind = "budget"
        raise err


def _ask(client: LLMClient, messages, tools) -> LLMResponse:
    """One call, with the budget checked before every HTTP request when the client can do that."""
    if getattr(client, "attempt_hook", False):
        return client.chat(messages, tools, before_attempt=lambda n: check_budget(n) if n else None)
    return client.chat(messages, tools)


class GuardedLLM(LLMClient):
    def __init__(self, primary: LLMClient, fallback: LLMClient | None = None, on_failure=None):
        self.primary, self.fallback, self.on_failure = primary, fallback, on_failure
        self.model = getattr(primary, "model", "unknown")

    def chat(self, messages, tools=None) -> LLMResponse:
        check_budget()
        try:
            return _ask(self.primary, messages, tools)
        except LLMError as e:
            if not (self.fallback and e.retryable and e.attempts) or getattr(e, "kind", None) == "budget":
                raise
            if self.on_failure:  # record the primary's failed attempts: they count against the budget too
                self.on_failure(self.model, e)
            check_budget()
            resp = _ask(self.fallback, messages, tools)
            resp.extra = {**(resp.extra or {}), "fallback_from": self.model, "primary_error": str(e)[:300]}
            return resp


def guarded(client: LLMClient, on_failure=None) -> LLMClient:
    """Wrap the configured client (or an injected test client) with the limits above."""
    from resolver import llm
    return GuardedLLM(client, llm.get_fallback_llm(client), on_failure)
