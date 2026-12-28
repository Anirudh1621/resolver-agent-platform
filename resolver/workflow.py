"""Human-in-the-loop actions and the follow-up worker.

Every human action is permission-checked (RBAC), audited, posted to the case timeline as an event and then
hands control back to the agent, which decides what to do next (notify, investigate, create tickets, reopen...).
What a decision on a repair request means for the case is recorded here at once and never waits for the agent (delivery.py).
"""
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import HTTPException

from resolver import auth, config, confirmation, db, delivery, duplicates, knowledge, sandbox
from resolver.agent import config_changes, orchestrator
from resolver.agent.tools_case import CATEGORIES
from resolver.agent.tools_case import notify_linked_duplicates, strong_matches
from resolver.agent.tools_product import (get_prd, open_conflicts, prd_approval_state, prd_fingerprint,
                                          refresh_prd_approvals, snapshot_prd, waiting_for)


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

def create_case(user: dict, text: str, wake: bool = True, example: bool = False) -> int:
    """`example` is for the setup script only (resolver/demo.py): the label is there from the first moment."""
    auth.require(user, "case.create")
    text = text.strip()
    if not text:
        raise HTTPException(400, "empty request")
    title = ("Example: " if example else "") + text.split("\n")[0][:80]
    cid = db.insert("cases", {"title": title, "is_example": int(example), "description": text, "requester_id": user["id"],
                              "participants": [user["id"]], "created_at": db.now(), "updated_at": db.now()})
    db.add_message(cid, "user", text, author_id=user["id"])
    db.audit("case.created", {"text": text}, case_id=cid, actor_type="user", actor_id=user["id"])
    if wake:
        orchestrator.submit_turn(cid, "new_case")
    return cid


def post_message(user: dict, case_id: int, text: str, wake: bool = True, version: str | None = None) -> None:
    """`version`: the answer to confirm that the person's page showed ("": none), None if it was not sent from a page. A message
    is always kept, but as a confirmation it counts only for the answer they could see (confirmation.py)."""
    auth.require(user, "case.message")
    case = _case_or_404(case_id)
    if not auth.can_view_case(user, case):  # joining someone else's case needs a staff member to share it first
        raise HTTPException(403, "not allowed to post on this case: ask a staff member to add you as a participant")
    with db.tx():  # all or nothing, on a case that still exists: a message must not vanish after "sent"
        case = _case_or_404(case_id)
        parts = set(case["participants"] or [])
        if user["id"] not in parts:
            db.update_case(case_id, participants=sorted(parts | {user["id"]}))
        mid = db.add_message(case_id, "user", text, author_id=user["id"], meta=None if version is None else {"answer_shown": version})
        duplicates.settle(case_id, mid)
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
    if d := delivery.unfinished(case_id):  # closing would hide that production has to be put right
        raise HTTPException(409, f"the deployment of PR-{d['pr_id']} has not ended yet: production has to be one complete version first")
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


def confirm_resolution(user: dict, case_id: int, comment: str = "", wake: bool = True, version: str | None = None) -> dict:
    """The requester confirms the delivered fix or answer solved their problem: the case is resolved. `version` says which
    answer their page showed (confirmation.asked)."""
    case = _case_or_404(case_id)
    if user["id"] != case["requester_id"] and user["role"] != "admin":
        raise HTTPException(403, "only the requester can confirm that their problem is solved")
    try:
        confirmation.complete(case_id, user, comment=comment, version=version)
    except confirmation.NotConfirmed as e:
        raise HTTPException(409, str(e))
    db.execute("UPDATE followups SET status='cancelled' WHERE case_id=? AND status='pending'", (case_id,))
    notify_linked_duplicates(case_id, "resolved")
    return {"ok": True, "status": "resolved"}


