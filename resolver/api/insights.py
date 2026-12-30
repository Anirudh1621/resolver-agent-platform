"""Dashboard overview, analytics and evaluation results."""
import json
import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse

from resolver import auth, config, db, events, metrics, presentation, workflow
from resolver.api.deps import User

router = APIRouter(prefix="/api", tags=["insights"])
EVAL_DIR = config.ROOT / "evals" / "results"
KEY_EVENTS = ("case.created", "case.status", "case.reclassified", "case.escalated", "case.duplicate", "approval.decided",
              "deploy.merged", "deploy.checked", "deploy.failed", "deploy.recovery_required", "conflict.resolved", "fix.tests", "ticket.updated", "feedback", "prd.decision",
              "turn.llm_error", "turn.step_budget_exhausted", "fault.toggled", "sandbox.reset")


@router.get("/metrics")
def get_metrics(user=User):
    return metrics.compute(case_ids=auth.visible_case_ids(user))


@router.get("/analytics")
def get_analytics(user=User):
    return metrics.analytics(auth.visible_case_ids(user))


@router.get("/overview")
def overview(user=User):
    """Everything the home dashboard needs in one call, scoped to what the user may see."""
    ids = auth.visible_case_ids(user)
    where, params = metrics._scope(ids, "id")
    cases = db.q(f"SELECT id, title, status, priority, busy, needs_human, pending_retry, last_error, classification, "
                 f"requester_id, updated_at FROM cases {where} ORDER BY updated_at DESC", params)
    a = metrics.analytics(ids)
    s = config.settings
    approvals = [r for r in db.q("SELECT a.id, a.kind, a.case_id, a.summary, a.requested_role, a.created_at, "
                                 "c.title AS case_title FROM approvals a JOIN cases c ON c.id=a.case_id "
                                 "WHERE a.status='pending' ORDER BY a.id")
                 if user["role"] in (r["requested_role"], "admin") and auth.may_act_on_case(user, r["case_id"])]
    conflicts = db.q(f"SELECT id, case_id FROM conflicts WHERE status='open' AND {auth.persona_case_filter(user)}") \
        if auth.has_perm(user, "conflict.resolve") else []
    unread = db.q1(f"SELECT COUNT(*) AS n FROM notifications WHERE read=0 AND recipient IN (?, ?) AND {auth.persona_case_filter(user)}",
                   (user["id"], f"role:{user['role']}"))["n"]
    last_calls = db.q("SELECT ts, ok, latency_ms, error, model FROM llm_calls ORDER BY id DESC LIMIT 50")
    awhere, aparams = metrics._scope(ids)
    joiner = "AND" if awhere else "WHERE"
    recent = db.q(f"SELECT a.id, a.ts, a.case_id, a.actor_type, a.actor_id, a.action, a.details, a.ok, c.title AS case_title "
                  f"FROM audit_log a LEFT JOIN cases c ON c.id=a.case_id {awhere.replace('case_id', 'a.case_id')} {joiner} "
                  f"a.action IN ({','.join('?' * len(KEY_EVENTS))}) ORDER BY a.id DESC LIMIT 14", (*aparams, *KEY_EVENTS))
    attention = [c for c in cases if c["needs_human"] or c["last_error"] or c["status"] in ("escalated", "reopened")]
    return {
        "user": {**user, "permissions": sorted(auth.ROLE_PERMISSIONS.get(user["role"], []))},
        "counts": {
            "total": len(cases),
            "active": sum(1 for c in cases if c["status"] in metrics.OPEN_STATUSES),
            "resolved": sum(1 for c in cases if c["status"] == "resolved"),
            "escalated": sum(1 for c in cases if c["status"] == "escalated"),
            "waiting_on_humans": sum(1 for c in cases if c["status"] in metrics.WAITING_STATUSES or c["needs_human"]),
            "my_approvals": len(approvals), "open_conflicts": len(conflicts), "unread_notifications": unread,
        },
        "outcomes": a["outcomes"], "series": a["series"], "bucket": a["bucket"],
        "llm_summary": {k: a["llm"][k] for k in ("calls", "failed", "prompt_tokens", "completion_tokens",
                                                 "latency_ms_p50", "latency_ms_p95", "cost_usd")},
        "approvals": approvals[:6],
        "attention": [{"id": c["id"], "title": c["title"], "status": c["status"], "needs_human": bool(c["needs_human"]),
                       "error": (c["last_error"] or "")[:200]} for c in attention[:6]],
        "recent_cases": [{"id": c["id"], "title": c["title"], "status": c["status"], "priority": c["priority"],
                          "category": (c["classification"] or {}).get("category"), "busy": bool(c["busy"]),
                          "updated_at": c["updated_at"]} for c in cases[:6]],
        "activity": recent if auth.staff(user) else [presentation.for_user(r["case_id"], user).activity(r) for r in recent],
        "health": {
            "llm": {"provider": s.llm_provider, "model": s.llm_model, "configured": s.llm_configured},
            "last_call": last_calls[0] if last_calls else None,
            "recent_error_rate": round(sum(1 for c in last_calls if not c["ok"]) / len(last_calls), 3) if last_calls else None,
            "busy_cases": sum(1 for c in cases if c["busy"]),
            "pending_retries": sum(1 for c in cases if c["pending_retry"] and not c["busy"]),
            "needs_human": sum(1 for c in cases if c["needs_human"]),
            "faults": [r["name"] for r in db.q("SELECT name FROM faults WHERE enabled=1") if db.fault_enabled(r["name"])],
            "worker_running": workflow.worker_running(),
            "worker_enabled": s.background_workers,
            "live_clients": events.bus.subscriber_count,
            "autofix_enabled": s.autofix_enabled,
        },
    }


