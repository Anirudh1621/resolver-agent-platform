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
from resolver.agent.tools_case import notify_linked_duplicates
from resolver.agent.tools_product import (get_prd, open_conflicts, prd_approval_state, prd_fingerprint,
                                          refresh_prd_approvals, snapshot_prd)


def _sentences(*parts: str) -> str:
    """Join sentence fragments for a timeline event: skip empty ones and end each with exactly one full stop."""
    out = []
    for p in parts:
        p = (p or "").strip()
        if p:
            out.append(p if p.rstrip(")\"'")[-1:] in (".", "!", "?") else p + ".")
    return " ".join(out)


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
    if not auth.can_view_case(user, case):  # joining someone else's case needs a staff member to share it first
        raise HTTPException(403, "not allowed to post on this case: ask a staff member to add you as a participant")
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
    """An authorised, documented closure: staff with case.close, and a reason everyone on the case can read."""
    auth.require(user, "case.close")
    case = _case_or_404(case_id)
    if case["status"] == "closed":
        raise HTTPException(409, "case is already closed")
    if len((comment or "").strip()) < 5:
        raise HTTPException(400, "closing a case needs a short reason (it is shown to everyone on the case)")
    db.update_case(case_id, status="closed", pending_retry=0, next_retry_at=None)
    # A closed case must not wake the agent or sit in anyone's inbox: cancel what was still waiting on it.
    db.execute("UPDATE followups SET status='cancelled' WHERE case_id=? AND status='pending'", (case_id,))
    db.execute("UPDATE approvals SET status='superseded', comment='case closed', decided_at=? "
               "WHERE case_id=? AND status='pending'", (db.now(), case_id))
    db.execute("UPDATE pull_requests SET status='closed', review_comment='case closed', updated_at=? "
               "WHERE case_id=? AND status='open'", (db.now(), case_id))
    db.audit("case.closed", {"comment": comment}, case_id=case_id, actor_type="user", actor_id=user["id"])
    _event_and_wake(case_id, _sentences(f"{user['name']} closed the case", comment), user["id"], "closed", wake=False)
    if case["requester_id"] != user["id"]:
        db.notify(case["requester_id"], f"{user['name']} closed case #{case_id}: {comment[:160]}", case_id)
    notify_linked_duplicates(case_id, "closed")


def requester_owned(case: dict) -> bool:
    """Cases raised by a business requester must be confirmed by them (or closed by staff with a reason)."""
    requester = auth.get_user(case["requester_id"])
    return bool(requester and not auth.staff(requester))


def confirm_resolution(user: dict, case_id: int, comment: str = "", wake: bool = True) -> dict:
    """The requester confirms the delivered fix or answer solved their problem: the case is resolved."""
    case = _case_or_404(case_id)
    if user["id"] != case["requester_id"] and user["role"] != "admin":
        raise HTTPException(403, "only the requester can confirm that their problem is solved")
    if case["status"] != "awaiting_validation":
        raise HTTPException(409, f"there is nothing to confirm: the case is {case['status'].replace('_', ' ')}")
    blockers = _resolution_blockers(case_id)
    if blockers:
        raise HTTPException(409, "cannot resolve yet: " + "; ".join(blockers))
    resolution = case["resolution"] or case["summary"] or "Confirmed solved by the requester."
    db.update_case(case_id, status="resolved", confirmed_at=db.now(), confirmed_by=user["id"], resolution=resolution)
    cat = (case["classification"] or {}).get("category", "unknown")
    knowledge.add_item(f"CASE-{case_id}", "case_resolution", f"Case #{case_id}: {case['title']}",
                       f"Category: {cat}\nProblem: {case['summary'] or case['description']}\nResolution: {resolution}",
                       f"case:{case_id}")
    db.audit("case.confirmed", {"comment": comment}, case_id=case_id, actor_type="user", actor_id=user["id"])
    db.audit("case.status", {"from": case["status"], "to": "resolved", "reason": "confirmed by the requester"},
             case_id=case_id, actor_type="user", actor_id=user["id"])
    notify_linked_duplicates(case_id, "resolved")
    _event_and_wake(case_id, _sentences(f"{user['name']} confirmed the problem is solved", comment), user["id"],
                    "confirmed", wake=False)
    return {"ok": True, "status": "resolved"}


