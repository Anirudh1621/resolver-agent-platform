"""Cases: list, create, detail, conversation, feedback and exports."""
from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse

from resolver import access, auth, claims, confirmation, db, delivery, duplicates, knowledge, metrics, presentation, workflow
from resolver import repair_status
from resolver.agent import orchestrator
from resolver.agent.context import render_case_file
from resolver.agent.tools_fix import blocked_edits
from resolver.agent.tools_product import PRD_SECTIONS, decisions, get_prd, prd_approval_state, prd_open_items
from resolver.api.deps import ConfirmIn, DuplicateIn, FeedbackIn, MessageIn, OptionalTextIn, TextIn, User, visible_case

router = APIRouter(prefix="/api/cases", tags=["cases"])


@router.get("")
def list_cases(user=User):
    rows = db.q("SELECT c.id, c.title, c.status, c.requester_id, c.participants, c.classification, c.priority, c.busy, "
                "c.is_example, "
                "c.needs_human, c.pending_retry, c.last_error, c.duplicate_of, c.summary, c.created_at, c.updated_at, "
                "(SELECT COUNT(*) FROM messages m WHERE m.case_id = c.id) AS message_count "
                "FROM cases c ORDER BY c.updated_at DESC")
    out = []
    for c in rows:
        if not auth.can_view_case(user, c):
            continue
        cls = c.pop("classification") or {}
        c["category"], c["confidence"] = cls.get("category"), cls.get("confidence")
        c["has_error"] = bool(c.pop("last_error"))
        c["summary"] = (presentation.for_user(c["id"], user).text(c["summary"]) or "")[:240]   # staff: as stored
        out.append(_hide_original(c, user))
    return out


@router.post("")
def create_case(body: TextIn, user=User):
    return {"id": workflow.create_case(user, body.text)}


@router.get("/{case_id}")
def get_case(case_id: int, user=User):
    case = visible_case(case_id, user)
    turns = metrics.turn_summaries(case_id)
    staff = auth.staff(user)
    if case["busy"] and turns and turns[0]["status"] == "incomplete":
        turns[0]["status"] = "running"
    # Read once, and before the conversation: if the answer changes meanwhile, this page can only be refused, never confirm the new one.
    proposal = confirmation.asked(case_id) if case["status"] == "awaiting_validation" else None
    view = presentation.for_user(case_id, user)          # staff: the records as they are; a requester: what a reply may say
    return {
        "case": view.case(_hide_original(case, user)),
        "messages": [view.message(m) for m in db.q("SELECT * FROM messages WHERE case_id=? ORDER BY id", (case_id,))],
        "prd": get_prd(case_id), "prd_sections": PRD_SECTIONS,
        "prd_versions": db.q("SELECT version, change_note, author, created_at FROM prd_versions WHERE case_id=? "
                             "ORDER BY version DESC", (case_id,)),
        "decisions": decisions(case_id),
        "conflicts": db.q("SELECT * FROM conflicts WHERE case_id=? ORDER BY id", (case_id,)),
        "attempts": [view.attempt(_attempt_view(a)) for a in db.q(
            "SELECT id, attempt_no, hypothesis, root_cause, changed_files, diff, base_attempt_id, test_status, test_output, "
            "regression, failure, diagnostic, created_at FROM fix_attempts WHERE case_id=? ORDER BY id", (case_id,))],
        "pull_requests": [view.pull_request({**p, "recovery": delivery.recovery_view(p["id"])}) for p in
                          db.q("SELECT * FROM pull_requests WHERE case_id=? ORDER BY id", (case_id,))],
        "tickets": [view.ticket(t) for t in db.q("SELECT * FROM tickets WHERE case_id=? ORDER BY id", (case_id,))],
        "approvals": [view.approval({**a, "blockers": workflow.approval_blockers(a)})
                      for a in db.q("SELECT * FROM approvals WHERE case_id=? ORDER BY id", (case_id,))],
        "prd_approval": prd_approval_state(case_id),
        "prd_open_items": prd_open_items(case_id),
        "status_items": claims.status_items(case_id, view.snapshot()),
        "repair_status": status.payload() if (status := repair_status.project(view.snapshot())) else None,
        # `text` stays a short preview for older pages. The page and the records use the same complete answer.
        "to_confirm": ({"text": proposal["preview"], "version": proposal["version"],
                        **({"full_text": proposal["text"]} if proposal["text"] != proposal["preview"] else {})}
                       if proposal else None),
        "duplicate_check": _duplicate_check(case_id, user) if staff else None,
        "blocked_edits": blocked_edits(case_id) if staff else [],
        "conflict_arbiters": {c["id"]: ("compliance" if c["domain"] == "compliance" else "pm")
                              for c in db.q("SELECT id, domain FROM conflicts WHERE case_id=?", (case_id,))},
        "followups": [view.followup(f) for f in db.q("SELECT * FROM followups WHERE case_id=? ORDER BY id", (case_id,))],
        "feedback": db.q("SELECT * FROM feedback WHERE case_id=? ORDER BY id", (case_id,)),
        "activity": [view.activity(a) for a in
                     db.q("SELECT * FROM audit_log WHERE case_id=? ORDER BY id DESC LIMIT 400", (case_id,))],
        "turns": turns,
        "similar_cases": knowledge.similar_cases(f"{case['title']} {case['description']}", case_id,
                                                 allow=access.case_filter_for_user(user)),
        "metrics": metrics.compute(case_id),
    }


