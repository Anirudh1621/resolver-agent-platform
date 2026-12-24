"""Product-management tools: versioned PRD, locked decisions, conflicts, approvals, tickets, follow-ups."""
from datetime import datetime, timedelta, timezone

from resolver import auth, db
from resolver.agent.registry import ToolError, tool
from resolver.agent.tools_case import _case, event

PRD_SECTIONS = [
    "problem_statement", "target_users", "current_state_and_existing_capabilities", "evidence",
    "goals_and_success_metrics", "proposed_solution", "alternatives_considered", "scope_in", "scope_out",
    "functional_requirements", "acceptance_criteria", "edge_cases", "dependencies", "risks",
    "open_questions", "rollout_plan",
]
REQUIRED_FOR_APPROVAL = ["problem_statement", "target_users", "goals_and_success_metrics",
                         "proposed_solution", "acceptance_criteria"]
APPROVER_FOR = {"prd": "pm", "config_change": "engineer", "compliance_review": "compliance", "resolution": "pm"}
MAX_PENDING_FOLLOWUPS = 5
MAX_FOLLOWUP_HOURS = 24 * 14


def get_prd(case_id: int) -> dict | None:
    return db.q1("SELECT * FROM prds WHERE case_id=?", (case_id,))


def decisions(case_id: int, active_only=False) -> list[dict]:
    sql = "SELECT * FROM decisions WHERE case_id=?"
    if active_only:
        sql += " AND status IN ('agreed','proposed')"
    return db.q(sql + " ORDER BY id", (case_id,))


def snapshot_prd(case_id: int, sections: dict, change_note: str, author: str, status: str | None = None) -> int:
    prd = get_prd(case_id)
    version = (prd["version"] + 1) if prd else 1
    new_status = status or (prd["status"] if prd else "draft")
    if prd:
        db.update("prds", "case_id", case_id, {"version": version, "sections": sections, "status": new_status,
                                               "updated_at": db.now()})
    else:
        db.insert("prds", {"case_id": case_id, "version": version, "sections": sections, "status": new_status,
                           "updated_at": db.now()})
    db.insert("prd_versions", {"case_id": case_id, "version": version, "sections": sections,
                               "decisions": decisions(case_id), "change_note": change_note, "author": author,
                               "created_at": db.now()})
    return version


@tool("update_prd", f"""
Create or update sections of this case's PRD (markdown per section). Only the sections you pass change; every
update creates a new version (full history kept). Agreed decisions are stored separately via record_decision
and can never be changed through this tool. An APPROVED PRD is locked: after approval the next step is
create_tickets. Reopen it only for a real scope change a stakeholder asked for (reopen=true + reopen_reason);
that returns it to draft and needs PM re-approval. Sections: {', '.join(PRD_SECTIONS)}.""",
      {"sections": {"type": "object", "description": "section_name -> markdown content"},
       "change_note": {"type": "string"},
       "reopen": {"type": "boolean", "description": "only to change an APPROVED PRD"},
       "reopen_reason": {"type": "string", "description": "which stakeholder request requires the change"}},
      ["sections", "change_note"], risk="case_write")
def update_prd(ctx, sections, change_note, reopen=False, reopen_reason=""):
    _case(ctx)
    unknown = [k for k in sections if k not in PRD_SECTIONS]
    if unknown:
        raise ToolError(f"unknown sections {unknown}; allowed: {PRD_SECTIONS}")
    prd = get_prd(ctx.case_id)
    merged = dict(prd["sections"]) if prd else {}
    merged.update({k: str(v) for k, v in sections.items()})
    note = ""
    status = None
    if prd and prd["status"] == "approved":
        if not reopen or not reopen_reason.strip():
            raise ToolError(f"PRD v{prd['version']} is APPROVED and locked. Do not edit it for wording, formatting or "
                            f"version labels. The next step after approval is create_tickets. Only if a stakeholder "
                            f"asked for a real scope change, call update_prd with reopen=true and reopen_reason "
                            f"(it then needs PM re-approval).")
        change_note = f"{change_note} (reopened: {reopen_reason.strip()})"
        status = "draft"
        note = " The PRD was approved; it is now back in draft and needs re-approval (request_approval kind='prd')."
        db.notify("role:pm", f"Approved PRD for case #{ctx.case_id} was modified ({change_note}); re-approval needed.", ctx.case_id)
    elif prd and prd["status"] == "in_review":
        db.execute("UPDATE approvals SET status='superseded', comment='PRD changed after request' "
                   "WHERE case_id=? AND kind='prd' AND status='pending'", (ctx.case_id,))
        status = "draft"
        note = " A pending PRD approval was superseded by this change; request approval again when ready."
    version = snapshot_prd(ctx.case_id, merged, change_note, "agent", status)
    missing = [s for s in REQUIRED_FOR_APPROVAL if not merged.get(s, "").strip()]
    if version == 1:
        event(ctx, "PRD draft v1 created.")
    return {"version": version, "missing_for_approval": missing} if not note else \
        {"version": version, "missing_for_approval": missing, "note": note.strip()}


