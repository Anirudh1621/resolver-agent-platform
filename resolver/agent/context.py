"""Builds the model's context for a turn.

Strategy: instead of replaying every past tool call (expensive and unbounded), each turn gets
  1. the static system prompt,
  2. a structured CASE FILE rebuilt from persistent state (facts, classification + history, decisions,
     conflicts, PRD outline, fix attempts, PRs, tickets, approvals, follow-ups, retrieved knowledge),
  3. the last N visible conversation messages (users, agent replies, system events).
Within a turn the full tool transcript is kept. This keeps context bounded and cheap across long-running,
multi-stakeholder cases while nothing agreed is ever lost (it lives in the structured state).
"""
import json

from resolver import access, auth, config, db, duplicates, findings, knowledge
from resolver.agent.prompts import SYSTEM_PROMPT
from resolver.agent.tools_case import redact_matches, undecided_match
from resolver.agent.tools_fix import repair_gate, unsubmitted
from resolver.agent.tools_investigation import evidence_coverage
from resolver.agent.tools_product import PRD_SECTIONS, REQUIRED_FOR_APPROVAL, decisions, get_prd


def _users() -> dict:
    return {u["id"]: u for u in db.q("SELECT * FROM users")}


def render_case_file(case_id: int, view=None) -> str:
    """The agent's case file. With a requester's view (resolver/presentation.py) the same file as that person may read it: model
    texts as a reply would show them, repair proposals as their recorded status. The agent itself always gets the file unchanged."""
    case = db.get_case(case_id) if view is None else view.case(db.get_case(case_id))
    users = _users()
    req = users.get(case["requester_id"], {"name": case["requester_id"], "title": "", "role": ""})
    lines = [f"# CASE FILE  (case #{case['id']})",
             f"Title: {case['title']}",
             f"Requester: {req['name']} (id={case['requester_id']}, {req.get('title')}, role={req.get('role')})",
             f"Participants: {', '.join(case['participants'] or []) or '-'}",
             f"Status: {case['status']}   Priority: {case['priority']}   Opened: {case['created_at']}",
             f"Original request: {case['description']}"]
    if undecided := undecided_match(case_id):
        lines.append(f"{'NOT CONFIRMED YET' if duplicates.unconfirmed(case_id) else 'DECIDE FIRST, before you investigate'}: {undecided}")
    if case["duplicate_of"]:
        original = db.get_case(case["duplicate_of"])
        lines.append(f"Duplicate of case #{original['id']}" if original and access.audience_may_see_case(case, original)
                     else "Duplicate of an existing, confidential report")
    if case["summary"]:
        lines.append(f"Current understanding: {case['summary']}")
    cls = case["classification"] or {}
    if cls.get("category"):
        lines.append(f"\n## Classification: {cls['category']} (confidence {cls.get('confidence')})\nRationale: {cls.get('rationale')}")
        hist = cls.get("history", [])
        if len(hist) > 1:
            lines.append("History: " + " -> ".join(f"{h['category']} ({h.get('by', 'agent')})" for h in hist[-6:]))
    else:
        lines.append("\n## Classification: not set yet")
    facts = case["facts"] or {}
    if facts:
        lines.append("\n## Known facts (do not ask again)")
        for k, f in facts.items():
            changed = f" [changed; was: {f['previous'][-1]['value']}]" if f.get("previous") else ""
            lines.append(f"- {k}: {f['value']}  (source: {f['source']}){changed}")
    if case["open_questions"]:
        lines.append("\n## Open questions\n" + "\n".join(f"- {q}" for q in case["open_questions"]))

    known = findings.current(case_id)
    if known:
        lines.append("\n## Already measured in this case (production has not changed since: do not repeat)\n"
                     + "\n".join(f"- {f['text']}" for f in known))

    decs = decisions(case_id)
    if decs:
        lines.append("\n## Decisions (agreed = LOCKED)")
        for d in decs:
            lines.append(f"- D-{d['id']} [{d['status']}] {d['topic']}: {d['statement']} (by {d['agreed_by'] or d['source_user']})"
                         + (" NOT AGREED: waiting for their confirmation" if d["status"] == "proposed"
                            and d["confirmation_asked_at"] else ""))
    confs = db.q("SELECT * FROM conflicts WHERE case_id=? ORDER BY id", (case_id,))
    if confs:
        lines.append("\n## Conflicts")
        for c in confs:
            lines.append(f"- CF-{c['id']} [{c['status']}] on D-{c['decision_id']}: existing \"{c['existing_statement']}\" vs "
                         f"{c['raised_by']}: \"{c['proposed_statement']}\""
                         + (f" -> resolution: {c['resolution']} (by {c['resolved_by']})" if c["status"] != "open" else ""))
    prd = get_prd(case_id)
    if prd:
        filled = [s for s in PRD_SECTIONS if prd["sections"].get(s, "").strip()]
        missing = [s for s in REQUIRED_FOR_APPROVAL if s not in filled]
        lines.append(f"\n## PRD v{prd['version']} [{prd['status']}]  filled: {', '.join(filled)}"
                     + (f"  | missing for approval: {', '.join(missing)}" if missing else ""))
        for s in ("problem_statement", "goals_and_success_metrics", "proposed_solution"):
            if prd["sections"].get(s):
                lines.append(f"### {s}\n{knowledge.excerpt(prd['sections'][s], 600)}")

    if cls.get("category") == "bug":
        cov = evidence_coverage(case_id)
        lines.append("\n## Evidence consulted\n" + "\n".join(f"- [{'x' if used else ' '}] {name}" for name, used in cov.items()))
    attempts = db.q("SELECT id, attempt_no, hypothesis, test_status, changed_files, failure FROM fix_attempts WHERE case_id=? ORDER BY id", (case_id,))
    if attempts:
        lines.append(f"\n## Fix attempts (max {config.settings.max_fix_attempts})")
        for a in attempts:
            gate = repair_gate(a["id"])
            lines.append(f"- attempt_id={a['id']} #{a['attempt_no']} tests={a['test_status']} regression_test={gate['regression']} "
                         f"outcome={gate['verification']} files={a['changed_files']}: "
                         + (knowledge.excerpt(a["hypothesis"], 200) if view is None else view.STAFF_ONLY)
                         + ("" if gate["ok"] else f"\n  repair request blocked: {knowledge.excerpt(gate['reason'], 220)}")
                         + (f"\n  {knowledge.excerpt(a['failure']['detail'], 300)}" if (a["failure"] or {}).get("kind") == "existing_test" and view is None else ""))
        if ready := unsubmitted(case_id):
            lines.append(f"NEXT STEP: attempt #{ready['attempt_no']} has passed every check and is not submitted for review: "
                         f"open_pull_request(attempt_id={ready['id']}, ...)")
    for title, sql, fmt in [
        ("Pull requests", "SELECT * FROM pull_requests WHERE case_id=?",
         lambda r: f"PR-{r['id']} [{r['status']}] {r['title']}" + (f" (review: {r['review_comment']})" if r["review_comment"] else "")
                   + (f"\n  live check by the platform: {r['live_check']['status']}. {r['live_check'].get('summary', '')}"
                      if r["live_check"].get("status") else "")),
        ("Tickets", "SELECT * FROM tickets WHERE case_id=?",
         lambda r: f"TKT-{r['id']} [{r['kind']}/{r['status']}] {r['title']}" + (f" BLOCKED: {r['blocked_reason']}" if r["blocked_reason"] else "")),
        ("Approvals", "SELECT * FROM approvals WHERE case_id=?",
         lambda r: f"AP-{r['id']} [{r['kind']}/{r['status']}] for {r['requested_role']}: {knowledge.excerpt(r['summary'], 120)}"
                   + (f" -> {r['decided_by']}: {r['comment']}" if r["decided_by"] else "")),
        ("Pending follow-ups", "SELECT * FROM followups WHERE case_id=? AND status='pending'",
         lambda r: f"due {r['due_at']}: {r['reason']}"),
    ]:
        rows = db.q(sql, (case_id,))
        if view is not None:
            rows = [{"Pull requests": view.pull_request, "Tickets": view.ticket, "Approvals": view.approval,
                     "Pending follow-ups": view.followup}[title](r) for r in rows]
        if rows:
            lines.append(f"\n## {title}\n" + "\n".join(f"- {fmt(r)}" for r in rows))

    # Retrieval-augmented context: done deterministically every turn (cheap) so the model starts informed.
    # Everything here can end up in a reply that every viewer of this case reads, so other cases' material is
    # filtered by the case's audience before ranking (resolver/access.py).
    query = f"{case['title']} {case['description']} {case['summary']}"
    allow_kb = access.knowledge_filter_for_case(case_id)
    try:
        kb = knowledge.search(query, k=4, allow=allow_kb, chars=260)
    except Exception as e:  # degrade gracefully
        kb = []
        lines.append(f"\n(knowledge store unavailable: {e})")
    if kb:
        lines.append("\n## Possibly relevant knowledge (verify relevance; use search_knowledge for more, with item_id to read one item completely)")
        for k in kb:
            flag = f" [SUPERSEDED by {k['superseded_by']}]" if k["status"] != "active" else ""
            lines.append(f"- {k['id']} ({k['kind']}, authority {k['authority']}, updated {k['updated']}){flag}: "
                         f"{k['title']} :: {k['content'].replace(chr(10), ' ')}")
    sim = knowledge.similar_cases(query, exclude_case_id=case_id, k=3, allow=access.case_filter_for_case(case_id),
                                  hidden="redact")
    sim = redact_matches(case_id, sim)
    if sim:
        cut = any("characters left out" in s.get("resolution", "") for s in sim)
        lines.append("\n## Similar cases (check whether this is a duplicate or a recurrence before investigating"
                     + ("; read a shortened solution completely before you use it: search_knowledge with item_id CASE-<number>" if cut else "")
                     + ")\n" + "\n".join(_similar_line(s) for s in sim))
    try:
        lessons = [l for l in knowledge.search(query, kinds=["lesson"], k=3, allow=allow_kb, chars=400) if l["score"] >= 0.08]
    except Exception:
        lessons = []
    if lessons:
        lines.append("\n## Lessons from past human corrections (apply them)\n"
                     + "\n".join(f"- {l['id']}: {l['content'].replace(chr(10), ' ')}" for l in lessons))
    lines.append("\n## People\n" + "\n".join(f"- {u['id']}: {u['name']}, {u['title']} (role {u['role']})" for u in users.values()
                                             if auth.same_side(case, u)))
    return "\n".join(lines)