def _hide_original(case: dict, user: dict) -> dict:
    """A requester learns that their case is a duplicate, never the number of a case they may not open."""
    original = case.get("duplicate_of")
    if not original or auth.can_view_case(user, db.get_case(original)):
        return case
    out = {**case, "duplicate_of": None, "duplicate_hidden": True}
    if isinstance(case.get("classification"), dict):
        cls = case["classification"]
        out["classification"] = {k: v for k, v in cls.items() if k != "duplicate_of"}
        out["classification"]["history"] = [{k: v for k, v in h.items() if k != "duplicate_of"} for h in cls.get("history", [])]
    return out


def _duplicate_check(case_id: int, user: dict) -> dict:
    """For staff: strong matches nobody has answered yet, and the ones the agent (or a person) said are different, with who confirmed that."""
    from resolver.agent.tools_case import strong_matches
    answers = duplicates.answers(case_id)
    # strong_matches redacts what the case's audience may not read, so titles come from the case itself, for this viewer
    others = [db.get_case(m["case_id"]) for m in strong_matches(case_id) if m["case_id"] not in answers]
    holds = {r["other_case_id"] for r in duplicates.unconfirmed(case_id)}
    return {"may_decide": duplicates.may_decide(user) and db.get_case(case_id)["status"] not in delivery.TERMINAL,
            "open": [{"id": o["id"], "title": o["title"], "status": o["status"]} for o in others if auth.can_view_case(user, o)],
            "dismissed": [{"id": d["other_case_id"], "reason": d["reason"], "by": d["decided_by"], "at": d["created_at"],
                           "unconfirmed": d["standing"] != "different", "standing": d["standing"], "holds": other in holds,
                           "confirmed_via": d["confirmed_via"], "confirmed_by": d["confirmed_by"], "comment": d["comment"]}
                          for other, d in answers.items()]}


def _attempt_view(a: dict) -> dict:
    """An attempt with the evidence a reviewer needs: tests, regression test, latest outcome verification, and the
    platform's current verdict on whether a repair request may be opened from it (and why not)."""
    from resolver.agent.tools_fix import latest_verification, repair_gate
    v = latest_verification(a["id"])
    gate = repair_gate(a["id"])
    fixes = db.q("SELECT path, reason, before, after, created_at FROM test_corrections WHERE attempt_id=? ORDER BY id", (a["id"],))
    return {**a, "corrections": fixes, "verification": v and {k: v[k] for k in ("id", "status", "summary", "coverage", "mismatches",
                                                          "complaint", "verifier", "created_at")},
            "gate": {"ok": gate["ok"], "reason": gate["reason"], "verification": gate.get("verification")}}


def _activity_row(row: dict, user: dict) -> dict:
    """One audit row as this reader may read it (resolver/presentation.py)."""
    return presentation.for_user(row.get("case_id"), user).activity(row)


@router.get("/{case_id}/context", response_class=PlainTextResponse)
def case_context(case_id: int, user=User):
    """Staff: the exact case file the agent sees on its next turn (for debugging and explaining decisions). A requester gets the
    same file made from their view: model texts as a reply would show them, repair proposals as their recorded status."""
    visible_case(case_id, user)
    return render_case_file(case_id) if auth.staff(user) else render_case_file(case_id, view=presentation.for_user(case_id, user))


@router.post("/{case_id}/messages")
def post_message(case_id: int, body: MessageIn, user=User):
    visible_case(case_id, user)
    workflow.post_message(user, case_id, body.text, version=body.version)
    return {"ok": True}


@router.post("/{case_id}/participants")
def add_participant(case_id: int, body: TextIn, user=User):
    visible_case(case_id, user)
    workflow.add_participant(user, case_id, body.text.strip())
    return {"ok": True}