@tool("record_decision", """
Record a requirement decision. status 'agreed' means a named stakeholder explicitly confirmed it; agreed
decisions are LOCKED: they cannot be overwritten. If new input contradicts an agreed decision, call
flag_conflict instead. 'proposed' decisions can be updated freely. topic is a short stable key, e.g. 'scope_dpd_buckets'.""",
      {"topic": {"type": "string"}, "statement": {"type": "string"},
       "status": {"type": "string", "enum": ["agreed", "proposed"]},
       "source_user": {"type": "string", "description": "user id who stated/agreed it"}},
      ["topic", "statement", "status", "source_user"], risk="case_write")
def record_decision(ctx, topic, statement, status, source_user):
    _case(ctx)
    topic = topic.strip().lower().replace(" ", "_")
    if status == "agreed" and not db.q1("SELECT id FROM users WHERE id=?", (source_user,)):
        raise ToolError(f"unknown user '{source_user}': agreed decisions must name the stakeholder who agreed")
    existing = db.q1("SELECT * FROM decisions WHERE case_id=? AND topic=? AND status IN ('agreed','proposed') "
                     "ORDER BY id DESC", (ctx.case_id, topic))
    if existing and existing["status"] == "agreed":
        if existing["statement"].strip() == statement.strip():
            return {"decision_id": existing["id"], "note": "identical agreed decision already recorded"}
        open_conflict = db.q1("SELECT id FROM conflicts WHERE decision_id=? AND status='open'", (existing["id"],))
        raise ToolError(
            f"topic '{topic}' already has AGREED decision D-{existing['id']} (agreed by {existing['agreed_by']}): "
            f"\"{existing['statement']}\". Agreed decisions are locked. "
            + (f"Conflict CF-{open_conflict['id']} is already open for it." if open_conflict else
               "If the new input contradicts it, call flag_conflict so the PM can arbitrate."))
    if existing:
        db.update("decisions", "id", existing["id"], {"statement": statement, "status": status,
                                                      "source_user": source_user,
                                                      "agreed_by": source_user if status == "agreed" else None,
                                                      "updated_at": db.now()})
        did = existing["id"]
    else:
        did = db.insert("decisions", {"case_id": ctx.case_id, "topic": topic, "statement": statement, "status": status,
                                      "source_user": source_user, "agreed_by": source_user if status == "agreed" else None,
                                      "created_at": db.now(), "updated_at": db.now()})
    if status == "agreed":
        event(ctx, f"Decision D-{did} agreed by {source_user}: {statement}")
    db.audit("prd.decision", {"id": did, "topic": topic, "status": status, "statement": statement},
             case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent")
    return {"decision_id": did, "status": status}


@tool("flag_conflict", """
Flag that new input contradicts an AGREED decision. The agreed decision stays in force (never silently
overwritten); the PM is asked to arbitrate and PRD approval is blocked until the conflict is resolved.""",
      {"decision_id": {"type": "integer"}, "proposed_statement": {"type": "string"},
       "raised_by": {"type": "string", "description": "user id of the stakeholder whose input conflicts"},
       "rationale": {"type": "string", "description": "why these are contradictory and what each side wants"}},
      ["decision_id", "proposed_statement", "raised_by", "rationale"], risk="case_write")
def flag_conflict(ctx, decision_id, proposed_statement, raised_by, rationale):
    d = db.q1("SELECT * FROM decisions WHERE id=? AND case_id=?", (decision_id, ctx.case_id))
    if not d:
        raise ToolError(f"decision {decision_id} not found in this case")
    existing = db.q1("SELECT id FROM conflicts WHERE decision_id=? AND status='open'", (decision_id,))
    if existing:
        return {"conflict_id": existing["id"], "note": "a conflict is already open for this decision"}
    cid = db.insert("conflicts", {"case_id": ctx.case_id, "decision_id": decision_id,
                                  "existing_statement": d["statement"], "proposed_statement": proposed_statement,
                                  "raised_by": raised_by, "rationale": rationale, "created_at": db.now()})
    db.notify("role:pm", f"Conflict CF-{cid} on case #{ctx.case_id}: D-{decision_id} \"{d['statement'][:80]}\" vs "
                         f"{raised_by}: \"{proposed_statement[:80]}\". Please arbitrate.", ctx.case_id)
    for uid in {d["agreed_by"], raised_by} - {None}:
        db.notify(uid, f"Your inputs on case #{ctx.case_id} conflict ({d['topic']}); the PM has been asked to arbitrate.", ctx.case_id)
    event(ctx, f"Conflict CF-{cid} flagged on decision D-{decision_id} ({d['topic']}). The agreed decision stays in "
               f"force until the PM resolves it.")
    return {"conflict_id": cid, "decision_remains": d["statement"], "pm_notified": True}


@tool("request_approval", """
Ask a human approver to sign off. kinds: 'prd' (PM sign-off of the PRD; requires required sections and no open
conflicts), 'config_change' (engineer approves an operational configuration change), 'compliance_review'
(Compliance must approve anything affecting calling hours, consent, DND or recovery conduct), 'resolution'.""",
      {"kind": {"type": "string", "enum": list(APPROVER_FOR)}, "summary": {"type": "string"},
       "approver_role": {"type": "string", "enum": ["pm", "engineer", "compliance", "admin"]}},
      ["kind", "summary"], risk="external_write")
def request_approval(ctx, kind, summary, approver_role=None):
    _case(ctx)
    if db.q1("SELECT id FROM approvals WHERE case_id=? AND kind=? AND status='pending'", (ctx.case_id, kind)):
        raise ToolError(f"a '{kind}' approval is already pending for this case")
    role = approver_role or APPROVER_FOR[kind]
    if not auth.has_perm({"role": role}, f"approve:{kind}"):
        # otherwise the approval would sit in an inbox where nobody is allowed to decide it
        able = [r for r in auth.ROLE_PERMISSIONS if r != "admin" and auth.has_perm({"role": r}, f"approve:{kind}")]
        raise ToolError(f"role '{role}' cannot approve '{kind}'. Use one of: {', '.join(able)}")
    subject = None
    if kind == "prd":
        prd = get_prd(ctx.case_id)
        if not prd:
            raise ToolError("no PRD exists yet")
        missing = [s for s in REQUIRED_FOR_APPROVAL if not prd["sections"].get(s, "").strip()]
        if missing:
            raise ToolError(f"PRD is missing required sections: {missing}")
        conflicts = db.q("SELECT id FROM conflicts WHERE case_id=? AND status='open'", (ctx.case_id,))
        if conflicts:
            raise ToolError(f"cannot request PRD approval while conflicts are open: {[f'CF-{c['id']}' for c in conflicts]}")
        db.update("prds", "case_id", ctx.case_id, {"status": "in_review"})
        subject = f"PRD v{prd['version']}"
    aid = db.insert("approvals", {"case_id": ctx.case_id, "kind": kind, "subject_ref": subject,
                                  "requested_role": role, "summary": summary, "created_at": db.now()})
    db.update_case(ctx.case_id, status="awaiting_approval")
    db.notify(f"role:{role}", f"Approval AP-{aid} ({kind}) requested on case #{ctx.case_id}: {summary[:150]}", ctx.case_id)
    event(ctx, f"Approval AP-{aid} ({kind}) requested from {role}.")
    return {"approval_id": aid, "approver_role": role}


@tool("create_tickets", """
Create actionable tickets. kind 'engineering' (implementation work; requires an APPROVED PRD), 'config_change'
(an operational configuration change for a human to apply), 'ops_task' (non-engineering follow-up).
Each ticket needs a clear description and testable acceptance criteria. depends_on lists indexes (0-based) of
other tickets in the same call.""",
      {"kind": {"type": "string", "enum": ["engineering", "config_change", "ops_task"]},
       "tickets": {"type": "array", "items": {"type": "object", "properties": {
           "title": {"type": "string"}, "description": {"type": "string"},
           "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
           "assignee_role": {"type": "string", "enum": ["engineer", "pm", "compliance", "requester"]},
           "depends_on": {"type": "array", "items": {"type": "integer"}}},
           "required": ["title", "description", "acceptance_criteria"]}}},
      ["kind", "tickets"], risk="external_write")
def create_tickets(ctx, kind, tickets):
    _case(ctx)
    if kind == "engineering":
        prd = get_prd(ctx.case_id)
        if not prd or prd["status"] != "approved":
            raise ToolError("engineering tickets require an approved PRD (request_approval kind='prd' first)")
    ids = []
    for t in tickets:
        deps = [ids[i] for i in (t.get("depends_on") or []) if isinstance(i, int) and 0 <= i < len(ids)]
        ids.append(db.insert("tickets", {
            "case_id": ctx.case_id, "kind": kind, "title": t["title"], "description": t["description"],
            "acceptance_criteria": t["acceptance_criteria"], "assignee_role": t.get("assignee_role") or "engineer",
            "depends_on": deps, "created_at": db.now(), "updated_at": db.now(),
        }))
    db.update_case(ctx.case_id, status="in_progress")
    roles = {t.get("assignee_role") or "engineer" for t in tickets}
    for r in roles:
        db.notify(f"role:{r}", f"{len(ids)} new {kind} ticket(s) on case #{ctx.case_id}", ctx.case_id)
    event(ctx, f"Created {kind} tickets: {', '.join(f'TKT-{i}' for i in ids)}")
    return {"ticket_ids": ids}


@tool("get_case_artifacts", "Fetch the live status of this case's tickets, pull requests, approvals, conflicts and follow-ups.", {})
def get_case_artifacts(ctx):
    cid = ctx.case_id
    return {
        "tickets": db.q("SELECT id, kind, title, status, blocked_reason, depends_on, updated_at FROM tickets WHERE case_id=?", (cid,)),
        "pull_requests": db.q("SELECT id, title, status, review_comment FROM pull_requests WHERE case_id=?", (cid,)),
        "approvals": db.q("SELECT id, kind, status, requested_role, decided_by, comment FROM approvals WHERE case_id=?", (cid,)),
        "conflicts": db.q("SELECT id, decision_id, status, resolution FROM conflicts WHERE case_id=?", (cid,)),
        "followups": db.q("SELECT id, due_at, reason, status FROM followups WHERE case_id=?", (cid,)),
    }


@tool("notify_stakeholder", """Send a notification to a user (user id) or a role ('role:pm', 'role:engineer',
'role:compliance'). A notified user is added to the case participants so they can open the case and reply
(use this to bring a stakeholder into the conversation).""",
      {"recipient": {"type": "string"}, "message": {"type": "string"}}, ["recipient", "message"], risk="external_write")
def notify_stakeholder(ctx, recipient, message):
    if recipient.startswith("role:"):
        if recipient[5:] not in ("pm", "engineer", "compliance", "admin", "requester"):
            raise ToolError("unknown role")
    elif not db.q1("SELECT id FROM users WHERE id=?", (recipient,)):
        raise ToolError(f"unknown user '{recipient}'")
    else:
        case = _case(ctx)
        last = db.q1("SELECT author_id FROM messages WHERE case_id=? AND author_type='user' ORDER BY id DESC",
                     (ctx.case_id,))
        if last and last["author_id"] == recipient:
            raise ToolError(f"'{recipient}' wrote the latest message and will read your reply directly. Put your "
                            f"questions or update in your reply, not in a notification.")
        parts = set(case["participants"] or [])
        if recipient not in parts:
            db.update_case(ctx.case_id, participants=sorted(parts | {recipient}))
    db.notify(recipient, message, ctx.case_id)
    event(ctx, f"Notified {recipient}: {message[:160]}")
    return "sent"


@tool("schedule_followup", "Schedule yourself to check back on this case later (e.g. chase a pending approval or blocked ticket, or verify a fix in production).",
      {"in_hours": {"type": "number"}, "reason": {"type": "string"}}, ["in_hours", "reason"], risk="case_write")
def schedule_followup(ctx, in_hours, reason):
    pending = db.q("SELECT id, due_at, reason FROM followups WHERE case_id=? AND status='pending'", (ctx.case_id,))
    same = next((f for f in pending if f["reason"].strip().lower() == reason.strip().lower()), None)
    if same:  # every due follow-up wakes the agent (an LLM call), so never schedule the same one twice
        return {"followup_id": same["id"], "due_at": same["due_at"], "note": "an identical follow-up is already scheduled"}
    if len(pending) >= MAX_PENDING_FOLLOWUPS:
        raise ToolError(f"this case already has {len(pending)} pending follow-ups (max {MAX_PENDING_FOLLOWUPS}). "
                        f"Rely on those, or wait until one is due.")
    hours = min(max(0.0, float(in_hours)), MAX_FOLLOWUP_HOURS)
    due = (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fid = db.insert("followups", {"case_id": ctx.case_id, "due_at": due, "reason": reason, "created_at": db.now()})
    db.audit("followup.scheduled", {"id": fid, "due_at": due, "reason": reason[:200]}, case_id=ctx.case_id,
             turn_id=ctx.turn_id, actor_type="agent", actor_id="agent")
    return {"followup_id": fid, "due_at": due}
