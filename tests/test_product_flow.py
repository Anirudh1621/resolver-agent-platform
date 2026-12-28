"""PRD path: versioning, locked decisions, conflicts, approvals, ticket gating; feedback -> lessons."""
import pytest
from conftest import run
from fastapi import HTTPException

from resolver import db, knowledge, workflow
from resolver.agent.context import render_case_file

SECTIONS = {
    "problem_statement": "Agents spend ~25% of logged-in time on manual wrap-up notes [msg #{msg}].",
    "target_users": "Early and mid bucket calling agents (12).",
    "goals_and_success_metrics": "Wrap-up time per connected call -40% (suggested target).",
    "proposed_solution": "AI-drafted call summaries that agents confirm.",
    "acceptance_criteria": "- Draft appears within 5s of call end\n- Agent can edit before saving",
}


def first_message(cid):
    return db.q1("SELECT id FROM messages WHERE case_id=? AND author_type='user' ORDER BY id", (cid,))["id"]


def sections(cid):
    return {k: v.replace("{msg}", str(first_message(cid))) for k, v in SECTIONS.items()}


def test_prd_versioning_conflicts_and_approval(new_case, users):
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    msg = first_message(cid)
    ok, out = run(ctx, "update_prd", sections={"problem_statement": "x"}, change_note="start")
    assert ok
    ok, out = run(ctx, "request_approval", kind="prd", summary="please approve")
    assert not ok and "missing required sections" in out
    ok, out = run(ctx, "update_prd", sections=sections(cid), change_note="filled")
    assert ok and "unsourced" not in out

    workflow.post_message(users["arjun"], cid, "Yes, I confirm: include all DPD buckets.", wake=False)
    msg = db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=? AND author_type='user'", (cid,))["id"]
    ok, out = run(ctx, "record_decision", topic="scope dpd buckets", statement="Include all DPD buckets",
                  status="agreed", source_user="arjun", evidence_message_id=msg)
    assert ok
    ok, out = run(ctx, "record_decision", topic="scope_dpd_buckets", statement="Exclude 90+ DPD",
                  status="agreed", source_user="neha")
    assert not ok and "locked" in out.lower() and "flag_conflict" in out
    d = db.q1("SELECT * FROM decisions WHERE case_id=?", (cid,))
    assert d["statement"] == "Include all DPD buckets"  # not silently overwritten

    ok, out = run(ctx, "flag_conflict", decision_id=d["id"], proposed_statement="Exclude 90+ DPD",
                  raised_by="neha", rationale="90+ DPD go to legal")
    assert ok
    ok, out = run(ctx, "request_approval", kind="prd", summary="approve")
    assert not ok and "conflicts are open" in out

    conflict = db.q1("SELECT * FROM conflicts WHERE case_id=?", (cid,))
    with pytest.raises(HTTPException):
        workflow.resolve_conflict(users["riya"], conflict["id"], "accept_new", wake=False)  # requester can't arbitrate
    workflow.resolve_conflict(users["priya"], conflict["id"], "accept_new", comment="legal owns 90+", wake=False)
    rows = {r["status"]: r for r in db.q("SELECT * FROM decisions WHERE case_id=?", (cid,))}
    assert rows["superseded"]["statement"] == "Include all DPD buckets"
    assert rows["agreed"]["statement"] == "Exclude 90+ DPD" and rows["agreed"]["agreed_by"] == "priya"

    ok, out = run(ctx, "create_tickets", kind="engineering",
                  tickets=[{"title": "t", "description": "d", "acceptance_criteria": ["a"]}])
    assert not ok and "valid, current PRD approval" in out
    ok, out = run(ctx, "request_approval", kind="prd", summary="approve v3")
    assert ok
    ap = db.q1("SELECT * FROM approvals WHERE case_id=? AND kind='prd'", (cid,))
    with pytest.raises(HTTPException):
        workflow.decide_approval(users["dev"], ap["id"], "approved", wake=False)  # wrong role
    workflow.decide_approval(users["priya"], ap["id"], "approved", "ship it", wake=False)
    assert db.q1("SELECT status FROM prds WHERE case_id=?", (cid,))["status"] == "approved"
    ok, out = run(ctx, "create_tickets", kind="engineering", tickets=[
        {"title": "Summary service", "description": "d", "acceptance_criteria": ["a"]},
        {"title": "Agent UI", "description": "d", "acceptance_criteria": ["b"], "depends_on": [0]}])
    assert ok
    t2 = db.q1("SELECT * FROM tickets WHERE title='Agent UI'")
    assert t2["depends_on"] == [db.q1("SELECT id FROM tickets WHERE title='Summary service'")["id"]]

    # An approved PRD is locked: cosmetic edits are refused (they used to trigger re-approval loops).
    ok, out = run(ctx, "update_prd", sections={"edge_cases": "calls < 10s"}, change_note="tidy up")
    assert not ok and "APPROVED and locked" in out and "create_tickets" in out
    assert db.q1("SELECT status FROM prds WHERE case_id=?", (cid,))["status"] == "approved"
    # A real scope change can reopen it, with a stated reason, and then needs re-approval.
    ok, out = run(ctx, "update_prd", sections={"edge_cases": "calls < 10s"}, change_note="edge cases",
                  reopen=True, reopen_reason="Arjun asked to exclude calls under 10 seconds")
    assert ok and "re-approval" in out
    assert db.q1("SELECT status FROM prds WHERE case_id=?", (cid,))["status"] == "draft"
    versions = db.q("SELECT version FROM prd_versions WHERE case_id=?", (cid,))
    assert len(versions) >= 5  # every change is a version


