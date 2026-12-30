"""Runtime configuration, read from environment variables (and a .env file if present)."""
import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

ROOT = Path(__file__).resolve().parent.parent
if load_dotenv:
    load_dotenv(ROOT / ".env")

# Free-tier friendly presets. Every one of them speaks the OpenAI-compatible
# /chat/completions protocol, so a single adapter covers all of them.
PROVIDER_PRESETS = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-flash-lite-latest",
        "key_env": "GEMINI_API_KEY",
        "min_interval_s": 6.5,  # free tier is ~10 requests/minute
        "embedding_model": "gemini-embedding-001",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "model": "openai/gpt-oss-120b",
        "key_env": "GROQ_API_KEY",
        "min_interval_s": 2.5,
        "embedding_model": "",  # Groq has no embeddings endpoint
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "model": "qwen2.5:7b-instruct",
        "key_env": "",
        "min_interval_s": 0.0,
        "embedding_model": "nomic-embed-text",
    },
    "openai_compatible": {
        "base_url": "",
        "model": "",
        "key_env": "LLM_API_KEY",
        "min_interval_s": 0.0,
        "embedding_model": "",
    },
}


def same_address(a: str, b: str) -> bool:
    return a.strip().rstrip("/").lower() == b.strip().rstrip("/").lower()


