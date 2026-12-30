"""Administration: system health, model configuration, roles, audit log, and the demo / fault-injection controls."""
import platform
import re
import time

from fastapi import APIRouter, Header, HTTPException, Request

from resolver import auth, config, db, delivery, embeddings, events, workflow
from resolver.agent import registry
from resolver.api.deps import FaultIn, ModelIn, User

router = APIRouter(prefix="/api", tags=["admin"])
STARTED = time.time()

FAULTS = {
    "llm_down": "LLM provider unavailable: every model call fails",
    "malformed_tool_args": "The model's first tool call in a turn has malformed JSON arguments",
    "tests_fail": "A downstream regression makes every fix attempt's test run fail",
    "tool_timeout": "Database queries time out",
    "kb_unavailable": "Knowledge store is down",
}


def seed_faults() -> None:
    for name in FAULTS:
        db.execute("INSERT OR IGNORE INTO faults (name, enabled) VALUES (?, 0)", (name,))


@router.get("/health")
def health():
    """Public liveness/readiness probe (no secrets: the API key is never returned)."""
    s = config.settings
    from resolver.llm import guard
    return {"ok": True, "uptime_s": int(time.time() - STARTED), "public_mode": s.public_mode,
            "llm": {"provider": s.llm_provider, "model": s.llm_model, "configured": s.llm_configured,
                    "base_url": s.llm_base_url, "fallback_model": s.llm_fallback_model or None,
                    "budget": guard.budget_status()},
            "limits": {"writes_per_minute": s.rate_limit_writes_per_minute or None,
                       "agent_concurrency": s.agent_concurrency},
            "autofix_enabled": s.autofix_enabled, "embeddings": embeddings.status()["enabled"],
            "background_workers": s.background_workers}


@router.get("/users")
def users(request: Request, x_user_id: str | None = Header(default=None)):
    """The people whose names the app shows. Without signing in: the demo personas (the sign-in screen lists them).
    Signed in: also the registered people, except on the public demo, where an account sees only itself."""
    try:
        me_ = auth.current_user(request, x_user_id)
    except HTTPException:
        me_ = None
    rows = db.q("SELECT * FROM users ORDER BY CASE role WHEN 'requester' THEN 0 WHEN 'pm' THEN 1 WHEN 'engineer' "
                "THEN 2 WHEN 'compliance' THEN 3 WHEN 'finance' THEN 4 ELSE 5 END, name")
    # registered people are listed only to registered people (locally); a demo persona never learns who registered
    shown = [u for u in rows if u.get("kind", "demo") == "demo" or me_ and (
        u["id"] == me_["id"] or not config.settings.public_mode and not auth.is_persona(me_))]
    return [auth.public_user(u) for u in shown]


@router.get("/me")
def me(user=User):
    from resolver import accounts
    extra = accounts.profile(user) if user.get("kind") == "account" else {}
    return {**auth.public_user(user), **extra, "permissions": sorted(auth.ROLE_PERMISSIONS.get(user["role"], [])),
            "locked_permissions": auth.locked_permissions(user)}


def _summary(text: str, limit: int = 260) -> str:
    """First paragraph of a tool description (source lines are hard-wrapped), shortened at a sentence or word
    boundary, never mid-word."""
    first = " ".join(text.strip().split("\n\n")[0].split())
    if len(first) <= limit:
        return first
    cut = first[:limit]
    ends = [m.end() for m in re.finditer(r"[.!?][\"')\]]*(?=\s)", cut)]
    if ends and ends[-1] > limit // 2:
        return cut[:ends[-1]]
    return cut.rsplit(" ", 1)[0].rstrip(",;:(") + "\u2026"


@router.get("/roles")
def roles(user=User):
    """Role -> permissions matrix, plus the agent's own tool permissions by risk level."""
    perms = sorted({p for ps in auth.ROLE_PERMISSIONS.values() for p in ps if p != "*"})
    return {
        "roles": [{"role": r, "description": auth.ROLE_DESCRIPTIONS.get(r, ""), "all": "*" in ps,
                   "permissions": sorted(ps - {"*"})} for r, ps in auth.ROLE_PERMISSIONS.items()],
        "permissions": perms,
        "agent_tools": [{"name": t.name, "risk": t.risk, "enabled": registry.allowed(t),
                         "description": _summary(t.description)} for t in registry.TOOLS.values()],
    }


# ------------------------------------------------------------------ system

@router.get("/admin/system")
def system(user=User):
    auth.require(user, "case.view_all")
    s = config.settings
    tables = ["cases", "messages", "audit_log", "llm_calls", "fix_attempts", "pull_requests", "tickets", "approvals",
              "decisions", "conflicts", "knowledge", "notifications", "followups", "feedback", "embeddings"]
    return {
        "uptime_s": int(time.time() - STARTED), "python": platform.python_version(),
        "db_bytes": s.db_path.stat().st_size if s.db_path.exists() else 0,
        "tables": {t: db.q1(f"SELECT COUNT(*) AS n FROM {t}")["n"] for t in tables},
        "worker_running": workflow.worker_running(), "worker_enabled": s.background_workers,
        "followup_interval_s": s.followup_interval_s,
        "live_clients": events.bus.subscriber_count,
        "agent": {"max_agent_steps": s.max_agent_steps, "max_continuations": s.max_continuations,
                  "max_fix_attempts": s.max_fix_attempts, "autofix_enabled": s.autofix_enabled,
                  "history_messages": s.history_messages, "tool_result_max_chars": s.tool_result_max_chars,
                  "tools": len(registry.TOOLS),
                  "turn_time_budget": f"{round(s.max_turn_seconds / 60)} min" if s.max_turn_seconds > 0 else "Off",
                  "fact_check_replies": s.fact_check_replies,
                  "fault_auto_off": f"{s.fault_ttl_minutes:g} min" if s.fault_ttl_minutes > 0 else "Never"},
        "llm": {"provider": s.llm_provider, "model": s.llm_model, "base_url": s.llm_base_url,
                "configured": s.llm_configured, "min_interval_s": s.llm_min_interval_s, "timeout_s": s.llm_timeout_s,
                "max_retries": s.llm_max_retries, "temperature": s.llm_temperature,
                "cost_per_mtok_in": s.cost_per_mtok_in, "cost_per_mtok_out": s.cost_per_mtok_out,
                "presets": list(config.PROVIDER_PRESETS)},
        "embeddings": embeddings.status(),
        "busy_cases": db.q("SELECT id, title FROM cases WHERE busy=1"),
    }