def test_facts_memory_keeps_history(new_case):
    cid, ctx = new_case()
    run(ctx, "update_case_record", facts=[{"key": "Affected date", "value": "2026-12-09", "source": "riya"}])
    run(ctx, "update_case_record", facts=[{"key": "affected_date", "value": "2026-12-10", "source": "riya"}])
    facts = db.get_case(cid)["facts"]
    assert facts["affected_date"]["value"] == "2026-12-10"
    assert facts["affected_date"]["previous"][0]["value"] == "2026-12-09"
    assert "affected_date: 2026-12-10" in render_case_file(cid)


def test_reclassification_is_recorded(new_case):
    cid, ctx = new_case("Agents cannot call customers after 7 PM. Please fix this.")
    run(ctx, "set_classification", category="bug", confidence=0.5, rationale="user says fix")
    run(ctx, "set_classification", category="config_or_operational", confidence=0.9, rationale="COMP-7 policy")
    cls = db.get_case(cid)["classification"]
    assert [h["category"] for h in cls["history"]] == ["bug", "config_or_operational"]
    assert db.q1("SELECT * FROM audit_log WHERE action='case.reclassified'")


def test_human_correction_becomes_lesson_for_future_cases(new_case, users):
    cid, ctx = new_case("Customers are not receiving WhatsApp messages")
    run(ctx, "set_classification", category="bug", confidence=0.7, rationale="messages failing")
    workflow.give_feedback(users["dev"], cid, "classification", "incorrect", "config_or_operational",
                           "132001 means the template is not approved: config, not code", wake=False)
    cls = db.get_case(cid)["classification"]
    assert cls["category"] == "config_or_operational" and cls["history"][-1]["by"] == "dev"
    lessons = knowledge.search("WhatsApp messages not delivered", kinds=["lesson"])
    assert lessons and "132001" in lessons[0]["content"]
    cid2, _ = new_case("WhatsApp reminders are not reaching customers since Friday")
    assert "Lessons from past human corrections" in render_case_file(cid2)


