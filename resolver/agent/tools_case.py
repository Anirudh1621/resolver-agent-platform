"""Tools that maintain the case's structured memory: facts, classification, status, knowledge."""
from resolver import access, auth, config, db, knowledge
from resolver.agent.registry import ToolContext, ToolError, tool

CATEGORIES = ["bug", "new_feature", "enhancement", "config_or_operational", "duplicate", "unclear"]
AGENT_STATUSES = ["gathering_info", "investigating", "fixing", "awaiting_review", "awaiting_approval",
                  "in_progress", "awaiting_validation", "resolved", "escalated", "reopened"]


def _case(ctx: ToolContext) -> dict:
    case = db.get_case(ctx.case_id)
    if not case:
        raise ToolError(f"case {ctx.case_id} not found")
    return case


def event(ctx: ToolContext, text: str) -> None:
    """Visible timeline note in the conversation (not addressed to anyone)."""
    db.add_message(ctx.case_id, "event", text, author_id="agent")


@tool("update_case_record", """
Persist what you have learned so it is remembered across turns and conversations (your only durable memory
besides the visible conversation). Record each confirmed fact with its source (user id, 'logs', 'database',
'code', 'knowledge:<id>'). Facts with an existing key are updated and the previous value is kept in history.
open_questions replaces the full list of still-unanswered questions. Never record guesses as facts.""",
      {
          "title": {"type": "string", "description": "Short, specific case title"},
          "summary": {"type": "string", "description": "Current understanding of the problem in 2-4 sentences"},
          "facts": {"type": "array", "items": {"type": "object", "properties": {
              "key": {"type": "string"}, "value": {"type": "string"}, "source": {"type": "string"}},
              "required": ["key", "value", "source"]}},
          "open_questions": {"type": "array", "items": {"type": "string"}},
          "priority": {"type": "string", "enum": ["low", "medium", "high", "critical", "unknown"]},
      }, risk="case_write")
def update_case_record(ctx, title=None, summary=None, facts=None, open_questions=None, priority=None):
    case = _case(ctx)
    changes = {}
    if title:
        changes["title"] = title[:120]
    if summary is not None:
        changes["summary"] = summary
    if priority:
        changes["priority"] = priority
    if open_questions is not None:
        changes["open_questions"] = open_questions
    if facts:
        stored = case["facts"] or {}
        for f in facts:
            key = f["key"].strip().lower().replace(" ", "_")
            prev = stored.get(key)
            entry = {"value": f["value"], "source": f["source"], "at": db.now()}
            if prev and prev["value"] != f["value"]:
                entry["previous"] = (prev.get("previous") or []) + [{k: prev[k] for k in ("value", "source", "at")}]
            elif prev:
                entry["previous"] = prev.get("previous") or []
            stored[key] = entry
        changes["facts"] = stored
    db.update_case(ctx.case_id, **changes)
    case = _case(ctx)
    return {"saved": True, "facts_known": sorted(case["facts"].keys()), "open_questions": case["open_questions"]}


@tool("set_classification", """
Set or revise the case classification. Always give a rationale grounded in evidence. Call again whenever new
information changes your view (the full history is kept and shown to humans). Use 'unclear' until you have
enough information. category 'duplicate' must be set via mark_duplicate instead.""",
      {
          "category": {"type": "string", "enum": CATEGORIES},
          "confidence": {"type": "number", "description": "0.0 - 1.0"},
          "rationale": {"type": "string"},
          "evidence": {"type": "array", "items": {"type": "string"}},
      }, ["category", "confidence", "rationale"], risk="case_write")