def reopen_case(user: dict, case_id: int, text: str, wake: bool = True) -> dict:
    """The requester (or staff) says the problem is not solved: the case goes back to the agent with their words."""
    case = _case_or_404(case_id)
    if not auth.can_view_case(user, case) or not auth.has_perm(user, "case.message"):
        raise HTTPException(403, "not allowed to reopen this case")
    if case["status"] not in ("awaiting_validation", "resolved", "closed"):
        raise HTTPException(409, f"only a delivered, resolved or closed case can be reopened (it is "
                                 f"{case['status'].replace('_', ' ')})")
    if not (text or "").strip():
        raise HTTPException(400, "say what is still wrong")
    db.update_case(case_id, status="reopened", needs_human=0, confirmed_at=None, confirmed_by=None)
    db.audit("case.reopened", {"text": text[:500]}, case_id=case_id, actor_type="user", actor_id=user["id"])
    db.audit("case.status", {"from": case["status"], "to": "reopened", "reason": "reopened by " + user["id"]},
             case_id=case_id, actor_type="user", actor_id=user["id"])
    db.add_message(case_id, "event", f"{user['name']} reopened the case.", author_id=user["id"])
    db.add_message(case_id, "user", text.strip(), author_id=user["id"])
    if wake:
        orchestrator.submit_turn(case_id, "reopened")
    return {"ok": True, "status": "reopened"}


def _resolution_blockers(case_id: int) -> list[str]:
    out = [f"PR-{p['id']} is still open" for p in db.q("SELECT id FROM pull_requests WHERE case_id=? AND status='open'", (case_id,))]
    out += [f"approval AP-{a['id']} ({a['kind']}) is pending"
            for a in db.q("SELECT id, kind FROM approvals WHERE case_id=? AND status='pending'", (case_id,))]
    out += [f"ticket TKT-{t['id']} is {t['status']}"
            for t in db.q("SELECT id, status FROM tickets WHERE case_id=? AND status NOT IN ('done','wont_do')", (case_id,))]
    return out


# ------------------------------------------------------------------ approvals

def _pr_merge_preflight(ap: dict) -> tuple[dict, dict]:
    """The PR behind a pr_merge approval, its fix attempt, and proof that merging it is still safe."""
    pr = db.q1("SELECT * FROM pull_requests WHERE id=?", (int((ap["subject_ref"] or "PR-0").split("-")[1]),))
    if not pr or pr["status"] != "open":
        raise HTTPException(409, f"{ap['subject_ref']} is no longer open ({pr['status'] if pr else 'missing'})")
    attempt = db.q1("SELECT * FROM fix_attempts WHERE id=?", (pr["attempt_id"],))
    try:
        sandbox.check_mergeable(Path(attempt["workspace"]), attempt["changed_files"], attempt["diff"])
    except sandbox.MergeError as e:
        raise HTTPException(409, str(e))
    from resolver.agent import tools_fix
    gate = tools_fix.repair_gate(attempt["id"])  # the evidence must still hold for this candidate on this data
    if not gate["ok"]:
        raise HTTPException(409, f"{gate['reason']} Reject this pull request and ask the agent to verify again.")
    return pr, attempt