def reopen_case(user: dict, case_id: int, text: str, wake: bool = True) -> dict:
    """The requester (or staff) says the problem is not solved: the case goes back to the agent with their words."""
    case = _case_or_404(case_id)
    if not auth.can_view_case(user, case) or not auth.has_perm(user, "case.message"):
        raise HTTPException(403, "not allowed to reopen this case")
    with db.tx():
        now = _case_or_404(case_id)["status"]
        if now not in ("awaiting_validation", "resolved", "closed"):
            raise HTTPException(409, f"only a delivered, resolved or closed case can be reopened (it is {now.replace('_', ' ')})")
        if not (text or "").strip():
            raise HTTPException(400, "say what is still wrong")
        db.update_case(case_id, status="reopened", needs_human=0)
        db.audit("case.reopened", {"text": text[:500]}, case_id=case_id, actor_type="user", actor_id=user["id"])
        db.audit("case.status", {"from": now, "to": "reopened", "reason": "reopened by " + user["id"]},
                 case_id=case_id, actor_type="user", actor_id=user["id"])
        db.add_message(case_id, "event", f"{user['name']} reopened the case.", author_id=user["id"])
        db.add_message(case_id, "user", text.strip(), author_id=user["id"])
    if wake:
        orchestrator.submit_turn(case_id, "reopened")
    return {"ok": True, "status": "reopened"}


# ------------------------------------------------------------------ approvals

_NOT_SETTLED = ("It is not settled whether this case is the same problem as another open report. Decide that first, under \"Duplicate check\" on the case.")


def decide_duplicate(user: dict, case_id: int, other_id: int, different: bool, comment: str = "", wake: bool = True) -> dict:
    """An authorised person says whether a report that looks the same really is another problem. Nobody's cases are linked here."""
    auth.require(user, "duplicate.decide")
    case, other = _case_or_404(case_id), _case_or_404(other_id)
    if not auth.can_view_case(user, case) or not auth.can_view_case(user, other):
        raise HTTPException(403, "you need access to both cases to compare them")
    known = {m["case_id"] for m in strong_matches(case_id)}
    with db.tx():
        if (now := _case_or_404(case_id)["status"]) in delivery.TERMINAL:
            raise HTTPException(409, f"the case is already {now}")
        try:
            said = duplicates.decide(user, case_id, other_id, different, comment.strip(), known)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(409, str(e))
    _event_and_wake(case_id, said, user["id"], "duplicate_decision", wake)
    return {"ok": True, "standing": "different" if different else "not_different"}