def test_duplicate_detection_and_linking(new_case):
    cid1, _ = new_case("The collection dashboard is showing incorrect numbers.")
    cid2, ctx2 = new_case("Dashboard collection numbers are incorrect vs finance", user="neha")
    sims = knowledge.similar_cases("Dashboard collection numbers are incorrect", exclude_case_id=cid2)
    assert sims and sims[0]["case_id"] == cid1
    ok, _ = run(ctx2, "mark_duplicate", original_case_id=cid1, rationale="same dashboard mismatch")
    assert ok
    assert db.get_case(cid2)["status"] == "duplicate" and db.get_case(cid2)["duplicate_of"] == cid1
    # linking never shares another requester's case: staff decide that explicitly
    assert "neha" not in db.get_case(cid1)["participants"]
    assert db.q1("SELECT 1 FROM notifications WHERE recipient='role:pm' AND case_id=?", (cid1,))


def test_resolution_guard_and_knowledge_capture(new_case, users):
    cid, ctx = new_case()
    run(ctx, "create_tickets", kind="config_change", tickets=[{"title": "revert", "description": "d", "acceptance_criteria": ["x"]}])
    ok, out = run(ctx, "set_status", status="resolved", reason="done", resolution="fixed")
    assert not ok and "TKT-" in out
    db.execute("UPDATE tickets SET status='done'")
    ok, out = run(ctx, "set_status", status="resolved", reason="done", resolution="Template reverted to v2")
    assert not ok and "only after they confirm" in out
    run(ctx, "set_status", status="awaiting_validation", reason="delivered", resolution="Template reverted to v2")
    ok, out = run(ctx, "set_status", status="resolved", reason="done", resolution="Template reverted to v2")
    assert not ok and "has not confirmed" in out
    early = first_message(cid)          # a message from before delivery is not a confirmation
    ok, out = run(ctx, "set_status", status="resolved", reason="done", resolution="r", confirmation_message_id=early)
    assert not ok and "sent after" in out
    workflow.post_message(users["riya"], cid, "Yes, the numbers match now. Thanks!", wake=False)
    msg = db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=? AND author_type='user'", (cid,))["id"]
    ok, out = run(ctx, "set_status", status="resolved", reason="confirmed", resolution="Template reverted to v2",
                  confirmation_message_id=msg)
    assert ok, out
    assert db.get_case(cid)["confirmed_by"] == "riya"
    assert db.q1("SELECT * FROM knowledge WHERE id=?", (f"CASE-{cid}",))


def test_knowledge_flags_outdated_policy():
    res = knowledge.search("calling hours window for recovery calls", kinds=["policy"])
    ids = [r["id"] for r in res]
    assert ids[0] == "POL-COMP-7"
    old = next(r for r in res if r["id"] == "POL-OLD-CALL-2021")
    assert old["status"] == "superseded" and old["superseded_by"] == "POL-COMP-7"


def test_requester_in_conversation_gets_a_reply_not_a_notification(new_case, users):
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    ok, out = run(ctx, "notify_stakeholder", recipient="arjun", message="What are the bottlenecks?")
    assert not ok and "reply" in out
    # Other people can still be brought in.
    # Other people can be brought in, but sharing a requester's case with another requester is a staff action.
    ok, out = run(ctx, "notify_stakeholder", recipient="neha", message="Please share the ops view.")
    assert not ok and "cannot see this case" in out and "neha" not in db.get_case(cid)["participants"]
    workflow.add_participant(users["priya"], cid, "neha")
    ok, out = run(ctx, "notify_stakeholder", recipient="neha", message="Please share the ops view.")
    assert ok and "neha" in db.get_case(cid)["participants"]
    # Once someone else spoke last, pinging the requester (e.g. after a merge) is allowed again.
    workflow.post_message(users["neha"], cid, "Wrap-up is the main pain point.", wake=False)
    ok, out = run(ctx, "notify_stakeholder", recipient="arjun", message="Neha replied on your case.")
    assert ok