def set_classification(ctx, category, confidence, rationale, evidence=None):
    case = _case(ctx)
    cls = case["classification"] or {}
    prev = cls.get("category")
    history = cls.get("history", [])
    last_human = next((h for h in reversed(history) if h.get("by", "agent") != "agent"), None)
    entry = {"category": category, "confidence": max(0.0, min(1.0, float(confidence))), "rationale": rationale,
             "evidence": evidence or [], "at": db.now(), "by": "agent"}
    history.append(entry)
    db.update_case(ctx.case_id, classification={**entry, "history": history})
    note = ""
    if prev and prev != category:
        db.audit("case.reclassified", {"from": prev, "to": category, "rationale": rationale},
                 case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent")
        event(ctx, f"Classification revised: {prev} -> {category}. Reason: {rationale}")
        if last_human and last_human["category"] != category:
            db.notify(last_human["by"], f"Agent re-classified case #{ctx.case_id} to {category} after you set "
                                        f"{last_human['category']}. Reason: {rationale}", ctx.case_id)
            note = f" A human ({last_human['by']}) had set '{last_human['category']}'; they were notified of your change."
    elif not prev:
        event(ctx, f"Classified as {category} (confidence {entry['confidence']:.0%}). {rationale}")
    if category not in ("unclear", "duplicate") and entry["confidence"] < 0.5:
        note += (" Confidence is low: keep gathering evidence and confirm with the requester before acting on it "
                 "(code changes need a bug classification with confidence >= "
                 f"{config.settings.min_fix_confidence:.0%}).")
    return f"classification set to {category}.{note}"


@tool("set_status", """
Move the case through its workflow. Guards are enforced: 'resolved' requires a resolution text and no open
pull requests, pending approvals or unfinished tickets. Use 'awaiting_validation' when a fix/answer has been
delivered and you have asked the requester to confirm it solved their problem. A business requester's case can only
become 'resolved' after they confirm: either they press Confirm in the app (which resolves it), or you pass
confirmation_message_id = the id of their message, sent after the case reached awaiting_validation, in which they
say it is solved. Use 'reopened' when the requester reports the delivered solution did not work.""",
      {
          "status": {"type": "string", "enum": AGENT_STATUSES},
          "reason": {"type": "string"},
          "resolution": {"type": "string", "description": "Required for 'resolved': what was done and why it solves the problem"},
          "confirmation_message_id": {"type": "integer",
                                      "description": "for 'resolved' on a requester's case: their confirming message"},
      }, ["status", "reason"], risk="case_write")
def set_status(ctx, status, reason, resolution=None, confirmation_message_id=None):
    case = _case(ctx)
    if case["status"] in ("closed", "duplicate") and status != "reopened":
        raise ToolError(f"case is {case['status']}; only 'reopened' is allowed")
    if status == "resolved":
        if not resolution:
            raise ToolError("'resolution' is required when resolving")
        blockers = []
        for pr in db.q("SELECT id FROM pull_requests WHERE case_id=? AND status='open'", (ctx.case_id,)):
            blockers.append(f"PR-{pr['id']} is still open")
        for ap in db.q("SELECT id, kind FROM approvals WHERE case_id=? AND status='pending'", (ctx.case_id,)):
            blockers.append(f"approval AP-{ap['id']} ({ap['kind']}) is pending")
        for t in db.q("SELECT id, status FROM tickets WHERE case_id=? AND status NOT IN ('done','wont_do')", (ctx.case_id,)):
            blockers.append(f"ticket TKT-{t['id']} is {t['status']}")
        if blockers:
            raise ToolError("cannot resolve yet: " + "; ".join(blockers))
        _require_confirmation(ctx, case, confirmation_message_id)
    changes = {"status": status}
    if resolution:
        changes["resolution"] = resolution
    if status == "reopened":
        changes["needs_human"] = 0
    db.update_case(ctx.case_id, **changes)
    details = {"from": case["status"], "to": status, "reason": reason}
    if status == "awaiting_validation":  # a confirmation must come after this point in the conversation
        details["last_message_id"] = db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=?", (ctx.case_id,))["id"]
    db.audit("case.status", details, case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent")
    if status != case["status"]:
        event(ctx, f"Status: {case['status']} -> {status}. {reason}")
    if status == "resolved":
        cat = (case["classification"] or {}).get("category", "unknown")
        knowledge.add_item(f"CASE-{ctx.case_id}", "case_resolution", f"Case #{ctx.case_id}: {case['title']}",
                           f"Category: {cat}\nProblem: {case['summary'] or case['description']}\nResolution: {resolution}",
                           f"case:{ctx.case_id}")
        db.notify(case["requester_id"], f"Case #{ctx.case_id} resolved: {resolution[:200]}", ctx.case_id)
        notify_linked_duplicates(ctx.case_id, "resolved")
    return f"status is now {status}"


@tool("search_knowledge", """
Search organisational knowledge: policies (authoritative business/compliance rules), product docs, past bugs,
historical PRDs, resolved cases and lessons learned from human corrections. Results include status/authority/
updated date: prefer active, higher-authority, newer items and say so explicitly when sources conflict.""",
      {"query": {"type": "string"},
       "kinds": {"type": "array", "items": {"type": "string", "enum": ["policy", "doc", "past_bug", "prd", "case_resolution", "lesson"]}}},
      ["query"])
def search_knowledge(ctx, query, kinds=None):
    results = knowledge.search(query, kinds, k=5, allow=access.knowledge_filter_for_case(ctx.case_id))
    return results or "no matching knowledge"


@tool("find_similar_cases", """Find other cases (open or resolved) similar to a description: use it to detect duplicates and
recurring issues. Cases the people on this case may not see are listed as confidential (id, status and similarity only).""",
      {"query": {"type": "string"}}, ["query"])
def find_similar_cases(ctx, query):
    return knowledge.similar_cases(query, exclude_case_id=ctx.case_id, allow=access.case_filter_for_case(ctx.case_id),
                                   hidden="redact") or "no similar cases"


@tool("mark_duplicate", """
Link this case as a duplicate of an existing case. The requester is told when the original is resolved. Linking does
NOT give them access to the original case: if they may not see it, staff are asked to decide whether to share it.
Only use when the underlying problem is the same, not merely similar.""",
      {"original_case_id": {"type": "integer"}, "rationale": {"type": "string"}},
      ["original_case_id", "rationale"], risk="case_write")
def mark_duplicate(ctx, original_case_id, rationale):
    case = _case(ctx)
    original = db.get_case(original_case_id)
    if not original or original_case_id == ctx.case_id:
        raise ToolError("original case not found")
    requester = auth.get_user(case["requester_id"])
    shared = bool(requester and auth.can_view_case(requester, original))
    if not shared:  # sharing another requester's case is a human decision, never a side effect of linking
        db.notify("role:pm", f"Case #{ctx.case_id} ({case['requester_id']}) was linked as a duplicate of case "
                             f"#{original_case_id}. Share #{original_case_id} with {case['requester_id']} only if "
                             f"appropriate (Add participant on that case).", original_case_id)
    cls = case["classification"] or {}
    history = cls.get("history", []) + [{"category": "duplicate", "confidence": 0.9, "rationale": rationale,
                                         "at": db.now(), "by": "agent", "duplicate_of": original_case_id}]
    db.update_case(ctx.case_id, duplicate_of=original_case_id, status="duplicate",
                   classification={**history[-1], "history": history})
    # the original case now carries the work: this one must not wake the agent again
    db.execute("UPDATE followups SET status='cancelled' WHERE case_id=? AND status='pending'", (ctx.case_id,))
    # The original's timeline is read by the original's viewers: quote this report only if they may see it.
    quote = (f" from {case['requester_id']}: \"{case['description'][:200]}\""
             if access.audience_may_see_case(original, case) else " (another requester; details are confidential)")
    db.add_message(original_case_id, "event", f"Duplicate report linked: case #{ctx.case_id}{quote}", author_id="agent")
    event(ctx, f"Marked as duplicate of case #{original_case_id}. "
               + (rationale if shared else "You will be notified when that case is resolved."))
    db.audit("case.duplicate", {"original": original_case_id, "rationale": rationale, "shared": shared},
             case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent")
    out = {"linked_to": original_case_id, "original_status": original["status"],
           "requester_can_view_original": shared}
    if shared:
        out["original_title"] = original["title"]
    else:
        out["note"] = ("The requester may not see the original case: tell them it is linked to an existing report "
                       "that is being handled and that they will be notified when it is resolved. Do not describe it.")
    return out


def _require_confirmation(ctx, case: dict, message_id) -> None:
    """A requester's case is resolved by the requester's confirmation, not by the agent's own judgement."""
    requester = auth.get_user(case["requester_id"])
    if not requester or auth.staff(requester):
        return  # raised by staff: they own the outcome themselves
    delivered = db.q1("SELECT * FROM audit_log WHERE case_id=? AND action='case.status' AND "
                      "json_extract(details, '$.to')='awaiting_validation' ORDER BY id DESC", (ctx.case_id,))
    if not delivered or case["status"] != "awaiting_validation":
        raise ToolError("a requester's case is resolved only after they confirm. Deliver the answer or fix, set "
                        "status 'awaiting_validation' and ask them to confirm it solved their problem.")
    if message_id is None:
        raise ToolError(f"{case['requester_id']} has not confirmed. Wait for their reply (they can also press Confirm "
                        f"in the app), then pass confirmation_message_id = their confirming message.")
    msg = db.q1("SELECT * FROM messages WHERE id=? AND case_id=? AND author_type='user'", (message_id, ctx.case_id))
    after_id = (delivered["details"] or {}).get("last_message_id")
    later = msg and (msg["id"] > after_id if after_id is not None else msg["created_at"] > delivered["ts"])
    if not msg or msg["author_id"] != case["requester_id"] or not later:
        raise ToolError(f"msg #{message_id} is not a message from {case['requester_id']} sent after the case reached "
                        f"awaiting_validation. Only their own later confirmation counts.")
    db.update_case(ctx.case_id, confirmed_at=db.now(), confirmed_by=case["requester_id"])


def notify_linked_duplicates(case_id: int, outcome: str) -> None:
    """Tell requesters whose cases were linked to `case_id` what happened to it, without revealing its content."""
    for dup in db.q("SELECT id, requester_id FROM cases WHERE duplicate_of=?", (case_id,)):
        db.notify(dup["requester_id"], f"The issue your case #{dup['id']} was linked to has been {outcome}.", dup["id"])
        db.add_message(dup["id"], "event", f"The original case this report was linked to has been {outcome}.",
                       author_id="system")
