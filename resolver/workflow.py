"""Human-in-the-loop actions and the follow-up worker.

Every human action is permission-checked (RBAC), audited, posted to the case timeline as an event and then
hands control back to the agent, which decides what to do next (notify, verify, create tickets, reopen...).
"""
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import HTTPException

from resolver import auth, config, db, knowledge, sandbox
from resolver.agent import orchestrator
from resolver.agent.tools_case import CATEGORIES
from resolver.agent.tools_product import get_prd, snapshot_prd


def _event_and_wake(case_id: int, text: str, actor_id: str, trigger: str, wake: bool = True) -> None:
    db.add_message(case_id, "event", text, author_id=actor_id)
    if wake:
        orchestrator.submit_turn(case_id, trigger)


# ------------------------------------------------------------------ cases & messages

def create_case(user: dict, text: str, wake: bool = True) -> int:
    auth.require(user, "case.create")
    text = text.strip()
    if not text:
        raise HTTPException(400, "empty request")
    title = text.split("\n")[0][:80]
    cid = db.insert("cases", {"title": title, "description": text, "requester_id": user["id"],
                              "participants": [user["id"]], "created_at": db.now(), "updated_at": db.now()})
    db.add_message(cid, "user", text, author_id=user["id"])
    db.audit("case.created", {"text": text}, case_id=cid, actor_type="user", actor_id=user["id"])
    if wake:
        orchestrator.submit_turn(cid, "new_case")
    return cid


def post_message(user: dict, case_id: int, text: str, wake: bool = True) -> None:
    auth.require(user, "case.message")
    case = _case_or_404(case_id)
    parts = set(case["participants"] or [])
    if user["id"] not in parts:
        db.update_case(case_id, participants=sorted(parts | {user["id"]}))
    db.add_message(case_id, "user", text, author_id=user["id"])
    db.audit("case.message", {"text": text[:500]}, case_id=case_id, actor_type="user", actor_id=user["id"])
    if wake:
        orchestrator.submit_turn(case_id, "user_message")


def add_participant(user: dict, case_id: int, participant_id: str) -> None:
    """Staff can loop a stakeholder into a case (they can then view it and reply)."""
    auth.require(user, "case.view_all")
    case = _case_or_404(case_id)
    other = auth.get_user(participant_id)
    if not other:
        raise HTTPException(404, "unknown user")
    parts = set(case["participants"] or [])
    if participant_id in parts:
        return
    db.update_case(case_id, participants=sorted(parts | {participant_id}))
    db.notify(participant_id, f"{user['name']} added you to case #{case_id}: {case['title']}", case_id)
    db.audit("case.participant_added", {"participant": participant_id}, case_id=case_id, actor_type="user", actor_id=user["id"])
    db.add_message(case_id, "event", f"{user['name']} added {other['name']} ({other['title']}) to the case.", author_id=user["id"])


def _case_or_404(case_id: int) -> dict:
    case = db.get_case(case_id)
    if not case:
        raise HTTPException(404, "case not found")
    return case


def close_case(user: dict, case_id: int, comment: str) -> None:
    auth.require(user, "case.close")
    _case_or_404(case_id)
    db.update_case(case_id, status="closed")
    db.audit("case.closed", {"comment": comment}, case_id=case_id, actor_type="user", actor_id=user["id"])
    _event_and_wake(case_id, f"{user['name']} closed the case. {comment}", user["id"], "closed", wake=False)


# ------------------------------------------------------------------ approvals

def decide_approval(user: dict, approval_id: int, decision: str, comment: str = "", wake: bool = True) -> dict:
    ap = db.q1("SELECT * FROM approvals WHERE id=?", (approval_id,))
    if not ap:
        raise HTTPException(404, "approval not found")
    if ap["status"] != "pending":
        raise HTTPException(409, f"approval is already {ap['status']}")
    if decision not in ("approved", "rejected"):
        raise HTTPException(400, "decision must be approved or rejected")
    auth.require(user, f"approve:{ap['kind']}")
    if user["role"] not in (ap["requested_role"], "admin"):
        raise HTTPException(403, f"this approval is assigned to role '{ap['requested_role']}'")
    db.update("approvals", "id", approval_id, {"status": decision, "decided_by": user["id"], "comment": comment,
                                               "decided_at": db.now()})
    case_id = ap["case_id"]
    extra = ""
    if ap["kind"] == "prd":
        prd = get_prd(case_id)
        if prd:
            new_status = "approved" if decision == "approved" else "draft"
            snapshot_prd(case_id, prd["sections"], f"{decision} by {user['id']}: {comment}", user["id"], new_status)
            if decision == "approved":
                extra = " The PRD is now approved and locked: create the engineering tickets from it (do not edit it)."
    elif ap["kind"] == "pr_merge":
        pr_id = int(ap["subject_ref"].split("-")[1])
        pr = db.q1("SELECT * FROM pull_requests WHERE id=?", (pr_id,))
        if decision == "approved":
            attempt = db.q1("SELECT * FROM fix_attempts WHERE id=?", (pr["attempt_id"],))
            sandbox.merge_to_prod(Path(attempt["workspace"]), attempt["changed_files"])
            db.update("pull_requests", "id", pr_id, {"status": "merged", "reviewer_id": user["id"],
                                                     "review_comment": comment, "updated_at": db.now()})
            db.audit("deploy.merged", {"pr": pr_id, "files": attempt["changed_files"]}, case_id=case_id,
                     actor_type="user", actor_id=user["id"])
            extra = " The change is merged and deployed to the sample service; verify it against the original problem."
        else:
            db.update("pull_requests", "id", pr_id, {"status": "rejected", "reviewer_id": user["id"],
                                                     "review_comment": comment, "updated_at": db.now()})
    db.audit("approval.decided", {"id": approval_id, "kind": ap["kind"], "decision": decision, "comment": comment},
             case_id=case_id, actor_type="user", actor_id=user["id"])
    _event_and_wake(case_id, f"{user['name']} ({user['role']}) {decision} AP-{approval_id} ({ap['kind']}"
                             f"{', ' + ap['subject_ref'] if ap['subject_ref'] else ''}). Comment: {comment or '-'}.{extra}",
                    user["id"], "approval", wake)
    return {"ok": True}


