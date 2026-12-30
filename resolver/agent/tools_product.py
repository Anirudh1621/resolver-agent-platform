"""Product-management tools: versioned PRD, locked decisions, conflicts, approvals, tickets, follow-ups."""
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from resolver import auth, claims, config, db
from resolver import decisions as agreement
from resolver.agent import config_changes
from resolver.agent.registry import ToolError, tool
from resolver.agent.tools_case import _case, event, take_up

PRD_SECTIONS = [
    "problem_statement", "target_users", "current_state_and_existing_capabilities", "evidence",
    "goals_and_success_metrics", "proposed_solution", "alternatives_considered", "scope_in", "scope_out",
    "functional_requirements", "acceptance_criteria", "edge_cases", "dependencies", "risks",
    "open_questions", "rollout_plan",
]
REQUIRED_FOR_APPROVAL = ["problem_statement", "target_users", "goals_and_success_metrics",
                         "proposed_solution", "acceptance_criteria"]
APPROVER_FOR = {"prd": "pm", "config_change": "engineer", "compliance_review": "compliance", "resolution": "pm",
                "data_access": "finance"}
MAX_PENDING_FOLLOWUPS = 5
MAX_FOLLOWUP_HOURS = 24 * 14
MAX_AUTO_FOLLOWUPS = 3


# Numbers stated as facts in these sections need a source; proposals must say they are proposals.
CLAIM_SECTIONS = ("problem_statement", "current_state_and_existing_capabilities", "evidence", "goals_and_success_metrics")
UNSOURCED = "(unverified: no source cited)"
_CLAIM_NUMBER = re.compile(
    r"\d+(?:\.\d+)?\s?%"                                    # percentages
    r"|(?:₹|\brs\.?|\binr)\s?\d"                              # amounts of money
    r"|(?<![\w\-:/.])\d{1,3}(?:,\d{2,3})+(?:\.\d+)?(?![\w:/])"  # 1,23,450 or 12,000
    r"|(?<![\w\-:/.])\d+\.\d+(?![\w:/.%])"                     # decimals
    r"|(?<![\w\-:/.+])(?!(?:19|20)\d\d\b)\d{3,}(?![\w:/+\-])"  # 3+ digit counts (not years, ids, times, dates)
    r"|(?<![\w\-:/.])\d+(?:\.\d+)?\s?(?:ms|s|secs?|seconds?|mins?|minutes?|hrs?|hours?|days?|weeks?|months?|x"
    r"|k|lakhs?|crores?|cr)\b",                                  # measured quantities: 130s, 5 minutes, 2.5x, 3 lakh
    re.I)
_LABELLED = re.compile(r"suggested target|not agreed yet|target tbd|\btbd\b|to be confirmed|assumption|unknown|not measured", re.I)
_CITATION = re.compile(r"\[(?:msg\s*#(\d+)|data(?:[:\]][^\]]*)?|((?:POL|DOC|BUG|PRD|ORG|CASE)-[\w-]+))\]?", re.I)


def _label_unsourced_numbers(ctx, sections: dict, changed: set[str]) -> tuple[dict, list[str]]:
    """Factual numbers need a source: a requester's message ([msg #12]), a measurement this case made ([data]) or a
    knowledge item ([POL-FIN-METRICS]). Uncited numeric lines are labelled, not rejected, so drafting can continue;
    PRD approval is refused while labels remain. This checks provenance, not whether the number itself is right."""
    measured = bool(db.q1("SELECT 1 FROM audit_log WHERE case_id=? AND ok=1 AND action IN ('tool.query_database', "
                          "'tool.call_service_api')", (ctx.case_id,)))
    flagged, out = [], dict(sections)
    for name in changed & set(CLAIM_SECTIONS):
        lines = []
        for line in str(out.get(name, "")).split("\n"):
            if _CLAIM_NUMBER.search(line) and UNSOURCED not in line and not _LABELLED.search(line):
                cited = False
                for m in _CITATION.finditer(line):
                    if m.group(1):
                        cited = cited or bool(db.q1("SELECT 1 FROM messages WHERE id=? AND case_id=? AND "
                                                    "author_type='user'", (int(m.group(1)), ctx.case_id)))
                    elif m.group(2):
                        cited = cited or bool(db.q1("SELECT 1 FROM knowledge WHERE id=?", (m.group(2).upper(),)))
                    else:
                        cited = cited or measured
                if not cited:
                    flagged.append(f"{name}: {line.strip()[:80]}")
                    line = f"{line.rstrip()} {UNSOURCED}"
            lines.append(line)
        out[name] = "\n".join(lines)
    return out, flagged


def get_prd(case_id: int) -> dict | None:
    return db.q1("SELECT * FROM prds WHERE case_id=?", (case_id,))