@router.post("/{case_id}/retry")
def retry(case_id: int, user=User):
    case = visible_case(case_id, user)
    if case["busy"]:  # a turn is already running (double click, second tab): don't queue a redundant round
        return {"ok": True, "queued": False, "detail": "the agent is already working on this case"}
    db.audit("turn.manual_retry", {}, case_id=case_id, actor_type="user", actor_id=user["id"])
    orchestrator.submit_turn(case_id, "manual_retry")
    return {"ok": True, "queued": True}


@router.post("/{case_id}/duplicate-check")
def decide_duplicate(case_id: int, body: DuplicateIn, user=User):
    """Staff who may decide it: is a report that looks the same really a different problem?"""
    visible_case(case_id, user)
    visible_case(body.other, user)
    return workflow.decide_duplicate(user, case_id, body.other, body.different, body.comment)


@router.post("/{case_id}/check-live")
def check_live(case_id: int, user=User):
    """Engineers: have production checked again, after a live check without a good answer or a deployment that was cut off."""
    visible_case(case_id, user)
    return workflow.check_live_again(user, case_id)


@router.post("/{case_id}/feedback")
def feedback(case_id: int, body: FeedbackIn, user=User):
    visible_case(case_id, user)
    return workflow.give_feedback(user, case_id, body.target, body.verdict, body.correction, body.comment)


@router.post("/{case_id}/close")
def close(case_id: int, body: OptionalTextIn, user=User):
    visible_case(case_id, user)
    workflow.close_case(user, case_id, body.text)
    return {"ok": True}


@router.post("/{case_id}/confirm")
def confirm(case_id: int, body: ConfirmIn, user=User):
    """The requester confirms the delivered fix or answer solved their problem."""
    visible_case(case_id, user)
    return workflow.confirm_resolution(user, case_id, body.text, version=body.version)


@router.post("/{case_id}/reopen")
def reopen(case_id: int, body: TextIn, user=User):
    """The problem is not solved: back to the agent, with what is still wrong."""
    visible_case(case_id, user)
    return workflow.reopen_case(user, case_id, body.text)


# ------------------------------------------------------------------ PRD

def _prd_markdown(case: dict, sections: dict, version: int, status: str, decs: list[dict]) -> str:
    out = [f"# PRD: {case['title']}  (v{version}, {status})\n"]
    for s in PRD_SECTIONS:
        if sections.get(s):
            out.append(f"## {s.replace('_', ' ').title()}\n{sections[s]}\n")
    items = prd_open_items(case["id"])
    unsettled = [("Proposed, not agreed", items.get("proposed_decisions")), ("Open question", items.get("open_questions")),
                 ("No measurable target yet", items.get("missing_targets"))]
    if any(v for _, v in unsettled):
        out.append("## Still open\n" + "\n".join(f"- {label}: {x}" for label, v in unsettled for x in v or []) + "\n")
    if decs:
        out.append("## Decisions\n" + "\n".join(
            f"- D-{d['id']} [{d['status']}] {d['topic']}: {d['statement']} (agreed by {d.get('agreed_by') or '-'})"
            for d in decs))
    return "\n".join(out)


@router.get("/{case_id}/prd.md", response_class=PlainTextResponse)
def prd_markdown(case_id: int, user=User):
    case = visible_case(case_id, user)
    prd = get_prd(case_id)
    if not prd:
        raise HTTPException(404, "no PRD")
    return _prd_markdown(case, prd["sections"], prd["version"], prd["status"], decisions(case_id))


@router.get("/{case_id}/prd/versions/{version}")
def prd_version(case_id: int, version: int, user=User):
    """A full snapshot of one PRD version (sections and the decisions in force at the time), for comparison."""
    visible_case(case_id, user)
    row = db.q1("SELECT * FROM prd_versions WHERE case_id=? AND version=? ORDER BY id DESC LIMIT 1", (case_id, version))
    if not row:
        raise HTTPException(404, "no such PRD version")
    return row


# ------------------------------------------------------------------ export