def preset_key(preset: dict, base_url: str) -> str:
    """The provider's own key (GEMINI_API_KEY, GROQ_API_KEY), only for the provider's own address. Any other address
    needs a key that was given for it: LLM_API_KEY, or EVAL_<ROLE>_API_KEY in evaluations."""
    if not preset["key_env"] or not preset["base_url"] or not same_address(base_url, preset["base_url"]):
        return ""
    return os.environ.get(preset["key_env"], "")


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    llm_provider: str = field(default_factory=lambda: os.environ.get("LLM_PROVIDER", "gemini"))
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = field(default="", repr=False)  # never in a log line or traceback that prints the settings
    llm_min_interval_s: float = 0.0
    llm_timeout_s: float = field(default_factory=lambda: float(os.environ.get("LLM_TIMEOUT_S", "90")))
    llm_max_retries: int = field(default_factory=lambda: int(os.environ.get("LLM_MAX_RETRIES", "4")))
    # Unset by default: Gemini 3 models are tuned for their default temperature (lower values can cause looping).
    llm_temperature: float | None = field(default_factory=lambda: float(os.environ["LLM_TEMPERATURE"])
                                          if os.environ.get("LLM_TEMPERATURE") else None)
    # Cost estimate per 1M tokens (free tiers are $0; set these to model a paid tier).
    cost_per_mtok_in: float = field(default_factory=lambda: float(os.environ.get("LLM_COST_PER_MTOK_IN", "0")))
    cost_per_mtok_out: float = field(default_factory=lambda: float(os.environ.get("LLM_COST_PER_MTOK_OUT", "0")))

    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("RESOLVER_DATA_DIR", ROOT / "data")))
    sandbox_source: Path = ROOT / "sandbox" / "collections_service"
    kb_dir: Path = ROOT / "knowledge_base"
    # Built React UI (frontend/ -> `npm run build`). Served by FastAPI when present.
    web_dist: Path = field(default_factory=lambda: Path(os.environ.get("RESOLVER_WEB_DIST", ROOT / "frontend" / "dist")))
    # Hybrid retrieval: add semantic (embedding) ranking to lexical BM25. Off by default to save free-tier quota.
    embeddings_enabled: bool = field(default_factory=lambda: _bool("EMBEDDINGS_ENABLED", False))
    embedding_model: str = ""

    max_agent_steps: int = field(default_factory=lambda: int(os.environ.get("MAX_AGENT_STEPS", "24")))
    # Wall-clock budget for one round of a turn: slow or retrying model calls cannot hold a case for hours.
    max_turn_seconds: int = field(default_factory=lambda: int(os.environ.get("MAX_TURN_SECONDS", "900")))
    # Before a reply that follows fix work is sent, the model checks it once against the recorded test/PR facts.
    record_only_bugs: bool = field(default_factory=lambda: _bool("RECORD_ONLY_BUGS", False))
    fact_check_replies: bool = field(default_factory=lambda: _bool("FACT_CHECK_REPLIES", True))
    # Extra rounds a turn may run on its own when it used up its step budget mid-task (0 disables).
    max_continuations: int = field(default_factory=lambda: int(os.environ.get("MAX_CONTINUATIONS", "2")))
    max_fix_attempts: int = field(default_factory=lambda: int(os.environ.get("MAX_FIX_ATTEMPTS", "3")))
    # free repairs of the agent's own test when that test could not run at all (typo, missing import); never for a failure
    max_test_corrections: int = field(default_factory=lambda: int(os.environ.get("MAX_TEST_CORRECTIONS", "2")))
    autofix_enabled: bool = field(default_factory=lambda: _bool("AUTOFIX_ENABLED", True))
    # A bug classification must be at least this confident before the agent may change code.
    min_fix_confidence: float = field(default_factory=lambda: float(os.environ.get("MIN_FIX_CONFIDENCE", "0.6")))
    test_timeout_s: int = field(default_factory=lambda: int(os.environ.get("TEST_TIMEOUT_S", "120")))
    tool_result_max_chars: int = field(default_factory=lambda: int(os.environ.get("TOOL_RESULT_MAX_CHARS", "5000")))
    history_messages: int = field(default_factory=lambda: int(os.environ.get("HISTORY_MESSAGES", "30")))
    followup_interval_s: int = field(default_factory=lambda: int(os.environ.get("FOLLOWUP_INTERVAL_S", "60")))
    background_workers: bool = field(default_factory=lambda: _bool("BACKGROUND_WORKERS", True))
    approval_reminder_hours: float = field(default_factory=lambda: float(os.environ.get("APPROVAL_REMINDER_HOURS", "24")))
    # The platform schedules a check itself when a case waits for a person and the agent forgot to.
    auto_followup_hours: float = field(default_factory=lambda: float(os.environ.get("AUTO_FOLLOWUP_HOURS", "24")))
    # Injected demo faults switch themselves off after this many minutes (0 = never), so a shared demo recovers.
    fault_ttl_minutes: float = field(default_factory=lambda: float(os.environ.get("FAULT_TTL_MINUTES", "30")))

    # Public read-only demo (hosting): no writes, no agent turns, no model calls, no code execution, no admin area.
    # Off locally so every persona can do everything; render.yaml turns it on.
    public_mode: bool = field(default_factory=lambda: _bool("PUBLIC_MODE", False))
    # Labelled example cases seeded into an EMPTY installation (never on top of existing work).
    demo_examples: bool = field(default_factory=lambda: _bool("DEMO_EXAMPLES", True))
    # Guest access as one of the seeded demo personas (the X-User-Id header). Off for an installation with real accounts only.
    demo_personas: bool = field(default_factory=lambda: _bool("DEMO_PERSONAS", True))
    # Anyone may create an account (as a requester; an administrator assigns other roles).
    allow_registration: bool = field(default_factory=lambda: _bool("ALLOW_REGISTRATION", True))
    # Local development only: write password-reset links to the server log, in place of an email service (there is none).
    # Off by default, and always off in public mode, where the log is not the reader's. Off = no password recovery.
    password_reset_log_links: bool = field(default_factory=lambda: _bool("PASSWORD_RESET_LOG_LINKS", False))
    # How long a sign-in lasts without being used (days).
    session_days: float = field(default_factory=lambda: float(os.environ.get("SESSION_DAYS", "14")))
    # Write requests per user per minute (0 = unlimited). Protects the model quota and the sandbox.
    rate_limit_writes_per_minute: int = field(default_factory=lambda: int(os.environ.get("RATE_LIMIT_WRITES_PER_MINUTE", "30")))
    # Agent turns that may run at the same time (each case still runs one turn at a time).
    agent_concurrency: int = field(default_factory=lambda: max(1, int(os.environ.get("AGENT_CONCURRENCY", "3"))))
    # Rolling 24-hour model usage budgets, counting every HTTP attempt including retries (0 = unlimited).
    llm_daily_call_budget: int = field(default_factory=lambda: int(os.environ.get("LLM_DAILY_CALL_BUDGET", "0")))
    llm_daily_token_budget: int = field(default_factory=lambda: int(os.environ.get("LLM_DAILY_TOKEN_BUDGET", "0")))
    # Optional second model on the SAME provider, tried once when the primary is unavailable (off when empty).
    llm_fallback_model: str = field(default_factory=lambda: os.environ.get("LLM_FALLBACK_MODEL", "").strip())

    def __post_init__(self):
        preset = PROVIDER_PRESETS.get(self.llm_provider, PROVIDER_PRESETS["openai_compatible"])
        self.llm_base_url = os.environ.get("LLM_BASE_URL") or preset["base_url"]
        self.llm_model = os.environ.get("LLM_MODEL") or preset["model"]
        self.llm_api_key = os.environ.get("LLM_API_KEY") or preset_key(preset, self.llm_base_url)
        self.llm_min_interval_s = float(os.environ.get("LLM_MIN_INTERVAL_S", preset["min_interval_s"]))
        self.embedding_model = os.environ.get("EMBEDDING_MODEL") or preset.get("embedding_model", "")
        if self.public_mode:  # nothing in a public demo may spend model quota or run code
            self.password_reset_log_links = False   # nor write anyone's reset link into the host's log
            self.embeddings_enabled = False
            self.background_workers = False
            self.autofix_enabled = False
            # ...or show real work: a public demo keeps its own database next to (never inside) a private one, so
            # switching PUBLIC_MODE on over an existing installation cannot publish its cases. It holds only the
            # seeded synthetic examples.
            self.data_dir = self.data_dir / "public-demo"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "resolver.db"

    @property
    def prod_sandbox(self) -> Path:
        """The 'production' copy of the sample service the agent investigates (read-only for the agent)."""
        return self.data_dir / "prod" / "collections_service"

    @property
    def workspaces_dir(self) -> Path:
        return self.data_dir / "workspaces"

    @property
    def llm_configured(self) -> bool:
        if self.llm_provider == "ollama":
            return bool(self.llm_base_url and self.llm_model)
        return bool(self.llm_base_url and self.llm_model and self.llm_api_key)


settings = Settings()


def reload_settings() -> Settings:
    global settings
    settings = Settings()
    return settings