def approval_blockers(ap: dict) -> list[str]:
    """Why approving this request would be refused right now (shown in the UI next to a disabled Approve button)."""
    if ap["status"] != "pending":
        return []
    out = []
    if ap["kind"] == "prd":
        prd = get_prd(ap["case_id"])
        if not prd:
            out.append("The PRD no longer exists.")
        elif ap.get("subject_hash") and ap["subject_hash"] != prd_fingerprint(ap["case_id"]):
            out.append(f"The PRD changed after this approval was requested (now v{prd['version']}). The agent must "
                       f"request approval again for the current version.")
        conflicts = open_conflicts(ap["case_id"])
        if conflicts:
            out.append(f"Open conflict{'s' if len(conflicts) > 1 else ''} "
                       f"{', '.join(f'CF-{c['id']}' for c in conflicts)} must be resolved first.")
    elif ap["kind"] == "pr_merge":
        from resolver.agent import tools_fix
        pr = db.q1("SELECT * FROM pull_requests WHERE id=?", (int((ap["subject_ref"] or "PR-0").split("-")[1]),))
        if not pr or pr["status"] != "open":
            out.append(f"{ap['subject_ref']} is no longer open.")
        else:
            gate = tools_fix.repair_gate(pr["attempt_id"])
            if not gate["ok"]:
                out.append(gate["reason"])
    return out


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
    pr = attempt = None
    if ap["kind"] == "pr_merge" and decision == "approved":
        pr, attempt = _pr_merge_preflight(ap)
    case_id = ap["case_id"]
    extra = ""
    # Check and claim in one transaction: the PRD version, the pending state and open conflicts are read and the
    # decision written atomically, so a conflict or an edit that lands between check and write cannot slip through.
    with db.tx():
        current = db.q1("SELECT * FROM approvals WHERE id=?", (approval_id,))
        if current["status"] != "pending":
            raise HTTPException(409, f"approval was already decided ({current['status']})")
        if ap["kind"] == "prd" and decision == "approved":
            blockers = approval_blockers(current)
            if blockers:
                raise HTTPException(409, " ".join(blockers))
        db.execute("UPDATE approvals SET status=?, decided_by=?, comment=?, decided_at=? WHERE id=?",
                   (decision, user["id"], comment, db.now(), approval_id))
        if ap["kind"] == "prd":
            prd = get_prd(case_id)
            if prd:
                new_status = "approved" if decision == "approved" else "draft"
                snapshot_prd(case_id, prd["sections"], f"{decision} by {user['id']}: {comment}", user["id"], new_status)
                if decision == "approved":
                    if not current["subject_hash"]:  # approval requested by an older version: bind it now
                        db.update("approvals", "id", approval_id, {"subject_hash": prd_fingerprint(case_id)})
                    extra = " The PRD is now approved and locked: create the engineering tickets from it (do not edit it)."
    if ap["kind"] == "pr_merge":
        if decision == "approved":
            try:
                sandbox.merge_to_prod(Path(attempt["workspace"]), attempt["changed_files"])
            except (OSError, ValueError) as e:  # nothing was decided after all: put the approval back
                db.update("approvals", "id", approval_id, {"status": "pending", "decided_by": None, "comment": None,
                                                           "decided_at": None})
                raise HTTPException(500, f"merge failed and the approval is still pending: {e}")
            db.update("pull_requests", "id", pr["id"], {"status": "merged", "reviewer_id": user["id"],
                                                        "review_comment": comment, "updated_at": db.now()})
            db.audit("deploy.merged", {"pr": pr["id"], "files": attempt["changed_files"]}, case_id=case_id,
                     actor_type="user", actor_id=user["id"])
            extra = "The change is merged and deployed to the sample service; verify it against the original problem."
        else:
            pr_id = int((ap["subject_ref"] or "PR-0").split("-")[1])
            db.execute("UPDATE pull_requests SET status='rejected', reviewer_id=?, review_comment=?, updated_at=? "
                       "WHERE id=? AND status='open'", (user["id"], comment, db.now(), pr_id))
    db.audit("approval.decided", {"id": approval_id, "kind": ap["kind"], "decision": decision, "comment": comment},
             case_id=case_id, actor_type="user", actor_id=user["id"])
    ref = f", {ap['subject_ref']}" if ap["subject_ref"] else ""
    _event_and_wake(case_id, _sentences(f"{user['name']} ({user['role']}) {decision} AP-{approval_id} ({ap['kind']}{ref})",
                                        f"Comment: {comment}" if comment.strip() else "", extra),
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
    if c.get("domain") == "compliance" and user["role"] not in ("compliance", "admin"):
        refs = ", ".join(c.get("policy_refs") or []) or "a compliance policy"
        raise HTTPException(403, f"CF-{conflict_id} is a compliance matter ({refs}): Compliance has the final say")
    old = db.q1("SELECT * FROM decisions WHERE id=?", (c["decision_id"],))
    if outcome not in ("keep_existing", "accept_new", "custom"):
        raise HTTPException(400, "outcome must be keep_existing, accept_new or custom")
    new_statement = c["proposed_statement"] if outcome == "accept_new" else statement.strip()
    if outcome == "custom" and not new_statement:
        raise HTTPException(400, "statement required for custom resolution")
    # Claim the conflict first (compare-and-set) so two arbiters cannot both apply a resolution.
    if not db.execute_count("UPDATE conflicts SET status='resolved', resolved_by=?, resolved_at=? WHERE id=? AND "
                            "status='open'", (user["id"], db.now(), conflict_id)):
        raise HTTPException(409, "conflict already resolved")
    if outcome == "keep_existing":
        resolution = f"kept D-{old['id']}: {old['statement']}"
    else:
        new_id = db.insert("decisions", {"case_id": c["case_id"], "topic": old["topic"], "statement": new_statement,
                                         "status": "agreed", "source_user": user["id"], "agreed_by": user["id"],
                                         "domain": c.get("domain") or "product", "policy_refs": c.get("policy_refs") or [],
                                         "created_at": db.now(), "updated_at": db.now()})
        db.update("decisions", "id", old["id"], {"status": "superseded", "superseded_by": new_id, "updated_at": db.now()})
        resolution = f"D-{old['id']} superseded by D-{new_id}: {new_statement}"
    db.update("conflicts", "id", conflict_id, {"resolution": _sentences(resolution, comment)})
    prd = get_prd(c["case_id"])
    if prd:
        snapshot_prd(c["case_id"], prd["sections"], f"conflict CF-{conflict_id} resolved: {resolution}", user["id"])
        refresh_prd_approvals(c["case_id"], f"conflict CF-{conflict_id} resolved: {resolution[:100]}")
    db.audit("conflict.resolved", {"id": conflict_id, "outcome": outcome, "resolution": resolution},
             case_id=c["case_id"], actor_type="user", actor_id=user["id"])
    _event_and_wake(c["case_id"], _sentences(f"{user['name']} resolved conflict CF-{conflict_id}: {resolution}", comment),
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
    text = _sentences(f"{user['name']} moved TKT-{ticket_id} '{t['title']}' from {t['status']} to {status}",
                      f"Blocked: {blocked_reason}" if blocked_reason and status == "blocked" else "",
                      f"Comment: {comment}" if comment else "")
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
        text = _sentences(f"{user['name']} corrected the classification: {cls.get('category')} -> {correction}", comment)
    else:
        lesson = (f"On a request like \"{case['description'][:200]}\", {user['name']} ({user['title']}) marked the "
                  f"agent's {target} as incorrect: {comment or correction}")
        text = _sentences(f"{user['name']} marked the agent's {target} as incorrect", comment or correction)
    knowledge.add_item(f"LESSON-{fid}", "lesson", f"Lesson from case #{case_id} ({target})", lesson, f"feedback:{fid}")
    _event_and_wake(case_id, _sentences(text, "(Saved as a lesson for future cases.)"), user["id"], "feedback", wake)
    return {"ok": True, "feedback_id": fid}


# ------------------------------------------------------------------ follow-ups / ownership

def run_followups(advance_hours: float = 0.0, manual: bool = False) -> dict:
    """Process due follow-ups, remind approvers, and retry turns that failed. `advance_hours` simulates time
    passing (for demos/evals). The periodic worker only writes an audit entry when it actually did something."""
    summary = {"followups": 0, "reminders": 0, "retries": 0}
    if config.settings.public_mode:  # read-only demo: nothing wakes the agent
        return summary
    now = datetime.now(timezone.utc) + timedelta(hours=advance_hours)
    now_s = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for f in db.q("SELECT f.*, c.status AS case_status FROM followups f JOIN cases c ON c.id = f.case_id "
                  "WHERE f.status='pending' AND f.due_at <= ?", (now_s,)):
        if f["case_status"] in ("closed", "duplicate"):  # nothing left to chase on this case
            db.update("followups", "id", f["id"], {"status": "cancelled"})
            continue
        # compare-and-set: a manual run and the background worker must not both fire the same follow-up
        if not db.execute_count("UPDATE followups SET status='done' WHERE id=? AND status='pending'", (f["id"],)):
            continue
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
        # Unprocessed input is retried at once; a failed turn only when its back-off has passed. A non-retryable
        # failure (bad key, unknown model) has no next_retry_at: retrying every minute would only repeat the error.
        for c in db.q("SELECT id FROM cases WHERE pending_retry=1 AND busy=0 AND "
                      "(last_error IS NULL OR (next_retry_at IS NOT NULL AND next_retry_at <= ?))", (now_s,)):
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
    # A restart may have fixed the configuration (new key or model): failed cases get one prompt retry.
    db.execute("UPDATE cases SET next_retry_at=? WHERE pending_retry=1 AND last_error IS NOT NULL", (db.now(),))
