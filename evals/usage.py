"""Who may use which model in an evaluation, and what the whole batch has used so far.

Three roles call a model: the agent under test, the simulated requester and the optional judge. One configuration (the
normal LLM_* settings) serves all three. EVAL_SIMULATOR_* and EVAL_JUDGE_* can point a role somewhere else, for example
a local Ollama model, so that the judge is not the model it judges. They are not for spreading one provider's free quota over several
keys: there is no rotation and no automatic switch when a quota runs out. The batch pauses instead.

Every HTTP request is counted once, in a file next to the results: agent, fallback, simulator and judge, successful,
failed and retried. The platform's own daily budget lives in a scenario's database and starts at zero with every
scenario; this one does not, and it survives a pause or a crash.

The request cap is exact: it is checked before every HTTP request, also before each retry. The token cap cannot be: a
provider reports tokens only after it answered. So a request is refused when what is used plus an estimate of its own
prompt would pass the cap; requests that failed without a report are counted with their estimate. The batch can still end
up over the cap by one answer (and by the error of the estimates).
"""
import ipaddress
import json
import os
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from resolver import config
from resolver.db import now
from resolver.llm.base import LLMClient, LLMError, LLMResponse

ROLES = ("agent", "simulator", "judge")


def role_settings(role: str):
    """Settings for the simulator or the judge, or None to share the agent's. Reads EVAL_<ROLE>_PROVIDER, _MODEL,
    _BASE_URL and _API_KEY.

    A key is only used for the address it was given for: the role's own key anywhere, the agent's key at the agent's
    address, a provider's key (GEMINI_API_KEY, GROQ_API_KEY) at that provider's own address. Any other address gets none."""
    env = {k: os.environ.get(f"EVAL_{role.upper()}_{k}", "").strip() for k in ("PROVIDER", "MODEL", "BASE_URL", "API_KEY")}
    if not any(env.values()):
        return None
    main = config.settings
    preset = config.PROVIDER_PRESETS.get(env["PROVIDER"]) if env["PROVIDER"] else None
    if env["PROVIDER"] and preset is None:
        raise SystemExit(f"EVAL_{role.upper()}_PROVIDER: unknown provider '{env['PROVIDER']}' ({', '.join(config.PROVIDER_PRESETS)})")
    base = env["BASE_URL"] or (preset["base_url"] if preset else main.llm_base_url)
    key = env["API_KEY"] or (main.llm_api_key if base and config.same_address(base, main.llm_base_url) else
                             config.preset_key(preset, base) if preset else "")
    s = replace(main)  # runs __post_init__, which reads the environment again: set the four values afterwards
    s.llm_provider, s.llm_base_url, s.llm_api_key = env["PROVIDER"] or main.llm_provider, base, key
    s.llm_model = env["MODEL"] or (preset["model"] if preset else main.llm_model)
    s.llm_min_interval_s = preset["min_interval_s"] if preset else main.llm_min_interval_s
    return s


def is_local(url: str) -> bool:
    """This computer or a private network: the only places where a model may be used without a key."""
    host = (urlsplit(url).hostname or "").lower()
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return host == "localhost" or host.endswith((".localhost", ".local")) or host == "host.docker.internal"


def setup_problems(role: str, s) -> list[str]:
    """What is wrong with a role's address, model or key. Never repeats the key or the address's credentials."""
    name, url = f"EVAL_{role.upper()}", urlsplit(s.llm_base_url or "")
    if url.scheme not in ("http", "https") or not url.hostname:
        return [f"{name}_BASE_URL is missing or not an http(s) address"]
    out = []
    if url.username or url.password or url.query:
        out.append(f"{name}_BASE_URL contains credentials or parameters: put the key in {name}_API_KEY")
    if not s.llm_model:
        out.append(f"{name}_MODEL is missing")
    if not s.llm_api_key and not is_local(s.llm_base_url):
        out.append(f"no key for the {role} at {url.hostname}: set {name}_API_KEY (keys given for other addresses are not sent there)")
    if s.llm_api_key and url.scheme == "http" and not is_local(s.llm_base_url):
        out.append(f"{name}_BASE_URL would send the key to {url.hostname} without encryption: use https")
    return out


def configured_roles() -> dict:
    """Settings per role (None = shares the agent's). Stops on a configuration mistake, before any request is made."""
    roles = {role: role_settings(role) for role in ("simulator", "judge")}
    problems = [p for role, s in roles.items() if s for p in setup_problems(role, s)]
    if problems:
        raise SystemExit("Evaluation settings: " + "; ".join(problems) + ". Nothing was sent.")
    return roles


def estimate_tokens(messages, tools=None) -> int:
    """A rough size of a request before it is sent (about 4 characters per token)."""
    return len(json.dumps([messages, tools or []], default=str)) // 4