# ------------------------------------------------------------------ conflicts

def resolve_conflict(user: dict, conflict_id: int, outcome: str, statement: str = "", comment: str = "",
                     wake: bool = True) -> dict:
    c = db.q1("SELECT * FROM conflicts WHERE id=?", (conflict_id,))
    if not c:
        raise HTTPException(404, "conflict not found")
    if c["status"] != "open":
        raise HTTPException(409, "conflict already resolved")
    auth.require(user, "conflict.resolve")
    old = db.q1("SELECT * FROM decisions WHERE id=?", (c["decision_id"],))
    if outcome == "keep_existing":
        resolution = f"kept D-{old['id']}: {old['statement']}"
    elif outcome in ("accept_new", "custom"):
        new_statement = c["proposed_statement"] if outcome == "accept_new" else statement.strip()
        if not new_statement:
            raise HTTPException(400, "statement required for custom resolution")
        new_id = db.insert("decisions", {"case_id": c["case_id"], "topic": old["topic"], "statement": new_statement,
                                         "status": "agreed", "source_user": user["id"], "agreed_by": user["id"],
                                         "created_at": db.now(), "updated_at": db.now()})
        db.update("decisions", "id", old["id"], {"status": "superseded", "superseded_by": new_id, "updated_at": db.now()})
        resolution = f"D-{old['id']} superseded by D-{new_id}: {new_statement}"
    else:
        raise HTTPException(400, "outcome must be keep_existing, accept_new or custom")
    db.update("conflicts", "id", conflict_id, {"status": "resolved", "resolution": f"{resolution}. {comment}".strip(),
                                               "resolved_by": user["id"], "resolved_at": db.now()})
    prd = get_prd(c["case_id"])
    if prd:
        snapshot_prd(c["case_id"], prd["sections"], f"conflict CF-{conflict_id} resolved: {resolution}", user["id"],
                     "draft" if prd["status"] == "approved" and outcome != "keep_existing" else None)
    db.audit("conflict.resolved", {"id": conflict_id, "outcome": outcome, "resolution": resolution},
             case_id=c["case_id"], actor_type="user", actor_id=user["id"])
    _event_and_wake(c["case_id"], f"{user['name']} resolved conflict CF-{conflict_id}: {resolution}. {comment}",
                    user["id"], "conflict_resolved", wake)
    return {"ok": True, "resolution": resolution}


# ------------------------------------------------------------------ tickets

