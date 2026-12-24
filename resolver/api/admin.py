"""Administration: system health, model configuration, roles, audit log, and the demo / fault-injection controls."""
import platform
import time

from fastapi import APIRouter, HTTPException

from resolver import auth, config, db, embeddings, events, sandbox, workflow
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
    return {"ok": True, "uptime_s": int(time.time() - STARTED),
            "llm": {"provider": s.llm_provider, "model": s.llm_model, "configured": s.llm_configured,
                    "base_url": s.llm_base_url},
            "autofix_enabled": s.autofix_enabled, "embeddings": embeddings.status()["enabled"]}


@router.get("/users")
def users():
    """The seeded personas (public: the sign-in screen lists them)."""
    return db.q("SELECT * FROM users ORDER BY CASE role WHEN 'requester' THEN 0 WHEN 'pm' THEN 1 WHEN 'engineer' "
                "THEN 2 WHEN 'compliance' THEN 3 ELSE 4 END, name")


@router.get("/me")
def me(user=User):
    return {**user, "permissions": sorted(auth.ROLE_PERMISSIONS.get(user["role"], []))}


@router.get("/roles")
def roles(user=User):
    """Role -> permissions matrix, plus the agent's own tool permissions by risk level."""
    perms = sorted({p for ps in auth.ROLE_PERMISSIONS.values() for p in ps if p != "*"})
    return {
        "roles": [{"role": r, "description": auth.ROLE_DESCRIPTIONS.get(r, ""), "all": "*" in ps,
                   "permissions": sorted(ps - {"*"})} for r, ps in auth.ROLE_PERMISSIONS.items()],
        "permissions": perms,
        "agent_tools": [{"name": t.name, "risk": t.risk, "enabled": registry.allowed(t),
                         "description": t.description.split("\n")[0][:200]} for t in registry.TOOLS.values()],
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
        "worker_running": workflow.worker_running(), "followup_interval_s": s.followup_interval_s,
        "live_clients": events.bus.subscriber_count,
        "agent": {"max_agent_steps": s.max_agent_steps, "max_continuations": s.max_continuations,
                  "max_fix_attempts": s.max_fix_attempts, "autofix_enabled": s.autofix_enabled,
                  "history_messages": s.history_messages, "tool_result_max_chars": s.tool_result_max_chars,
                  "tools": len(registry.TOOLS)},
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
    """Switch the model at runtime (until restart). The API key and provider stay in the environment."""
    auth.require(user, "settings.manage")
    s = config.settings
    old, s.llm_model = s.llm_model, body.model.strip()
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
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return db.q(f"SELECT * FROM audit_log {where} ORDER BY id DESC LIMIT ?", (*params, max(1, min(limit, 500))))


# ------------------------------------------------------------------ demo & fault injection

@router.get("/admin/faults")
def get_faults(user=User):
    rows = {r["name"]: bool(r["enabled"]) for r in db.q("SELECT * FROM faults")}
    return [{"name": n, "description": d, "enabled": rows.get(n, False)} for n, d in FAULTS.items()]


@router.post("/admin/faults")
def set_fault(body: FaultIn, user=User):
    auth.require(user, "faults.manage")
    if body.name not in FAULTS:
        raise HTTPException(400, "unknown fault")
    db.execute("INSERT OR REPLACE INTO faults (name, enabled) VALUES (?, ?)", (body.name, int(body.enabled)))
    db.audit("fault.toggled", {"name": body.name, "enabled": body.enabled}, actor_type="user", actor_id=user["id"])
    return {"ok": True}


@router.post("/admin/run-followups")
def run_followups(advance_hours: float = 0, user=User):
    auth.require(user, "followups.run")
    return workflow.run_followups(advance_hours, manual=True)


@router.post("/admin/reset-sandbox")
def reset_sandbox(user=User):
    auth.require(user, "sandbox.reset")
    sandbox.ensure_prod(reset=True)
    db.audit("sandbox.reset", {}, actor_type="user", actor_id=user["id"])
    return {"ok": True}