@router.get("/admin/models")
def list_models(user=User):
    """Ask the provider which models this key can use (one network call)."""
    auth.require(user, "settings.manage")
    from resolver.llm.openai_compat import OpenAICompatClient
    s = config.settings
    if not s.llm_configured:
        raise HTTPException(409, "LLM provider is not configured")
    try:
        return {"current": s.llm_model, "models": OpenAICompatClient.shared(s).list_models()}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"provider did not return a model list: {type(e).__name__}: {str(e)[:200]}")


@router.post("/admin/model")
def set_model(body: ModelIn, user=User):
    """Switch the model at runtime (until restart). The API key and provider stay in the environment.

    The name is checked against the provider's model list when the provider publishes one, so a typo cannot
    silently break every agent turn."""
    auth.require(user, "settings.manage")
    s = config.settings
    model = body.model.strip()
    if s.llm_configured:
        from resolver.llm.openai_compat import OpenAICompatClient
        try:
            available = OpenAICompatClient.shared(s).list_models()
        except Exception:  # noqa: BLE001 - provider without a model list: accept the name as given
            available = []
        if available and model not in available and f"models/{model}" not in available:
            raise HTTPException(400, f"the provider does not offer a model named '{model}'")
    old, s.llm_model = s.llm_model, model
    db.audit("settings.model_changed", {"from": old, "to": s.llm_model}, actor_type="user", actor_id=user["id"])
    return {"ok": True, "model": s.llm_model}


@router.get("/audit")
def audit(limit: int = 200, before_id: int | None = None, action: str = "", case_id: int | None = None,
          failed_only: bool = False, user=User):
    auth.require(user, "case.view_all")
    clauses, params = [], []
    if before_id:
        clauses.append("id < ?")
        params.append(before_id)
    if action:
        clauses.append("action LIKE ?")
        params.append(f"{action}%")
    if case_id is not None:
        clauses.append("case_id = ?")
        params.append(case_id)
    if failed_only:
        clauses.append("ok = 0")
    if auth.is_persona(user):   # a demo persona: nothing about registered people or their cases
        clauses.append(auth.persona_case_filter(user))
        clauses.append("action NOT LIKE 'account.%' AND (actor_id IS NULL OR actor_id NOT IN (SELECT user_id FROM accounts))")
    if not action.startswith("followups"):
        # Databases from older versions hold one 'followups.run' row per idle minute; the worker now only writes
        # a row when it did something. Hide the idle ones unless someone asks for follow-up entries explicitly.
        clauses.append("NOT (action = 'followups.run' AND COALESCE(json_extract(details, '$.manual'), 0) = 0 AND "
                       "COALESCE(json_extract(details, '$.followups'), 0) + COALESCE(json_extract(details, '$.reminders'), 0) "
                       "+ COALESCE(json_extract(details, '$.retries'), 0) + COALESCE(json_extract(details, '$.live_checks'), 0) = 0)")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return db.q(f"SELECT * FROM audit_log {where} ORDER BY id DESC LIMIT ?", (*params, max(1, min(limit, 500))))


# ------------------------------------------------------------------ demo & fault injection

@router.get("/admin/faults")
def get_faults(user=User):
    auth.require(user, "faults.manage")
    out = []
    for name, description in FAULTS.items():
        enabled = db.fault_enabled(name)  # also switches off a fault whose time is up
        row = db.q1("SELECT * FROM faults WHERE name=?", (name,)) or {}
        out.append({"name": name, "description": description, "enabled": enabled,
                    "expires_at": db.fault_expires_at(row) if enabled else None})
    return out


@router.post("/admin/faults")
def set_fault(body: FaultIn, user=User):
    auth.require(user, "faults.manage")
    if body.name not in FAULTS:
        raise HTTPException(400, "unknown fault")
    db.execute("INSERT OR REPLACE INTO faults (name, enabled, enabled_at) VALUES (?, ?, ?)",
               (body.name, int(body.enabled), db.now() if body.enabled else None))
    db.audit("fault.toggled", {"name": body.name, "enabled": body.enabled,
                               "ttl_minutes": config.settings.fault_ttl_minutes}, actor_type="user", actor_id=user["id"])
    return {"ok": True}


@router.post("/admin/run-followups")
def run_followups(advance_hours: float = 0, user=User):
    auth.require(user, "followups.run")
    return workflow.run_followups(advance_hours, manual=True)


@router.post("/admin/reset-sandbox")
def reset_sandbox(user=User):
    auth.require(user, "sandbox.reset")
    delivery.reset_production(user)
    db.audit("sandbox.reset", {}, actor_type="user", actor_id=user["id"])
    return {"ok": True}