def update_ticket(user: dict, ticket_id: int, status: str, blocked_reason: str = "", comment: str = "",
                  wake: bool = True) -> dict:
    auth.require(user, "ticket.update")
    t = db.q1("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    if not t:
        raise HTTPException(404, "ticket not found")
    if status not in ("todo", "in_progress", "blocked", "done", "wont_do"):
        raise HTTPException(400, "invalid status")
    db.update("tickets", "id", ticket_id, {"status": status, "blocked_reason": blocked_reason if status == "blocked" else None,
                                           "updated_at": db.now()})
    db.audit("ticket.updated", {"id": ticket_id, "from": t["status"], "to": status, "comment": comment},
             case_id=t["case_id"], actor_type="user", actor_id=user["id"])
    text = f"{user['name']} moved TKT-{ticket_id} '{t['title']}' from {t['status']} to {status}."
    if blocked_reason and status == "blocked":
        text += f" Blocked: {blocked_reason}."
    if comment:
        text += f" Comment: {comment}"
    _event_and_wake(t["case_id"], text, user["id"], "ticket_update", wake and status in ("blocked", "done", "wont_do"))
    return {"ok": True}


# ------------------------------------------------------------------ feedback -> learning

def give_feedback(user: dict, case_id: int, target: str, verdict: str, correction: str = "", comment: str = "",
                  wake: bool = True) -> dict:
    auth.require(user, "case.feedback")
    case = _case_or_404(case_id)
    if target not in ("classification", "response", "resolution") or verdict not in ("correct", "incorrect"):
        raise HTTPException(400, "invalid feedback")
    fid = db.insert("feedback", {"case_id": case_id, "user_id": user["id"], "target": target, "verdict": verdict,
                                 "correction": correction, "comment": comment, "created_at": db.now()})
    db.audit("feedback", {"target": target, "verdict": verdict, "correction": correction, "comment": comment},
             case_id=case_id, actor_type="user", actor_id=user["id"])
    if verdict == "correct":
        return {"ok": True, "feedback_id": fid}

    cls = case["classification"] or {}
    if target == "classification":
        if correction not in CATEGORIES:
            raise HTTPException(400, f"correction must be one of {CATEGORIES}")
        entry = {"category": correction, "confidence": 1.0, "rationale": f"Human correction by {user['name']}: {comment}",
                 "evidence": [], "at": db.now(), "by": user["id"]}
        db.update_case(case_id, classification={**entry, "history": cls.get("history", []) + [entry]})
        lesson = (f"A request like \"{case['description'][:220]}\" was classified by the agent as "
                  f"'{cls.get('category')}', but {user['name']} ({user['title']}) corrected it to '{correction}'. "
                  f"Reason: {comment or 'not given'}.")
        text = f"{user['name']} corrected the classification: {cls.get('category')} -> {correction}. {comment}"
    else:
        lesson = (f"On a request like \"{case['description'][:200]}\", {user['name']} ({user['title']}) marked the "
                  f"agent's {target} as incorrect: {comment or correction}")
        text = f"{user['name']} marked the agent's {target} as incorrect. {comment or correction}"
    knowledge.add_item(f"LESSON-{fid}", "lesson", f"Lesson from case #{case_id} ({target})", lesson, f"feedback:{fid}")
    _event_and_wake(case_id, text + " (Saved as a lesson for future cases.)", user["id"], "feedback", wake)
    return {"ok": True, "feedback_id": fid}


# ------------------------------------------------------------------ follow-ups / ownership

def run_followups(advance_hours: float = 0.0, manual: bool = False) -> dict:
    """Process due follow-ups, remind approvers, and retry turns that failed. `advance_hours` simulates time
    passing (for demos/evals). The periodic worker only writes an audit entry when it actually did something."""
    now = datetime.now(timezone.utc) + timedelta(hours=advance_hours)
    now_s = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    summary = {"followups": 0, "reminders": 0, "retries": 0}
    for f in db.q("SELECT * FROM followups WHERE status='pending' AND due_at <= ?", (now_s,)):
        db.update("followups", "id", f["id"], {"status": "done"})
        _event_and_wake(f["case_id"], f"[FOLLOW-UP DUE] {f['reason']}", "system", "followup")
        summary["followups"] += 1
    threshold = (now - timedelta(hours=config.settings.approval_reminder_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for ap in db.q("SELECT * FROM approvals WHERE status='pending' AND created_at <= ? "
                   "AND (last_reminded_at IS NULL OR last_reminded_at <= ?)", (threshold, threshold)):
        db.notify(f"role:{ap['requested_role']}", f"Reminder: approval AP-{ap['id']} ({ap['kind']}) on case "
                                                  f"#{ap['case_id']} is still pending: {ap['summary'][:120]}", ap["case_id"])
        db.update("approvals", "id", ap["id"], {"last_reminded_at": now_s})
        db.add_message(ap["case_id"], "event", f"Reminder sent to {ap['requested_role']} for pending AP-{ap['id']} ({ap['kind']}).",
                       author_id="system")
        summary["reminders"] += 1
    if config.settings.llm_configured or _llm_overridden():
        for c in db.q("SELECT id FROM cases WHERE pending_retry=1 AND busy=0"):
            orchestrator.submit_turn(c["id"], "retry")
            summary["retries"] += 1
    if manual or any(summary.values()):
        db.audit("followups.run", {**summary, "advance_hours": advance_hours, "manual": manual})
    return summary


def _llm_overridden() -> bool:
    from resolver import llm
    return llm._override is not None


_worker_started = False


def worker_running() -> bool:
    return _worker_started


def start_worker() -> None:
    global _worker_started
    if _worker_started or not config.settings.background_workers:
        return
    _worker_started = True

    def loop():
        while True:
            time.sleep(config.settings.followup_interval_s)
            try:
                run_followups()
            except Exception as e:  # keep the worker alive
                db.audit("followups.error", {"error": str(e)}, ok=False)

    threading.Thread(target=loop, name="followup-worker", daemon=True).start()


def startup() -> None:
    db.init_db()
    auth.seed_users()
    knowledge.load_knowledge_base()
    sandbox.ensure_prod()
    # Recovery: turns interrupted by a crash/restart are marked for retry.
    db.execute("UPDATE cases SET pending_retry=1, busy=0 WHERE busy=1")