def _pr_merge_preflight(ap: dict) -> tuple[dict, dict]:
    """The PR behind a pr_merge approval, its fix attempt, and proof that merging it is still safe."""
    pr = db.q1("SELECT * FROM pull_requests WHERE id=?", (int((ap["subject_ref"] or "PR-0").split("-")[1]),))
    if not pr or pr["status"] != "open":
        raise HTTPException(409, f"{ap['subject_ref']} is no longer open ({pr['status'] if pr else 'missing'})")
    if duplicates.unconfirmed(ap["case_id"]):
        raise HTTPException(409, _NOT_SETTLED)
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
    elif (ap.get("details") or {}).get("changes"):
        changed = config_changes.stale(ap["details"]["changes"])
        if changed:
            out.append(f"{', '.join(changed)} changed after this approval was requested, so the current value shown is no longer "
                       f"right. The agent must request approval again.")
    elif ap["kind"] == "pr_merge" and (busy := delivery.production_busy()):
        out.append(busy)
    elif ap["kind"] == "pr_merge" and duplicates.unconfirmed(ap["case_id"]):
        out.append(_NOT_SETTLED)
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
    pr = attempt = deployment = None
    case_id = ap["case_id"]
    extra = ""
    # Check and claim in one transaction: the PRD version, the pending state and open conflicts are read and the
    # decision written atomically, so a conflict or an edit that lands between check and write cannot slip through.
    with db.tx():
        current = db.q1("SELECT * FROM approvals WHERE id=?", (approval_id,))
        if current["status"] != "pending":
            raise HTTPException(409, f"approval was already decided ({current['status']})")
        if ap["kind"] != "pr_merge" and decision == "approved":
            blockers = approval_blockers(current)
            if blockers:
                raise HTTPException(409, " ".join(blockers))
        elif decision == "approved":  # the approval and the plan of what it installs are saved together, before any file is touched
            if busy := delivery.production_busy():
                raise HTTPException(409, busy)
            pr, attempt = _pr_merge_preflight(ap)
            try:
                deployment = delivery.begin(ap, pr, attempt)
            except (OSError, ValueError) as e:
                raise HTTPException(500, f"merge failed and the approval is still pending: {e}")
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
    if decision == "approved" and ap["kind"] == "data_access":
        extra = (" Finance agrees to the access. The setting itself has not changed yet: request the config_change approval for "
                 "exactly the same change.")
    elif decision == "approved" and ap["kind"] in ("config_change", "compliance_review"):
        extra = " This approves the change; it has not been applied yet. A person applies it (config_change ticket)."
    if ap["kind"] == "pr_merge":
        if decision == "approved":
            if failed := delivery.install(deployment, attempt):
                raise HTTPException(500, f"merge failed and {failed}")
            extra = "The change is merged and deployed to the sample service. The platform now checks the live result."
        else:
            delivery.record_rejection(int((ap["subject_ref"] or "PR-0").split("-")[1]), user, comment)
            extra = "Nothing was deployed; the case goes back to work."
    db.audit("approval.decided", {"id": approval_id, "kind": ap["kind"], "decision": decision, "comment": comment},
             case_id=case_id, actor_type="user", actor_id=user["id"])
    ref = f", {ap['subject_ref']}" if ap["subject_ref"] else ""
    _event_and_wake(case_id, _sentences(f"{user['name']} ({user['role']}) {decision} AP-{approval_id} ({ap['kind']}{ref})",
                                        f"Comment: {comment}" if comment.strip() else "", extra),
                    user["id"], "approval", wake=False)
    # The case gets its real state now. The agent is woken after that, so it reports what happened and decides nothing here.
    if pr:
        delivery.check_live(case_id)
    else:
        delivery.advance(case_id)
    if wake:
        orchestrator.submit_turn(case_id, "approval")
    return {"ok": True, "case_status": db.get_case(case_id)["status"]}