class Ledger:
    """Append-only list of requests plus the batch budget. `stopped` says why no further request may be made.

    A line is written before each request ("started") and one when the call ends. If the process dies in between, the
    started requests are still counted when the file is read again."""

    def __init__(self, path: Path, max_requests: int = 0, max_tokens: int = 0):
        self.path, self.max_requests, self.max_tokens = Path(path), max_requests or 0, max_tokens or 0
        self.stopped: str | None = None
        self.scenario = ""
        self._lock = threading.RLock()
        self._open: dict[str, int] = {}
        self.rows = self._read()

    def _read(self) -> list[dict]:
        rows, started = [], {}
        for line in self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else []:
            try:
                row = json.loads(line)
            except ValueError:  # the process died while writing this line: something was sent, so it counts
                row = {"scenario": "", "role": "agent", "requests": 1, "ok": False, "error": "unreadable"}
            if "started" in row:
                started[row["started"]] = row
                continue
            started.pop(row.get("call"), None)
            rows.append(row)
        for call, row in started.items():
            rows.append({**row, "call": call, "ok": False, "error": "interrupted"})
        return [{"fallback": False, "tokens_in": 0, "tokens_out": 0, "seconds": 0, **r} for r in rows]

    def _write(self, row: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = self.path.read_bytes()[-1:] if self.path.exists() else b""
        with self.path.open("a", encoding="utf-8") as f:
            f.write(("\n" if text not in (b"", b"\n") else "") + json.dumps(row) + "\n")

    def add(self, **row) -> None:
        with self._lock:
            self._open.pop(row.get("call"), None)
            self.rows.append(row)
            self._write(row)

    def totals(self, rows=None) -> dict:
        rows = self.rows if rows is None else rows
        return {"requests": sum(r["requests"] for r in rows), "calls": len(rows),
                "failed_calls": sum(not r["ok"] for r in rows), "retried_requests": sum(max(0, r["requests"] - 1) for r in rows),
                "fallback_calls": sum(bool(r["fallback"]) for r in rows), "tokens_in": sum(r["tokens_in"] for r in rows),
                "tokens_out": sum(r["tokens_out"] for r in rows),
                "tokens_unreported": sum(r.get("tokens_unreported", 0) for r in rows),  # estimate for requests without an answer
                "seconds": round(sum(r["seconds"] for r in rows), 1)}

    def by_role(self) -> dict:
        return {role: self.totals([r for r in self.rows if r["role"] == role]) for role in ROLES
                if any(r["role"] == role for r in self.rows)}

    def budget(self) -> dict:
        return {"max_requests": self.max_requests or None, "max_tokens": self.max_tokens or None}

    def check(self, tokens: int = 0) -> None:
        """Raise if no further request fits. `tokens`: the estimated size of the request about to be made."""
        with self._lock:
            t = self.totals()
            requests, used = t["requests"] + sum(self._open.values()), t["tokens_in"] + t["tokens_out"] + t["tokens_unreported"]
            if self.max_requests and requests >= self.max_requests:
                self.stopped = self.stopped or f"batch budget reached: {requests} of {self.max_requests} requests"
            if self.max_tokens and (used >= self.max_tokens or used + tokens > self.max_tokens):
                self.stopped = self.stopped or (f"batch budget reached: {used} of {self.max_tokens} tokens"
                                                + (f", and the next request needs about {tokens}" if used < self.max_tokens else ""))
            if self.stopped:
                err = LLMError(self.stopped, retry_after_s=3600, attempts=0)
                err.kind = "budget"
                raise err

    def begin(self, tokens: int, **row) -> None:
        """Claim one HTTP request before it is made: within the caps, and on disk."""
        with self._lock:
            self.check(tokens * (self._open.get(row["call"], 0) + 1))  # this request and the unanswered ones before it
            self._open[row["call"]] = self._open.get(row["call"], 0) + 1
            self._write({**{k: v for k, v in row.items() if k != "call"}, "started": row["call"], "requests": self._open[row["call"]],
                         "tokens_unreported": tokens * self._open[row["call"]]})


def failure_kind(e: LLMError) -> str:
    """A word for the ledger. The provider's text is not stored: it may echo parts of the request."""
    if getattr(e, "kind", None) == "budget":
        return "budget"
    text = str(e).lower()
    if "quota" in text:
        return "quota"
    if not e.retryable:
        return "rejected"
    return "network" if "network" in text else "provider"


class Metered(LLMClient):
    """Counts what a client uses. Stops the batch when the provider says the quota is gone or the key is refused:
    going on would only turn every later scenario into a false failure."""

    attempt_hook = True

    def __init__(self, inner: LLMClient, role: str, ledger: Ledger, fallback: bool = False):
        self.inner, self.role, self.ledger, self.fallback = inner, role, ledger, fallback
        self.model = getattr(inner, "model", "unknown")

    def chat(self, messages, tools=None, before_attempt=None) -> LLMResponse:
        size, call = estimate_tokens(messages, tools), uuid.uuid4().hex[:12]
        common = {"call": call, "ts": now(), "scenario": self.ledger.scenario, "role": self.role, "fallback": self.fallback, "model": self.model}
        made = 0

        def admit(n: int) -> None:
            nonlocal made
            if before_attempt:
                before_attempt(n)
            self.ledger.begin(size, **common)
            made = n + 1

        def failed(requests: int, kind: str) -> None:
            self.ledger.add(**common, requests=requests, ok=False, error=kind, tokens_in=0, tokens_out=0, tokens_unreported=size * requests,
                            seconds=round(time.monotonic() - started, 2))
        started = time.monotonic()
        hooked = getattr(self.inner, "attempt_hook", False)
        try:
            if hooked:
                resp = self.inner.chat(messages, tools, before_attempt=admit)
            else:  # a client that cannot ask before each request: one check for the whole call, counted afterwards
                admit(0)
                resp = self.inner.chat(messages, tools)
        except LLMError as e:
            kind = failure_kind(e)
            requests = made if hooked else e.attempts if made else 0
            if requests:
                failed(requests, kind)
            if kind in ("quota", "rejected"):
                self.ledger.stopped = {"quota": "the provider's quota is used up", "rejected": "the provider rejected the request "
                                       "(key, model or request)"}[kind]
            raise
        except BaseException:  # Ctrl+C or a bug: the requests were still made
            if made:
                failed(made, "interrupted")
            raise
        requests = made if hooked else resp.attempts
        self.ledger.add(**{**common, "model": resp.model or self.model}, requests=requests, ok=True, error=None, tokens_unreported=size * (requests - 1),
                        tokens_in=resp.prompt_tokens, tokens_out=resp.completion_tokens, seconds=round(time.monotonic() - started, 2))
        return resp