def _similar_line(s: dict) -> str:
    dup = ", LIKELY DUPLICATE" if s["likely_duplicate"] else ""
    if s.get("confidential"):
        return (f"- match_ref {s['ref']} [{s['status']}] (similarity {s['score']}{dup}): another requester's case. Its "
                f"details are confidential: never describe it to the people on this case. You may link it with "
                f"mark_duplicate if the evidence shows the same problem.")
    return (f"- case #{s['case_id']} [{s['status']}, {s['category']}] {s['title']} (similarity {s['score']}{dup}; "
            f"shared terms: {', '.join(s['matched_terms'][:6])})"
            + (f" -> resolved as: {s['resolution'].replace(chr(10), ' ')}" if s["resolution"] else ""))


def _speaker(m: dict, users: dict) -> str:
    u = users.get(m["author_id"] or "", None)
    return f"{u['name']} (id={u['id']}, {u['title']})" if u else (m["author_id"] or "unknown")


def build_messages(case_id: int) -> list[dict]:
    users = _users()
    msgs = db.q("SELECT * FROM messages WHERE case_id=? ORDER BY id DESC LIMIT ?", (case_id, config.settings.history_messages))
    msgs.reverse()
    convo: list[dict] = []
    for m in msgs:
        if m["author_type"] == "agent":
            role, text = "assistant", m["content"]
        elif m["author_type"] == "user":  # the message id lets the agent cite it as evidence (record_decision)
            role, text = "user", f"[msg #{m['id']} from {_speaker(m, users)} at {m['created_at']}]\n{m['content']}"
        else:
            role, text = "user", f"[SYSTEM EVENT at {m['created_at']}] {m['content']}"
        if convo and convo[-1]["role"] == role:  # merge consecutive same-role messages (provider compatibility)
            convo[-1]["content"] += "\n\n" + text
        else:
            convo.append({"role": role, "content": text})
    if not convo or convo[0]["role"] != "user":
        convo.insert(0, {"role": "user", "content": "[SYSTEM EVENT] (earlier conversation truncated; see case file)"})
    if convo[-1]["role"] != "user":
        convo.append({"role": "user", "content": "[SYSTEM EVENT] Continue working on this case."})
    system = SYSTEM_PROMPT + "\n\n" + render_case_file(case_id)
    return [{"role": "system", "content": system}] + convo


def debug_dump(case_id: int) -> str:
    return json.dumps(build_messages(case_id), indent=1, ensure_ascii=False)