def check_live_again(user: dict, case_id: int, wake: bool = True) -> dict:
    """An engineer has production checked again: after a live check failed or could not run, or after putting files right
    by hand because the deployment itself was cut off."""
    auth.require(user, "approve:pr_merge")
    case = _case_or_404(case_id)
    if cut_off := delivery.unfinished(case_id):
        delivery.recover(user)
        now = db.q1("SELECT * FROM deployments WHERE id=?", (cut_off["id"],))
        if now["state"] != "deployed":  # when it turned out to be complete, the live service is checked as after every deployment
            back = now["state"] == "undone"
            return {"ok": True, "status": "recovered" if back else "recovery_required", "case_status": db.get_case(case_id)["status"],
                    "summary": f"PR-{now['pr_id']} is not installed and AP-{now['approval_id']} is waiting again." if back else now["detail"]}
    pr = delivery.merged_repair(case_id)
    if not pr:
        raise HTTPException(409, "no repair has been deployed for this case")
    if case["status"] in delivery.TERMINAL:
        raise HTTPException(409, f"the case is already {case['status']}")
    before = pr["live_check"]
    if before.get("status") == "passed":
        raise HTTPException(409, "the live check has already passed")
    live = delivery.check_live(case_id, "user", user["id"])
    if live["status"] == "running":
        raise HTTPException(409, "the live check is running at the moment")
    if live["status"] == "failed" and wake:
        orchestrator.submit_turn(case_id, "live_check")
    return {"ok": True, "status": live["status"], "summary": live["summary"], "case_status": db.get_case(case_id)["status"]}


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
        if old["status"] == "proposed":  # the arbiter's ruling settles a proposal nobody had confirmed yet
            db.update("decisions", "id", old["id"], {"status": "agreed", "agreed_by": user["id"], "confirmed_via": "arbitration",
                                                     "updated_at": db.now()})
    else:
        new_id = db.insert("decisions", {"case_id": c["case_id"], "topic": old["topic"], "statement": new_statement,
                                         "status": "agreed", "source_user": user["id"], "agreed_by": user["id"],
                                         "confirmed_via": "arbitration",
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


# ------------------------------------------------------------------ decisions

def confirm_decision(user: dict, decision_id: int, accept: bool, comment: str = "", wake: bool = True,
                     statement: str | None = None) -> dict:
    """The named person says yes or no to a decision the agent recorded for them. Nobody can do it on their behalf.
    `statement` is the text they saw: if it was reworded since, their answer is not taken for the new text."""
    d = db.q1("SELECT * FROM decisions WHERE id=?", (decision_id,))
    if not d:
        raise HTTPException(404, "decision not found")
    case = _case_or_404(d["case_id"])
    if user["id"] != d["source_user"] or not auth.can_view_case(user, case):
        raise HTTPException(403, "only the person this decision is attributed to can confirm or reject it")
    with db.tx():
        now = db.q1("SELECT status, confirmation_asked_at, statement FROM decisions WHERE id=?", (decision_id,))
        if now["status"] != "proposed" or not now["confirmation_asked_at"]:
            raise HTTPException(409, f"this decision is {now['status']} and not waiting for confirmation")
        if now["statement"] != (d["statement"] if statement is None else statement):
            raise HTTPException(409, "this decision was reworded in the meantime: please read the new text and answer again")
        if accept and db.q1("SELECT 1 FROM decisions WHERE case_id=? AND topic=? AND status='agreed'", (d["case_id"], d["topic"])):
            raise HTTPException(409, "another decision on this topic is already agreed: the disagreement needs a ruling first")
        if accept and db.q1("SELECT 1 FROM conflicts WHERE decision_id=? AND status='open'", (decision_id,)):
            raise HTTPException(409, "this decision is part of an open conflict: the arbiter decides")
        db.update("decisions", "id", decision_id, {
            "status": "agreed" if accept else "rejected", "agreed_by": user["id"] if accept else None,
            "confirmed_via": "app" if accept else None, "updated_at": db.now()})
    word = "confirmed" if accept else "rejected"
    if accept:
        refresh_prd_approvals(d["case_id"], f"decision D-{decision_id} agreed")
    db.audit("decision.confirmed" if accept else "decision.rejected", {"id": decision_id, "comment": comment},
             case_id=d["case_id"], actor_type="user", actor_id=user["id"])
    _event_and_wake(d["case_id"], _sentences(f"{user['name']} {word} decision D-{decision_id}: {d['statement']}", comment),
                    user["id"], "decision", wake)
    return {"ok": True, "status": "agreed" if accept else "rejected"}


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
    _event_and_wake(t["case_id"], text, user["id"], "ticket_update", wake=False)
    delivery.advance(t["case_id"])  # a deployed repair may only have been waiting for this ticket
    if wake and status in ("blocked", "done", "wont_do"):
        orchestrator.submit_turn(t["case_id"], "ticket_update")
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
        if f["auto"] and (f["case_status"] == "resolved" or ("Check " in f["reason"] and not waiting_for(f["case_id"]))):
            db.update("followups", "id", f["id"], {"status": "cancelled"})  # what it was waiting for has happened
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
    checked = delivery.resume(advance_hours * 3600)
    summary["live_checks"] = len(checked)
    for row in checked:
        if row["status"] == "failed":  # the repair is live but wrong: the agent has work to do
            orchestrator.submit_turn(row["case_id"], "live_check")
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
    delivery.recover()  # a deployment that was cut off must not wait for the background worker, which can be switched off
    # Recovery: turns interrupted by a crash/restart are marked for retry.
    db.execute("UPDATE cases SET pending_retry=1, busy=0 WHERE busy=1")
    # A restart may have fixed the configuration (new key or model): failed cases get one prompt retry.
    db.execute("UPDATE cases SET next_retry_at=? WHERE pending_retry=1 AND last_error IS NOT NULL", (db.now(),))