# ------------------------------------------------------------------ evaluation results

_ROW = re.compile(r"^\|\s*(?P<case>[A-Z]\d+[^|]*?)\s*\|\s*(?P<result>PASS|FAIL|ERROR)\s*\|\s*(?P<checks>[^|]*)\|"
                  r"\s*(?P<category>[^|]*)\|\s*(?P<status>[^|]*)\|\s*(?P<calls>[^|]*)\|\s*(?P<tokens>[^|]*)\|\s*(?P<time>[^|]*)\|")


def _expected_categories() -> dict[str, list[str]]:
    try:
        cases = json.loads((config.ROOT / "evals" / "cases.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {c["id"]: c.get("expect", {}).get("category_in") for c in cases if c.get("expect", {}).get("category_in")}


def parse_eval_report(name: str, text: str, expected: dict[str, list[str]]) -> dict:
    model = re.search(r"Model:\s*`([^`]+)`", text)
    rows = []
    for line in text.splitlines():
        m = _ROW.match(line)
        if m:
            r = {k: v.strip() for k, v in m.groupdict().items()}
            want = expected.get(r["case"])
            r["expected_category"] = want
            r["category_correct"] = (r["category"] in want) if want else None
            rows.append(r)
    failed = re.findall(r"^- (.+)$", text.split("## Failed checks", 1)[1], re.M) if "## Failed checks" in text else []
    return {"name": name, "model": model.group(1) if model else None, "cases": rows,
            "passed": sum(1 for r in rows if r["result"] == "PASS"), "total": len(rows), "failed_checks": failed}


@router.get("/evals")
def eval_runs(user=User):
    """Every committed eval run (real-model results), newest first, plus classification accuracy against the
    expected category of each eval case."""
    expected = _expected_categories()
    runs = [parse_eval_report(p.stem, p.read_text(encoding="utf-8"), expected)
            for p in sorted(EVAL_DIR.glob("2*.md"), reverse=True)]
    graded = [r["category_correct"] for run in runs for r in run["cases"] if r["category_correct"] is not None]
    return {"runs": runs,
            "summary": {"runs": len(runs), "case_runs": sum(r["total"] for r in runs),
                        "passed": sum(r["passed"] for r in runs),
                        "classification_graded": len(graded), "classification_correct": sum(graded),
                        "classification_accuracy": round(sum(graded) / len(graded), 3) if graded else None}}


@router.get("/evals/{name}", response_class=PlainTextResponse)
def eval_run(name: str, user=User):
    if not re.fullmatch(r"\d{8}-\d{6}|latest", name):
        raise HTTPException(400, "invalid report name")
    path = EVAL_DIR / f"{name}.md"
    if not path.exists():
        raise HTTPException(404, "no such report")
    return path.read_text(encoding="utf-8")
