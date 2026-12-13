"""FastAPI application: REST API + single-page UI.

Run:  python -m uvicorn resolver.main:app --reload
"""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from resolver import auth, config, db, knowledge, metrics, sandbox, workflow
from resolver.agent import orchestrator
from resolver.agent.context import render_case_file
from resolver.agent.tools_product import PRD_SECTIONS, decisions, get_prd

STATIC = Path(__file__).parent / "static"
FAULTS = {
    "llm_down": "LLM provider unavailable: every model call fails",
    "malformed_tool_args": "The model's first tool call in a turn has malformed JSON arguments",
    "tests_fail": "A downstream regression makes every fix attempt's test run fail",
    "tool_timeout": "Database queries time out",
    "kb_unavailable": "Knowledge store is down",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    workflow.startup()
    for name in FAULTS:
        db.execute("INSERT OR IGNORE INTO faults (name, enabled) VALUES (?, 0)", (name,))
    workflow.start_worker()
    yield


app = FastAPI(title="Resolver - Autonomous AI Product & Engineering Agent", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
User = Depends(auth.current_user)


class TextIn(BaseModel):
    text: str


class DecisionIn(BaseModel):
    decision: str
    comment: str = ""


class ConflictIn(BaseModel):
    outcome: str
    statement: str = ""
    comment: str = ""


class TicketIn(BaseModel):
    status: str
    blocked_reason: str = ""
    comment: str = ""


class FeedbackIn(BaseModel):
    target: str
    verdict: str
    correction: str = ""
    comment: str = ""


class FaultIn(BaseModel):
    name: str
    enabled: bool


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    s = config.settings
    return {"ok": True, "llm": {"provider": s.llm_provider, "model": s.llm_model, "configured": s.llm_configured,
                                "base_url": s.llm_base_url}, "autofix_enabled": s.autofix_enabled}


@app.get("/api/users")
def users():
    return db.q("SELECT * FROM users ORDER BY role, name")


@app.get("/api/me")
def me(user=User):
    return {**user, "permissions": sorted(auth.ROLE_PERMISSIONS.get(user["role"], []))}


# ------------------------------------------------------------------ cases

@app.get("/api/cases")
def list_cases(user=User):
    cases = db.q("SELECT id, title, status, requester_id, participants, classification, priority, busy, "
                 "needs_human, updated_at FROM cases ORDER BY updated_at DESC")
    out = []
    for c in cases:
        if auth.can_view_case(user, c):
            c["category"] = (c.pop("classification") or {}).get("category")
            out.append(c)
    return out


@app.post("/api/cases")
def create_case(body: TextIn, user=User):
    return {"id": workflow.create_case(user, body.text)}


def _visible_case(case_id: int, user: dict) -> dict:
    case = db.get_case(case_id)
    if not case:
        raise HTTPException(404, "case not found")
    if not auth.can_view_case(user, case):
        raise HTTPException(403, "not allowed to view this case")
    return case


@app.get("/api/cases/{case_id}")
def get_case(case_id: int, user=User):
    case = _visible_case(case_id, user)
    prd = get_prd(case_id)
    return {
        "case": case,
        "messages": db.q("SELECT * FROM messages WHERE case_id=? ORDER BY id", (case_id,)),
        "prd": prd, "prd_sections": PRD_SECTIONS,
        "prd_versions": db.q("SELECT version, change_note, author, created_at FROM prd_versions WHERE case_id=? ORDER BY version DESC", (case_id,)),
        "decisions": decisions(case_id),
        "conflicts": db.q("SELECT * FROM conflicts WHERE case_id=? ORDER BY id", (case_id,)),
        "attempts": db.q("SELECT id, attempt_no, hypothesis, root_cause, changed_files, diff, test_status, test_output, created_at "
                         "FROM fix_attempts WHERE case_id=? ORDER BY id", (case_id,)),
        "pull_requests": db.q("SELECT * FROM pull_requests WHERE case_id=? ORDER BY id", (case_id,)),
        "tickets": db.q("SELECT * FROM tickets WHERE case_id=? ORDER BY id", (case_id,)),
        "approvals": db.q("SELECT * FROM approvals WHERE case_id=? ORDER BY id", (case_id,)),
        "followups": db.q("SELECT * FROM followups WHERE case_id=? ORDER BY id", (case_id,)),
        "feedback": db.q("SELECT * FROM feedback WHERE case_id=? ORDER BY id", (case_id,)),
        "activity": db.q("SELECT * FROM audit_log WHERE case_id=? ORDER BY id DESC LIMIT 300", (case_id,)),
        "metrics": metrics.compute(case_id),
    }


@app.get("/api/cases/{case_id}/context", response_class=PlainTextResponse)
def case_context(case_id: int, user=User):
    """The exact case file the agent sees (for debugging / explaining decisions)."""
    _visible_case(case_id, user)
    return render_case_file(case_id)


@app.post("/api/cases/{case_id}/messages")
def post_message(case_id: int, body: TextIn, user=User):
    _visible_case(case_id, user)
    workflow.post_message(user, case_id, body.text)
    return {"ok": True}


@app.post("/api/cases/{case_id}/participants")
def add_participant(case_id: int, body: TextIn, user=User):
    workflow.add_participant(user, case_id, body.text.strip())
    return {"ok": True}


@app.post("/api/cases/{case_id}/retry")
def retry(case_id: int, user=User):
    _visible_case(case_id, user)
    db.audit("turn.manual_retry", {}, case_id=case_id, actor_type="user", actor_id=user["id"])
    orchestrator.submit_turn(case_id, "manual_retry")
    return {"ok": True}


@app.post("/api/cases/{case_id}/feedback")
def feedback(case_id: int, body: FeedbackIn, user=User):
    _visible_case(case_id, user)
    return workflow.give_feedback(user, case_id, body.target, body.verdict, body.correction, body.comment)


@app.post("/api/cases/{case_id}/close")
def close(case_id: int, body: TextIn, user=User):
    workflow.close_case(user, case_id, body.text)
    return {"ok": True}


@app.get("/api/cases/{case_id}/prd.md", response_class=PlainTextResponse)
def prd_markdown(case_id: int, user=User):
    case = _visible_case(case_id, user)
    prd = get_prd(case_id)
    if not prd:
        raise HTTPException(404, "no PRD")
    out = [f"# PRD: {case['title']}  (v{prd['version']}, {prd['status']})\n"]
    for s in PRD_SECTIONS:
        if prd["sections"].get(s):
            out.append(f"## {s.replace('_', ' ').title()}\n{prd['sections'][s]}\n")
    decs = decisions(case_id)
    if decs:
        out.append("## Decisions\n" + "\n".join(f"- D-{d['id']} [{d['status']}] {d['topic']}: {d['statement']} "
                                                f"(agreed by {d['agreed_by'] or '-'})" for d in decs))
    return "\n".join(out)


# ------------------------------------------------------------------ human-in-the-loop

@app.get("/api/approvals")
def my_approvals(user=User):
    rows = db.q("SELECT a.*, c.title AS case_title FROM approvals a JOIN cases c ON c.id=a.case_id "
                "WHERE a.status='pending' ORDER BY a.id")
    return [r for r in rows if user["role"] in (r["requested_role"], "admin")]


@app.post("/api/approvals/{approval_id}/decide")
def decide(approval_id: int, body: DecisionIn, user=User):
    return workflow.decide_approval(user, approval_id, body.decision, body.comment)


@app.post("/api/conflicts/{conflict_id}/resolve")
def resolve_conflict(conflict_id: int, body: ConflictIn, user=User):
    return workflow.resolve_conflict(user, conflict_id, body.outcome, body.statement, body.comment)


@app.patch("/api/tickets/{ticket_id}")
def update_ticket(ticket_id: int, body: TicketIn, user=User):
    return workflow.update_ticket(user, ticket_id, body.status, body.blocked_reason, body.comment)


@app.get("/api/tickets")
def all_tickets(user=User):
    auth.require(user, "case.view_all")
    return db.q("SELECT * FROM tickets ORDER BY id DESC")


@app.get("/api/notifications")
def notifications(user=User):
    return db.q("SELECT * FROM notifications WHERE recipient IN (?, ?) ORDER BY id DESC LIMIT 50",
                (user["id"], f"role:{user['role']}"))


@app.post("/api/notifications/read")
def notifications_read(user=User):
    db.execute("UPDATE notifications SET read=1 WHERE recipient IN (?, ?)", (user["id"], f"role:{user['role']}"))
    return {"ok": True}


# ------------------------------------------------------------------ knowledge, metrics, admin

@app.get("/api/knowledge")
def search_knowledge(q: str = "", user=User):
    if not q:
        return db.q("SELECT id, kind, title, status, authority, updated_at, source FROM knowledge ORDER BY kind, id")
    return knowledge.search(q, k=8)


@app.get("/api/metrics")
def get_metrics(user=User):
    return metrics.compute()


@app.get("/api/audit")
def audit(limit: int = 200, user=User):
    auth.require(user, "case.view_all")
    return db.q("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))


@app.get("/api/admin/faults")
def get_faults(user=User):
    rows = {r["name"]: bool(r["enabled"]) for r in db.q("SELECT * FROM faults")}
    return [{"name": n, "description": d, "enabled": rows.get(n, False)} for n, d in FAULTS.items()]


@app.post("/api/admin/faults")
def set_fault(body: FaultIn, user=User):
    auth.require(user, "faults.manage")
    if body.name not in FAULTS:
        raise HTTPException(400, "unknown fault")
    db.execute("INSERT OR REPLACE INTO faults (name, enabled) VALUES (?, ?)", (body.name, int(body.enabled)))
    db.audit("fault.toggled", {"name": body.name, "enabled": body.enabled}, actor_type="user", actor_id=user["id"])
    return {"ok": True}


@app.post("/api/admin/run-followups")
def run_followups(advance_hours: float = 0, user=User):
    auth.require(user, "followups.run")
    return workflow.run_followups(advance_hours)


@app.post("/api/admin/reset-sandbox")
def reset_sandbox(user=User):
    auth.require(user, "sandbox.reset")
    sandbox.ensure_prod(reset=True)
    db.audit("sandbox.reset", {}, actor_type="user", actor_id=user["id"])
    return {"ok": True}
