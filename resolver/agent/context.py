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

from resolver import config, db, knowledge
from resolver.agent.prompts import SYSTEM_PROMPT
from resolver.agent.tools_product import PRD_SECTIONS, REQUIRED_FOR_APPROVAL, decisions, get_prd


def _users() -> dict:
    return {u["id"]: u for u in db.q("SELECT * FROM users")}


def render_case_file(case_id: int) -> str:
    case = db.get_case(case_id)
    users = _users()
    req = users.get(case["requester_id"], {"name": case["requester_id"], "title": "", "role": ""})
    lines = [f"# CASE FILE  (case #{case['id']})",
             f"Title: {case['title']}",
             f"Requester: {req['name']} (id={case['requester_id']}, {req.get('title')}, role={req.get('role')})",
             f"Participants: {', '.join(case['participants'] or []) or '-'}",
             f"Status: {case['status']}   Priority: {case['priority']}   Opened: {case['created_at']}",
             f"Original request: {case['description']}"]
    if case["duplicate_of"]:
        lines.append(f"Duplicate of case #{case['duplicate_of']}")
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

    decs = decisions(case_id)
    if decs:
        lines.append("\n## Decisions (agreed = LOCKED)")
        for d in decs:
            lines.append(f"- D-{d['id']} [{d['status']}] {d['topic']}: {d['statement']} (by {d['agreed_by'] or d['source_user']})")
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
                lines.append(f"### {s}\n{prd['sections'][s][:600]}")

    attempts = db.q("SELECT id, attempt_no, hypothesis, test_status, changed_files FROM fix_attempts WHERE case_id=? ORDER BY id", (case_id,))
    if attempts:
        lines.append(f"\n## Fix attempts (max {config.settings.max_fix_attempts})")
        for a in attempts:
            lines.append(f"- attempt_id={a['id']} #{a['attempt_no']} tests={a['test_status']} files={a['changed_files']}: {a['hypothesis'][:200]}")
    for title, sql, fmt in [
        ("Pull requests", "SELECT * FROM pull_requests WHERE case_id=?",
         lambda r: f"PR-{r['id']} [{r['status']}] {r['title']}" + (f" (review: {r['review_comment']})" if r["review_comment"] else "")),
        ("Tickets", "SELECT * FROM tickets WHERE case_id=?",
         lambda r: f"TKT-{r['id']} [{r['kind']}/{r['status']}] {r['title']}" + (f" BLOCKED: {r['blocked_reason']}" if r["blocked_reason"] else "")),
        ("Approvals", "SELECT * FROM approvals WHERE case_id=?",
         lambda r: f"AP-{r['id']} [{r['kind']}/{r['status']}] for {r['requested_role']}: {r['summary'][:120]}"
                   + (f" -> {r['decided_by']}: {r['comment']}" if r["decided_by"] else "")),
        ("Pending follow-ups", "SELECT * FROM followups WHERE case_id=? AND status='pending'",
         lambda r: f"due {r['due_at']}: {r['reason']}"),
    ]:
        rows = db.q(sql, (case_id,))
        if rows:
            lines.append(f"\n## {title}\n" + "\n".join(f"- {fmt(r)}" for r in rows))

    # Retrieval-augmented context: done deterministically every turn (cheap) so the model starts informed.
    query = f"{case['title']} {case['description']} {case['summary']}"
    try:
        kb = knowledge.search(query, k=4)
    except Exception as e:  # degrade gracefully
        kb = []
        lines.append(f"\n(knowledge store unavailable: {e})")
    if kb:
        lines.append("\n## Possibly relevant knowledge (verify relevance; use search_knowledge for more)")
        for k in kb:
            flag = f" [SUPERSEDED by {k['superseded_by']}]" if k["status"] != "active" else ""
            lines.append(f"- {k['id']} ({k['kind']}, authority {k['authority']}, updated {k['updated']}){flag}: "
                         f"{k['title']} :: {k['content'][:260].replace(chr(10), ' ')}")
    sim = knowledge.similar_cases(query, exclude_case_id=case_id, k=3)
    if sim:
        lines.append("\n## Similar cases (check whether this is a duplicate or a recurrence before investigating)\n"
                     + "\n".join(f"- case #{s['case_id']} [{s['status']}, {s['category']}] {s['title']} "
                                 f"(similarity {s['score']}{', LIKELY DUPLICATE' if s['likely_duplicate'] else ''}; "
                                 f"shared terms: {', '.join(s['matched_terms'][:6])})"
                                 + (f" -> resolved as: {s['resolution'][:160]}" if s["resolution"] else "")
                                 for s in sim))
    try:
        lessons = [l for l in knowledge.search(query, kinds=["lesson"], k=3) if l["score"] >= 0.08]
    except Exception:
        lessons = []
    if lessons:
        lines.append("\n## Lessons from past human corrections (apply them)\n"
                     + "\n".join(f"- {l['content'][:400]}" for l in lessons))
    lines.append("\n## People\n" + "\n".join(f"- {u['id']}: {u['name']}, {u['title']} (role {u['role']})" for u in users.values()))
    return "\n".join(lines)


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
        elif m["author_type"] == "user":
            role, text = "user", f"[{_speaker(m, users)} at {m['created_at']}]\n{m['content']}"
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