@router.get("/{case_id}/report.md", response_class=PlainTextResponse)
def case_report(case_id: int, user=User):
    """A self-contained Markdown report of the case: what was asked, what the agent found and did, and who approved what."""
    view = presentation.for_user(case_id, user)
    case = view.case(visible_case(case_id, user))
    users = {u["id"]: u for u in db.q("SELECT * FROM users")}
    name = lambda uid: users.get(uid, {}).get("name", uid or "-")  # noqa: E731
    cls = case["classification"] or {}
    m = metrics.compute(case_id)
    lines = [f"# Case #{case['id']}: {case['title']}", "",
             f"- **Status:** {case['status']}", f"- **Priority:** {case['priority']}",
             f"- **Requester:** {name(case['requester_id'])}",
             f"- **Opened:** {case['created_at']}  ·  **Last update:** {case['updated_at']}", "",
             "## Original request", "", case["description"], ""]
    if status := repair_status.project(view.snapshot()):
        lines += ["## Recorded repair progress", "", status.reply(), ""]
    if case["summary"]:
        lines += ["## Current understanding", "", case["summary"], ""]
    if cls.get("category"):
        lines += ["## Classification", "", f"**{cls['category']}** (confidence {cls.get('confidence', 0):.0%}): "
                  f"{cls.get('rationale', '')}", ""]
        lines += [f"- {e}" for e in cls.get("evidence") or []]
        if len(cls.get("history", [])) > 1:
            lines += ["", "History: " + " → ".join(f"{h['category']} ({name(h.get('by')) if h.get('by') != 'agent' else 'agent'})"
                                                   for h in cls["history"])]
        lines.append("")
    if case["facts"]:
        lines += ["## Facts established", "", "| Fact | Value | Source |", "|---|---|---|"]
        lines += [f"| {k} | {str(f['value']).replace('|', '/')} | {f['source']} |" for k, f in case["facts"].items()]
        lines.append("")
    attempts = db.q("SELECT * FROM fix_attempts WHERE case_id=? ORDER BY id", (case_id,))
    if attempts:
        lines += ["## Fix attempts", ""]
        for a in attempts:
            if view.staff:
                lines += [f"### Attempt {a['attempt_no']}: tests {a['test_status']}", "",
                          f"**Hypothesis:** {a['hypothesis']}", "", f"**Root cause:** {a['root_cause']}", "",
                          "```diff", a["diff"].strip(), "```", ""]
            else:
                lines += [f"### Attempt {a['attempt_no']}: tests {a['test_status']}", "", view.attempt(_attempt_view(a))["status_text"], ""]
    for p in (view.pull_request(p) for p in db.q("SELECT * FROM pull_requests WHERE case_id=? ORDER BY id", (case_id,))):
        lines += [f"## PR-{p['id']}: {p['title']} ({p['status']})", "", p["description"], ""]
        if p["review_comment"]:
            lines += [f"Review by {name(p['reviewer_id'])}: {p['review_comment']}", ""]
        if cut_off := delivery.recovery_view(p["id"]):
            lines += [f"**The deployment was cut off and production needs recovery by an engineer.** {cut_off['detail']}.", ""]
        if p["live_check"].get("status"):
            lines += [f"Live check after the deployment: **{p['live_check']['status']}**. {p['live_check'].get('summary', '')}", ""]
    prd = get_prd(case_id)
    if prd:
        lines += [_prd_markdown(case, prd["sections"], prd["version"], prd["status"], decisions(case_id)).replace("# PRD", "## PRD", 1), ""]
    tickets = [view.ticket(t) for t in db.q("SELECT * FROM tickets WHERE case_id=? ORDER BY id", (case_id,))]
    if tickets:
        lines += ["## Tickets", ""] + [f"- TKT-{t['id']} [{t['status']}] {t['title']} ({t['kind']}, {t['assignee_role']})"
                                       for t in tickets] + [""]
    approvals = [view.approval(a) for a in db.q("SELECT * FROM approvals WHERE case_id=? ORDER BY id", (case_id,))]
    if approvals:
        lines += ["## Approvals", ""] + [f"- AP-{a['id']} {a['kind']} [{a['status']}] for {a['requested_role']}"
                                         f"{' by ' + name(a['decided_by']) if a['decided_by'] else ''}: {a['summary']}"
                                         for a in approvals] + [""]
    if case["resolution"]:
        lines += ["## Resolution" if case["status"] == "resolved" or case["confirmed_by"] else "## Answer (not confirmed)", "", case["resolution"], ""]
    lines += ["## Conversation", ""]
    for msg in (view.message(m) for m in db.q("SELECT * FROM messages WHERE case_id=? ORDER BY id", (case_id,))):
        who = {"agent": "Resolver", "event": "Event"}.get(msg["author_type"], name(msg["author_id"]))
        lines += [f"**{who}** · {msg['created_at']}", "", msg["content"], ""]
    lines += ["## Cost and effort", "",
              f"- LLM calls: {m['llm']['calls']} ({m['llm']['failed_calls']} failed)",
              f"- Tokens: {m['llm']['prompt_tokens']:,} in / {m['llm']['completion_tokens']:,} out",
              f"- Agent turns: {m['agent']['turns']}, tool calls: {m['agent']['tool_calls']} "
              f"({m['agent']['tool_errors']} errors)",
              f"- Latency p50 / p95: {m['llm']['latency_ms_p50']} / {m['llm']['latency_ms_p95']} ms", ""]
    return "\n".join(lines)