def decisions(case_id: int, active_only=False) -> list[dict]:
    sql = "SELECT * FROM decisions WHERE case_id=?"
    if active_only:
        sql += " AND status IN ('agreed','proposed')"
    return db.q(sql + " ORDER BY id", (case_id,))


def prd_fingerprint(case_id: int) -> str:
    """What a PRD approval approves: the sections plus the agreed decisions. Any change to either is material."""
    prd = get_prd(case_id)
    agreed = [[d["id"], d["topic"], d["statement"]] for d in decisions(case_id) if d["status"] == "agreed"]
    blob = json.dumps({"sections": prd["sections"] if prd else {}, "agreed": agreed}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def open_conflicts(case_id: int) -> list[dict]:
    return db.q("SELECT id, decision_id, domain FROM conflicts WHERE case_id=? AND status='open' ORDER BY id", (case_id,))


def prd_approval_state(case_id: int) -> dict:
    """Is there a valid, current PRD approval? Valid = approved, not invalidated, and approving exactly the PRD
    content (sections + agreed decisions) that exists now. Engineering tickets need this and no open conflicts."""
    prd = get_prd(case_id)
    conflicts = [f"CF-{c['id']}" for c in open_conflicts(case_id)]
    ap = db.q1("SELECT * FROM approvals WHERE case_id=? AND kind='prd' AND status='approved' AND invalidated_at IS NULL "
               "ORDER BY id DESC", (case_id,))
    pending = db.q1("SELECT id FROM approvals WHERE case_id=? AND kind='prd' AND status='pending' ORDER BY id DESC",
                    (case_id,))
    state = {"valid": False, "approval_id": ap["id"] if ap else None, "open_conflicts": conflicts,
             "pending_approval_id": pending["id"] if pending else None, "prd_version": prd["version"] if prd else None}
    if not prd:
        return {**state, "reason": "no PRD exists yet"}
    if not ap or prd["status"] != "approved":
        return {**state, "reason": f"PRD v{prd['version']} is {prd['status']}: it has no current approval"}
    if ap["subject_hash"] and ap["subject_hash"] != prd_fingerprint(case_id):
        return {**state, "reason": f"AP-{ap['id']} approved different content than the current PRD"}
    items = prd_open_items(case_id)
    return {**state, "valid": True, "reason": f"approved in AP-{ap['id']}",
            "open_items": len(items["proposed_decisions"]) + len(items["open_questions"]) + len(items["missing_targets"])}


def refresh_prd_approvals(case_id: int, reason: str) -> list[str]:
    """After anything that can change PRD content: approvals of content that no longer exists stop counting.

    Pending requests for older content are superseded (the reviewer would be approving something else); approved
    ones are marked invalidated (kept for history) and the PRD goes back to draft. Returns what changed."""
    fp, notes = prd_fingerprint(case_id), []
    # Approvals from databases older than fingerprints (subject_hash NULL) stay valid until the content changes;
    # every caller of this function is such a change, so they are treated like a mismatch here.
    for ap in db.q("SELECT * FROM approvals WHERE case_id=? AND kind='prd' AND status='pending' AND "
                   "(subject_hash IS NULL OR subject_hash != ?)", (case_id, fp)):
        db.execute("UPDATE approvals SET status='superseded', comment=?, invalidated_at=?, invalidated_reason=? "
                   "WHERE id=? AND status='pending'", (f"PRD changed after the request: {reason}", db.now(), reason, ap["id"]))
        notes.append(f"pending approval AP-{ap['id']} was superseded")
    for ap in db.q("SELECT * FROM approvals WHERE case_id=? AND kind='prd' AND status='approved' AND invalidated_at IS "
                   "NULL AND (subject_hash IS NULL OR subject_hash != ?)", (case_id, fp)):
        db.update("approvals", "id", ap["id"], {"invalidated_at": db.now(), "invalidated_reason": reason})
        notes.append(f"approval AP-{ap['id']} no longer covers the current PRD")
        db.notify("role:pm", f"PRD approval AP-{ap['id']} on case #{case_id} no longer applies ({reason}); "
                             f"re-approval is needed.", case_id)
    prd = get_prd(case_id)
    if notes and prd and prd["status"] in ("approved", "in_review"):
        db.update("prds", "case_id", case_id, {"status": "draft"})
    if notes:
        db.audit("prd.approvals_refreshed", {"reason": reason, "changes": notes}, case_id=case_id)
    return notes


def compliance_policies() -> dict[str, list[str]]:
    """Policies on which Compliance has the final say (front matter `final_authority: compliance`) and the
    configuration keys they control (`controls: a.b, c.d`). Explicit metadata, not keyword guessing."""
    return {pid: rule["keys"] for pid, rule in config_changes.policy_controls().items() if rule["authority"] == "compliance"}


def _domain(policy_refs: list[str], *user_ids: str | None, requested: str = "product") -> str:
    """'compliance' when a cited policy gives Compliance the final say or a compliance officer is a party."""
    if requested == "compliance" or set(policy_refs or []) & set(compliance_policies()):
        return "compliance"
    for uid in user_ids:
        u = auth.get_user(uid) if uid else None
        if u and u["role"] == "compliance":
            return "compliance"
    return "product"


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
        status = "draft"
        note = " A pending PRD approval was superseded by this change; request approval again when ready."
    merged, unverified = _label_unsourced_numbers(ctx, merged, set(sections))
    version = snapshot_prd(ctx.case_id, merged, change_note, "agent", status)
    refresh_prd_approvals(ctx.case_id, f"PRD v{version}: {change_note[:120]}")
    missing = [s for s in REQUIRED_FOR_APPROVAL if not merged.get(s, "").strip()]
    if version == 1:
        event(ctx, "PRD draft v1 created.")
    out = {"version": version, "missing_for_approval": missing}
    if note:
        out["note"] = note.strip()
    if unverified:
        out["unsourced_numbers"] = unverified[:10]
        out["unsourced_guidance"] = (f"{len(unverified)} line(s) state numbers without a source and were labelled "
                                     f"'{UNSOURCED}'. Cite the requester's message ([msg #id]), your measurement "
                                     f"([data]) or a knowledge id ([POL-...]), or label a proposal as '(suggested "
                                     f"target)'. If nobody has given a target, ask; until then write 'target not agreed "
                                     f"yet' and the approver will see it listed as missing. PRD approval cannot be requested while labelled "
                                     f"lines remain.")
    return out


@tool("record_decision", """
Record a requirement decision. status 'agreed' means a named stakeholder explicitly confirmed it, and needs evidence:
evidence_message_id = the id of THEIR message in this case that confirms it (shown as 'msg #id'). The platform reads
that message: if it does not confirm exactly this statement, the decision is stored as 'proposed' and the person is
asked to confirm it. Write the statement in THEIR words, keeping every 'not', exception, limit, recipient, condition and
amount: a paraphrase is stored as 'proposed'. Agreed decisions are LOCKED; if new input contradicts one, or another
person's proposal, call flag_conflict. topic is a short stable key, e.g. 'scope_dpd_buckets'. policy_refs: ids of policies the decision
depends on (a decision under a compliance policy can only be changed by Compliance).""",
      {"topic": {"type": "string"}, "statement": {"type": "string"},
       "status": {"type": "string", "enum": ["agreed", "proposed"]},
       "source_user": {"type": "string", "description": "user id who stated/agreed it"},
       "evidence_message_id": {"type": "integer", "description": "required for 'agreed': their confirming message"},
       "policy_refs": {"type": "array", "items": {"type": "string"}}},
      ["topic", "statement", "status", "source_user"], risk="case_write")
def record_decision(ctx, topic, statement, status, source_user, evidence_message_id=None, policy_refs=None):
    _case(ctx)
    topic = topic.strip().lower().replace(" ", "_")
    unknown = [r for r in policy_refs or [] if not db.q1("SELECT id FROM knowledge WHERE id=?", (r,))]
    if unknown:
        raise ToolError(f"unknown policy ids {unknown}")
    domain = _domain(policy_refs or [], source_user)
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
    if status == "agreed":
        if not db.q1("SELECT id FROM users WHERE id=?", (source_user,)):
            raise ToolError(f"unknown user '{source_user}': agreed decisions must name the stakeholder who agreed")
        if evidence_message_id is None:
            raise ToolError("an 'agreed' decision needs evidence_message_id: the id (msg #id) of the message in which "
                            f"{source_user} confirmed it. If they have not explicitly confirmed it, record it as "
                            "'proposed' and ask them.")
        msg = db.q1("SELECT id, author_id, content FROM messages WHERE id=? AND case_id=? AND author_type='user'",
                    (evidence_message_id, ctx.case_id))
        if not msg or msg["author_id"] != source_user:
            raise ToolError(f"msg #{evidence_message_id} is not a message from {source_user} in this case. Cite the "
                            f"message in which {source_user} confirmed the decision, or record it as 'proposed'.")
    if existing and existing["status"] == "proposed" and existing["source_user"] not in (None, source_user) \
            and existing["statement"].strip() != statement.strip():
        raise ToolError(f"topic '{topic}' has a different proposal from {existing['source_user']} (D-{existing['id']}): "
                        f"\"{existing['statement']}\". Do not overwrite it: call flag_conflict, or use another topic if both "
                        f"can hold.")
    why_not, quote = "", None
    if status == "agreed":
        ok, why_not = agreement.judge(ctx.case_id, msg, statement, topic)
        quote = agreement.quote(msg["content"], statement)
        if not ok:
            status = "proposed"
    ask = status == "proposed" and bool(auth.get_user(source_user))
    fields = {"statement": statement, "status": status, "source_user": source_user, "quote": quote,
              "confirmed_via": "message" if status == "agreed" else None,
              "confirmation_asked_at": db.now() if ask else None,
              "agreed_by": source_user if status == "agreed" else None,
              "evidence_message_id": evidence_message_id,
              "domain": domain, "policy_refs": policy_refs or [], "updated_at": db.now()}
    if existing:
        db.update("decisions", "id", existing["id"], fields)
        did = existing["id"]
    else:
        did = db.insert("decisions", {"case_id": ctx.case_id, "topic": topic, "created_at": db.now(), **fields})
    if status == "agreed":
        event(ctx, f"Decision D-{did} agreed by {source_user} (msg #{evidence_message_id}): {statement}")
        refresh_prd_approvals(ctx.case_id, f"decision D-{did} agreed")
    elif ask:
        event(ctx, f"Decision D-{did} proposed: {statement.rstrip('. ')}. Waiting for {auth.get_user(source_user)['name']} to confirm or "
                   f"reject it.")
    db.audit("prd.decision", {"id": did, "topic": topic, "status": status, "statement": statement, "quote": quote,
                              "evidence_message_id": evidence_message_id, "domain": domain,
                              **({"not_agreed_because": why_not} if why_not else {})},
             case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent")
    out = {"decision_id": did, "status": status, "domain": domain}
    if why_not:
        out["not_locked"] = (f"recorded as PROPOSED, not agreed: {why_not}. {source_user} sees a Confirm button for D-{did}; ask "
                             f"them to confirm it in your reply. Until then never write that they agreed.")
    return out


@tool("flag_conflict", """
Flag that new input contradicts an agreed decision, or another person's proposal. An agreed decision stays in force (never silently
overwritten); a human arbitrates and PRD approval and engineering tickets are blocked until the conflict is resolved.
The PM arbitrates product conflicts. Compliance has the final say when a cited policy is a compliance policy, the
decision is under one, or a compliance officer is a party (set domain='compliance' when it concerns calling hours,
consent, DND or recovery conduct).""",
      {"decision_id": {"type": "integer"}, "proposed_statement": {"type": "string"},
       "raised_by": {"type": "string", "description": "user id of the stakeholder whose input conflicts"},
       "rationale": {"type": "string", "description": "why these are contradictory and what each side wants"},
       "policy_refs": {"type": "array", "items": {"type": "string"}},
       "domain": {"type": "string", "enum": ["product", "compliance"]}},
      ["decision_id", "proposed_statement", "raised_by", "rationale"], risk="case_write")
def flag_conflict(ctx, decision_id, proposed_statement, raised_by, rationale, policy_refs=None, domain="product"):
    d = db.q1("SELECT * FROM decisions WHERE id=? AND case_id=?", (decision_id, ctx.case_id))
    if not d:
        raise ToolError(f"decision {decision_id} not found in this case")
    existing = db.q1("SELECT id FROM conflicts WHERE decision_id=? AND status='open'", (decision_id,))
    if existing:
        return {"conflict_id": existing["id"], "note": "a conflict is already open for this decision"}
    refs = sorted(set(policy_refs or []) | set(d.get("policy_refs") or []))
    final = _domain(refs, raised_by, d["agreed_by"], requested="compliance" if d.get("domain") == "compliance" else domain)
    arbiter = "compliance" if final == "compliance" else "pm"
    cid = db.insert("conflicts", {"case_id": ctx.case_id, "decision_id": decision_id,
                                  "existing_statement": d["statement"], "proposed_statement": proposed_statement,
                                  "raised_by": raised_by, "rationale": rationale, "domain": final, "policy_refs": refs,
                                  "created_at": db.now()})
    db.notify(f"role:{arbiter}", f"Conflict CF-{cid} on case #{ctx.case_id}: D-{decision_id} \"{d['statement'][:80]}\" vs "
                                 f"{raised_by}: \"{proposed_statement[:80]}\". Please arbitrate.", ctx.case_id)
    if arbiter == "compliance":
        db.notify("role:pm", f"Conflict CF-{cid} on case #{ctx.case_id} is a compliance matter: Compliance decides.",
                  ctx.case_id)
    for uid in {d["agreed_by"] or d["source_user"], raised_by} - {None}:
        db.notify(uid, f"Your inputs on case #{ctx.case_id} conflict ({d['topic']}); "
                       f"{'Compliance' if arbiter == 'compliance' else 'the PM'} has been asked to arbitrate.", ctx.case_id)
    who = "Compliance" if arbiter == "compliance" else "the PM"
    event(ctx, f"Conflict CF-{cid} flagged on decision D-{decision_id} ({d['topic']}). "
               + (f"The agreed decision stays in force until {who} resolves it." if d["status"] == "agreed" else
                  f"Neither position is agreed; {who} decides."))
    return {"already_notified": f"{who} (decides) and both people were notified: do not message them again",
            "conflict_id": cid, "decision_remains": d["statement"], "arbiter": arbiter, "domain": final}


def _missing_targets(sections: dict) -> list[str]:
    """Success metrics that say nothing measurable: placeholders ('X%', 'TBD', 'to be measured') or no number at all."""
    text = str(sections.get("goals_and_success_metrics", ""))
    lines = [ln.strip(" -*") for ln in text.split("\n") if ln.strip(" -*")]
    vague = [ln for ln in lines if _PLACEHOLDER.search(ln)]
    if not vague and lines and not re.search(r"\d", text):
        vague = lines
    return [ln[:200] for ln in vague]


_PLACEHOLDER = re.compile(r"\bTBD\b|\b[XYZN]\s?%|not agreed yet|\bto be (measured|determined|confirmed|defined|agreed|decided)\b", re.I)


def prd_open_items(case_id: int) -> dict:
    """What a PRD approver has to know before signing: nothing here may be silently presented as settled."""
    prd, case = get_prd(case_id), db.get_case(case_id)
    if not prd:
        return {}
    decs = decisions(case_id)
    written = [ln.strip(" -*") for ln in str(prd["sections"].get("open_questions", "")).split("\n") if ln.strip(" -*")]
    return {"confirmed_decisions": [f"D-{d['id']}: {d['statement']}" for d in decs if d["status"] == "agreed"],
            "proposed_decisions": [f"D-{d['id']}: {d['statement']}" for d in decs if d["status"] == "proposed"],
            "open_questions": list(dict.fromkeys([str(q) for q in case["open_questions"] or []] + written))[:12],
            "missing_targets": _missing_targets(prd["sections"])}


def _approver_names(role: str, case: dict | None = None) -> str:
    people = db.q("SELECT name, kind FROM users WHERE role=? ORDER BY name", (role,))
    names = ", ".join(u["name"] for u in people if case is None or auth.same_side(case, u))
    return f"{names} ({claims.ROLE_NAMES.get(role, role)})" if names else claims.ROLE_NAMES.get(role, role)


@tool("request_approval", """
Ask the right person to sign off; they are notified automatically. kinds:
- 'prd': the PM signs off the PRD exactly as it is now (required sections filled, no open conflicts, no unsourced numbers).
- 'config_change': an engineer approves exact setting changes. Pass changes, reason and impact.
- 'compliance_review': Compliance approves anything affecting calling hours, consent, DND or recovery conduct.
- 'data_access': Finance (the data owner) approves who may see or export payment data. Pass changes, reason and impact.
  A setting that Finance controls needs this approval before a config_change can be requested.
- 'resolution'.
Propose one exact value per setting and the narrowest access that solves the request. Never ask another department
instead of the one a policy names.""",
      {"kind": {"type": "string", "enum": list(APPROVER_FOR)}, "summary": {"type": "string"},
       "approver_role": {"type": "string", "enum": ["pm", "engineer", "compliance", "finance", "admin"]},
       "changes": {"type": "array", "description": "exact setting changes; the platform reads the current values itself",
                   "items": {"type": "object", "properties": {
                       "setting": {"type": "string", "description": "e.g. dialer.calling_window.end"},
                       "proposed_value": {"type": "string", "description": "one exact value (JSON for lists)"}},
                       "required": ["setting", "proposed_value"]}},
       "scope": {"type": "string", "description": "who and what is affected"},
       "reason": {"type": "string"}, "impact": {"type": "string", "description": "effect and risk of the change"},
       "config_keys": {"type": "array", "items": {"type": "string"}, "description": "settings touched, if no exact value is proposed yet"}},
      ["kind", "summary"], risk="external_write")
def request_approval(ctx, kind, summary, approver_role=None, config_keys=None, changes=None, scope="", reason="", impact=""):
    _case(ctx)
    if db.q1("SELECT id FROM approvals WHERE case_id=? AND kind=? AND status='pending'", (ctx.case_id, kind)):
        raise ToolError(f"a '{kind}' approval is already pending for this case")
    keys = sorted({c["setting"] for c in changes or []} | set(config_keys or []))
    controlled = config_changes.controlled_by(keys)
    touched = controlled.get("compliance", {})
    if kind in ("config_change", "data_access") and touched:
        raise ToolError(f"{sorted(touched)} are controlled by compliance policy {sorted(set(touched.values()))}: "
                        f"Compliance has the final say. Use kind='compliance_review' (approver compliance).")
    owned = controlled.get("finance", {})
    if kind == "config_change" and owned and not _data_access_approved(ctx.case_id, sorted(owned), changes or []):
        raise ToolError(f"{sorted(owned)} decide who sees payment data, so Finance (the data owner, {sorted(set(owned.values()))}) "
                        f"must approve first: request_approval(kind='data_access', changes=[...]). No other department can "
                        f"approve this instead.")
    role = approver_role or ("compliance" if touched else APPROVER_FOR[kind])
    if touched and role != "compliance":
        raise ToolError(f"role '{role}' cannot approve changes to {sorted(touched)}: they are controlled by compliance "
                        f"policy {sorted(set(touched.values()))}, so the approver must be compliance")
    if not auth.has_perm({"role": role}, f"approve:{kind}"):
        # otherwise the approval would sit in an inbox where nobody is allowed to decide it
        able = [r for r in auth.ROLE_PERMISSIONS if r != "admin" and auth.has_perm({"role": r}, f"approve:{kind}")]
        raise ToolError(f"role '{role}' cannot approve '{kind}'. Use one of: {', '.join(able)}")
    details = {k: claims.clean(ctx.case_id, v.strip(), f"approval {k}", turn_id=ctx.turn_id)
               for k, v in (("scope", scope), ("reason", reason), ("impact", impact)) if v and v.strip()}
    if changes:
        try:
            details["changes"] = config_changes.prepare(changes)
        except config_changes.ChangeError as e:
            raise ToolError(str(e))
    if kind in ("config_change", "data_access"):
        missing = [n for n in ("changes", "reason", "impact") if not details.get(n)]
        if missing:
            raise ToolError(f"the approver must see exactly what changes: missing {', '.join(missing)}. Read the current "
                            f"configuration (read_source_file config/settings.json) and pass changes=[{{setting, "
                            f"proposed_value}}], reason and impact.")
    elif kind == "compliance_review" and not changes:
        details["warnings"] = ["No exact new value is proposed."]
    summary = claims.clean(ctx.case_id, summary, "approval request", turn_id=ctx.turn_id)
    subject, subject_hash, subject_version = None, None, None
    if kind == "prd":
        prd = get_prd(ctx.case_id)
        if not prd:
            raise ToolError("no PRD exists yet")
        missing = [s for s in REQUIRED_FOR_APPROVAL if not prd["sections"].get(s, "").strip()]
        if missing:
            raise ToolError(f"PRD is missing required sections: {missing}")
        conflicts = open_conflicts(ctx.case_id)
        if conflicts:
            raise ToolError(f"cannot request PRD approval while conflicts are open: {[f'CF-{c['id']}' for c in conflicts]}")
        unsourced = [name for name, text in prd["sections"].items() if UNSOURCED in str(text)]
        if unsourced:
            raise ToolError(f"sections {unsourced} contain numbers labelled '{UNSOURCED}'. Cite a source ([msg #id], "
                            f"[data] or a knowledge id) or mark them '(suggested target)' first.")
        subject, subject_hash, subject_version = f"PRD v{prd['version']}", prd_fingerprint(ctx.case_id), prd["version"]
        details.update(prd_open_items(ctx.case_id))
    elif details.get("changes"):
        subject_hash = config_changes.fingerprint(details["changes"])
    take_up(ctx, "awaiting_approval")
    if kind == "prd":
        db.update("prds", "case_id", ctx.case_id, {"status": "in_review"})
    aid = db.insert("approvals", {"case_id": ctx.case_id, "kind": kind, "subject_ref": subject,
                                  "subject_hash": subject_hash, "subject_version": subject_version,
                                  "requested_role": role, "summary": summary, "details": details, "created_at": db.now()})
    db.notify(f"role:{role}", f"Approval AP-{aid} ({kind}) requested on case #{ctx.case_id}: {summary[:150]}", ctx.case_id)
    event(ctx, f"Approval AP-{aid} ({kind}) requested from {role}.")
    out = {"approval_id": aid, "approver_role": role, "sent_to": _approver_names(role, db.get_case(ctx.case_id)),
           "note": "They were notified and get automatic reminders: do not send them another message about it."}
    disclosed = {k: details[k] for k in ("proposed_decisions", "open_questions", "missing_targets", "warnings") if details.get(k)}
    if disclosed:
        out["shown_to_approver_as_unresolved"] = disclosed
        out["advice"] = "Ask the requester about the most important of these in your reply; do not present them as settled."
    return out


def _data_access_approved(case_id: int, settings: list[str], wanted: list[dict]) -> bool:
    """Has Finance approved exactly these values on this case, and are the current values still the ones they saw?"""
    granted = []
    for a in db.q("SELECT details FROM approvals WHERE case_id=? AND kind='data_access' AND status='approved' AND "
                  "invalidated_at IS NULL", (case_id,)):
        changes = (a["details"] or {}).get("changes") or []
        if not config_changes.stale(changes):
            granted += [(c["setting"], c["proposed"]) for c in changes]
    try:
        asked = [(c["setting"], c["proposed"]) for c in config_changes.prepare([w for w in wanted if w["setting"] in settings])]
    except config_changes.ChangeError as e:
        raise ToolError(str(e))
    return bool(asked) and {s for s, _ in asked} == set(settings) and all(a in granted for a in asked)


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
        state = prd_approval_state(ctx.case_id)
        if state["open_conflicts"]:
            raise ToolError(f"engineering tickets are blocked while conflicts are open ({', '.join(state['open_conflicts'])}): "
                            f"wait for the arbiter's decision")
        if not state["valid"]:
            raise ToolError(f"engineering tickets require a valid, current PRD approval ({state['reason']}). "
                            f"Request approval (kind='prd') once the PRD is ready.")
    take_up(ctx, "in_progress")
    ids = []
    for t in tickets:
        t = {**t, **{k: claims.clean(ctx.case_id, t[k], f"ticket {k}", turn_id=ctx.turn_id) for k in ("title", "description")}}
        deps = [ids[i] for i in (t.get("depends_on") or []) if isinstance(i, int) and 0 <= i < len(ids)]
        ids.append(db.insert("tickets", {
            "case_id": ctx.case_id, "kind": kind, "title": t["title"], "description": t["description"],
            "acceptance_criteria": t["acceptance_criteria"], "assignee_role": t.get("assignee_role") or "engineer",
            "depends_on": deps, "created_at": db.now(), "updated_at": db.now(),
        }))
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


_GREETING = re.compile(r"^\W*(?i:hi|hello|dear|hey)\s+([A-Z][a-z]+)")


def _already_told(ctx, recipient: str) -> str | None:
    """Why another message to this recipient would only repeat what they already have."""
    if recipient.startswith("role:"):
        pending = db.q1("SELECT id, kind, created_at FROM approvals WHERE case_id=? AND status='pending' AND requested_role=? AND "
                        "created_at >= ? ORDER BY id DESC", (ctx.case_id, recipient[5:],
                                                            claims.now_plus(-config.settings.approval_reminder_hours)))
        if pending:
            return f"they were notified about AP-{pending['id']} and get automatic reminders"
    started = db.q1("SELECT ts FROM audit_log WHERE turn_id=? AND action='turn.start'", (ctx.turn_id,)) if ctx.turn_id else None
    if started and db.q1("SELECT 1 FROM notifications WHERE case_id=? AND recipient=? AND created_at >= ?",
                         (ctx.case_id, recipient, started["ts"])):
        return "they were already notified about this case a moment ago"
    return None


@tool("notify_stakeholder", """Send a notification to a user (user id) or a staff role ('role:pm', 'role:engineer',
'role:compliance', 'role:admin'). Approvers and arbiters are notified automatically: do not repeat it. To ask Finance for an
approval use request_approval(kind='data_access'). A requester can only be notified about a case they can already see:
bringing another person into a case is a staff decision (ask role:pm to add them as a participant).""",
      {"recipient": {"type": "string"}, "message": {"type": "string"}}, ["recipient", "message"], risk="external_write")
def notify_stakeholder(ctx, recipient, message):
    if recipient.startswith("role:"):
        if recipient[5:] not in ("pm", "engineer", "compliance", "admin"):
            raise ToolError("unknown role. Notify a staff role (pm, engineer, compliance, admin) or one user by id."
                            + (" Finance is asked through request_approval(kind='data_access')." if recipient == "role:finance" else ""))
        here = db.get_case(ctx.case_id)
        reached = [u for u in db.q("SELECT id, name, kind FROM users WHERE role=?", (recipient[5:],)) if auth.same_side(here, u)]
    elif not (target := auth.get_user(recipient)):
        raise ToolError(f"unknown user '{recipient}'")
    else:
        reached = [target]
        case = _case(ctx)
        if not auth.can_view_case(target, case):
            raise ToolError(f"'{recipient}' cannot see this case, and notifying them would reveal it. Sharing a case "
                            f"with another requester is a staff decision: ask role:pm to add them as a participant.")
        last = db.q1("SELECT author_id FROM messages WHERE case_id=? AND author_type='user' ORDER BY id DESC",
                     (ctx.case_id,))
        if last and last["author_id"] == recipient:
            raise ToolError(f"'{recipient}' wrote the latest message and will read your reply directly. Put your "
                            f"questions or update in your reply, not in a notification.")
    names = {u["name"].split()[0].lower() for u in reached}
    addressed = _GREETING.match(message)
    here = db.get_case(ctx.case_id)
    everyone = {u["name"].split()[0].lower(): u["name"] for u in db.q("SELECT name, kind FROM users") if auth.same_side(here, u)}
    if addressed and addressed.group(1).lower() in everyone and addressed.group(1).lower() not in names:
        raise ToolError(f"not sent: the message is addressed to {everyone[addressed.group(1).lower()]}, but '{recipient}' reaches "
                        f"{', '.join(u['name'] for u in reached) or 'nobody'}. A message to one department never counts as "
                        f"having asked another.")
    if (told := _already_told(ctx, recipient)):
        return {"status": "not sent again", "why": told}
    if not recipient.startswith("role:"):
        parts = set(case["participants"] or [])
        if recipient not in parts:
            db.update_case(ctx.case_id, participants=sorted(parts | {recipient}))
    message = claims.strip_labels(claims.clean(ctx.case_id, message, "notification", turn_id=ctx.turn_id, for_reader=True))
    db.notify(recipient, message, ctx.case_id)
    event(ctx, f"Notified {recipient}: {message[:160]}")
    return {"status": "delivered", "to": ", ".join(u["name"] for u in reached) or recipient,
            "note": "This is a message, not an approval request."}


# ------------------------------------------------------------------ follow-ups

def waiting_for(case_id: int) -> str | None:
    """What this case is waiting for a person to do, in words, or None."""
    st = claims.state(case_id)
    if st["case_status"] in ("closed", "resolved", "duplicate"):
        return None
    for a in st["approvals"]:
        if a["status"] == "pending":
            return f"AP-{a['id']} ({claims.ROLE_NAMES.get(a['requested_role'], a['requested_role'])} has not decided yet)"
    for p in st["pull_requests"]:
        if p["status"] == "open":
            return f"PR-{p['id']} (waiting for an engineer's review)"
    if st["case_status"] == "deployed" and st["live"].get("status") != "passed":
        return f"PR-{st['live']['pr']} (deployed, but its live check has not passed)"
    if st["conflicts"]:
        return f"CF-{st['conflicts'][0]['id']} (waiting for {claims.ROLE_NAMES[st['conflicts'][0]['arbiter']]})"
    if st["escalations"]:
        return f"TKT-{st['escalations'][-1]} (with engineering)"
    if st["unconfirmed_difference"]:
        return "the question whether this is the same problem as another open report (not settled yet)"
    if st["awaiting_confirmation"]:
        return f"D-{st['awaiting_confirmation'][0]['id']} (not confirmed yet)"
    from resolver.agent.tools_fix import unsubmitted
    if a := unsubmitted(case_id):
        return f"repair attempt #{a['attempt_no']} (it passed all checks, but was not submitted for review)"
    return None


def ensure_followup(case_id: int, reply: str, turn_id: str | None) -> int | None:
    """After a reply: if someone was promised an update, or the case waits for a person, a check must be scheduled.
    The agent often forgets, so the platform does it. Bounded: after MAX_AUTO_FOLLOWUPS checks without any human
    activity the product manager is told instead, so a silent case cannot wake the model for ever."""
    case = db.get_case(case_id)
    if case["status"] in ("closed", "resolved", "duplicate") or db.q1(
            "SELECT 1 FROM followups WHERE case_id=? AND status='pending'", (case_id,)):
        return None
    waiting = waiting_for(case_id)
    if not waiting and not claims.promises_update(reply):
        return None
    last_human = db.q1("SELECT MAX(created_at) AS at FROM messages WHERE case_id=? AND (author_type='user' OR (author_type='event' "
                       "AND author_id IN (SELECT id FROM users)))", (case_id,))["at"] or ""
    silent = db.q1("SELECT COUNT(*) AS n FROM followups WHERE case_id=? AND auto=1 AND status='done' AND created_at >= ?",
                   (case_id, last_human))["n"]
    if silent >= MAX_AUTO_FOLLOWUPS:
        if not case["needs_human"]:
            db.update_case(case_id, needs_human=1)
            db.notify("role:pm", f"Case #{case_id} has been waiting for {waiting or 'a person'} without any reaction; automatic "
                                 f"checks have stopped.", case_id)
        return None
    reason = f"Check {waiting} and update the requester" if waiting else "Give the requester the promised update"
    fid = db.insert("followups", {"case_id": case_id, "due_at": claims.now_plus(config.settings.auto_followup_hours),
                                  "reason": reason, "auto": 1, "created_at": db.now()})
    db.audit("followup.scheduled", {"id": fid, "reason": reason, "auto": True}, case_id=case_id, turn_id=turn_id,
             actor_type="system", actor_id="platform")
    return fid


@tool("schedule_followup", "Schedule yourself to check back on this case later (e.g. chase a pending approval or blocked ticket, or verify a fix in production).",
      {"in_hours": {"type": "number"}, "reason": {"type": "string"}}, ["in_hours", "reason"], risk="case_write")
def schedule_followup(ctx, in_hours, reason):
    if (status := _case(ctx)["status"]) in ("closed", "resolved", "duplicate"):
        raise ToolError(f"the case is {status}: there is nothing left to follow up")
    reason = claims.clean(ctx.case_id, reason, "follow-up", turn_id=ctx.turn_id)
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
