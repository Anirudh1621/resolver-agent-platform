"""Approvals bound to what was reviewed, compliance authority, evidence for decisions and numbers, the requester's
confirmation, and two small validation/permission fixes."""
import json
import threading

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from conftest import run

from resolver import auth, db, workflow
from resolver.main import app

SECTIONS = {
    "problem_statement": "Agents spend ~25% of logged-in time on wrap-up notes [msg #{msg}].",
    "target_users": "Early bucket calling agents.",
    "goals_and_success_metrics": "Wrap-up time per call -40% (suggested target).",
    "proposed_solution": "AI-drafted call summaries that agents confirm.",
    "acceptance_criteria": "- Draft appears within 5s of call end",
}
TICKETS = [{"title": "Summary service", "description": "d", "acceptance_criteria": ["a"]}]


def h(user):
    return {"X-User-Id": user}


def last_message(cid, author=None):
    sql = "SELECT MAX(id) AS id FROM messages WHERE case_id=? AND author_type='user'"
    args = (cid,)
    if author:
        sql, args = sql + " AND author_id=?", (cid, author)
    return db.q1(sql, args)["id"]


def prd_case(new_case):
    """A PRD case with a complete, sourced PRD and one agreed decision."""
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    msg = last_message(cid)
    ok, out = run(ctx, "update_prd", sections={k: v.replace("{msg}", str(msg)) for k, v in SECTIONS.items()},
                  change_note="draft")
    assert ok and "unsourced" not in out, out
    workflow.post_message(auth.get_user("arjun"), cid, "Confirmed: it covers all DPD buckets.", wake=False)
    ok, out = run(ctx, "record_decision", topic="scope", statement="All DPD buckets", status="agreed",
                  source_user="arjun", evidence_message_id=last_message(cid))
    assert ok and json.loads(out)["status"] == "agreed", out
    return cid, ctx, json.loads(out)["decision_id"]


def request_prd(ctx):
    ok, out = run(ctx, "request_approval", kind="prd", summary="please approve")
    assert ok, out
    return json.loads(out)["approval_id"]


# ------------------------------------------------------------------ approvals and tickets

def test_conflict_raised_after_the_approval_request_blocks_approval(new_case, users):
    cid, ctx, did = prd_case(new_case)
    ap = request_prd(ctx)
    ok, _ = run(ctx, "flag_conflict", decision_id=did, proposed_statement="Exclude 90+ DPD", raised_by="neha",
                rationale="90+ DPD belongs to legal")
    assert ok
    with TestClient(app) as c:  # the UI shows why Approve is disabled
        row = next(a for a in c.get("/api/approvals", headers=h("priya")).json() if a["id"] == ap)
        assert any("must be resolved first" in b for b in row["blockers"])
    with pytest.raises(HTTPException) as err:
        workflow.decide_approval(users["priya"], ap, "approved", "ok", wake=False)
    assert err.value.status_code == 409 and "CF-" in err.value.detail
    assert db.q1("SELECT status FROM approvals WHERE id=?", (ap,))["status"] == "pending"
    # rejecting is always possible and kept in history
    workflow.decide_approval(users["priya"], ap, "rejected", "resolve the scope conflict first", wake=False)
    assert db.q1("SELECT status, comment FROM approvals WHERE id=?", (ap,))["status"] == "rejected"


def test_concurrent_approve_and_reject_decide_once(new_case, users):
    cid, ctx, _ = prd_case(new_case)
    ap = request_prd(ctx)
    barrier, outcomes = threading.Barrier(2), []

    def decide(decision):
        barrier.wait()
        try:
            workflow.decide_approval(users["priya"], ap, decision, decision, wake=False)
            outcomes.append(decision)
        except HTTPException as e:
            outcomes.append(e.status_code)

    threads = [threading.Thread(target=decide, args=(d,)) for d in ("approved", "rejected")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(map(str, outcomes))[0] == "409" and len(outcomes) == 2
    final = db.q1("SELECT status FROM approvals WHERE id=?", (ap,))["status"]
    assert final in outcomes and db.q1("SELECT status FROM prds WHERE case_id=?", (cid,))["status"] == (
        "approved" if final == "approved" else "draft")


def test_material_change_after_approval_invalidates_it_until_reapproved(new_case, users):
    cid, ctx, _ = prd_case(new_case)
    ap = request_prd(ctx)
    workflow.decide_approval(users["priya"], ap, "approved", "ship it", wake=False)
    workflow.post_message(users["arjun"], cid, "I confirm: summaries must be in English and Hindi.", wake=False)
    ok, out = run(ctx, "record_decision", topic="languages", statement="English and Hindi", status="agreed",
                  source_user="arjun", evidence_message_id=last_message(cid, "arjun"))
    assert ok
    row = db.q1("SELECT * FROM approvals WHERE id=?", (ap,))
    assert row["status"] == "approved" and row["invalidated_at"] and "D-" in row["invalidated_reason"]  # history kept
    assert db.q1("SELECT status FROM prds WHERE case_id=?", (cid,))["status"] == "draft"
    ok, out = run(ctx, "create_tickets", kind="engineering", tickets=TICKETS)
    assert not ok and "valid, current PRD approval" in out
    with TestClient(app) as c:
        state = c.get(f"/api/cases/{cid}", headers=h("priya")).json()["prd_approval"]
        assert state["valid"] is False and state["reason"]
    ap2 = request_prd(ctx)                                             # successful re-approval
    workflow.decide_approval(users["priya"], ap2, "approved", "re-approved", wake=False)
    ok, out = run(ctx, "create_tickets", kind="engineering", tickets=TICKETS)
    assert ok, out


def test_an_approval_from_an_older_database_counts_until_the_content_changes(new_case, users):
    """Databases from before fingerprints have approvals without one: kept valid, but the next change ends them."""
    cid, ctx, _ = prd_case(new_case)
    ap = request_prd(ctx)
    workflow.decide_approval(users["priya"], ap, "approved", "ship it", wake=False)
    db.execute("UPDATE approvals SET subject_hash=NULL WHERE id=?", (ap,))        # what a migrated row looks like
    from resolver.agent.tools_product import prd_approval_state
    assert prd_approval_state(cid)["valid"]
    workflow.post_message(users["arjun"], cid, "I confirm: summaries must be in English and Hindi.", wake=False)
    ok, _ = run(ctx, "record_decision", topic="languages", statement="English and Hindi", status="agreed",
                source_user="arjun", evidence_message_id=last_message(cid, "arjun"))
    assert ok
    assert not prd_approval_state(cid)["valid"]
    assert db.q1("SELECT invalidated_at FROM approvals WHERE id=?", (ap,))["invalidated_at"]


def test_pending_request_for_old_content_is_superseded(new_case, users):
    cid, ctx, _ = prd_case(new_case)
    ap = request_prd(ctx)
    workflow.post_message(users["arjun"], cid, "Agreed: English and Hindi.", wake=False)
    run(ctx, "record_decision", topic="languages", statement="English and Hindi", status="agreed",
        source_user="arjun", evidence_message_id=last_message(cid, "arjun"))
    assert db.q1("SELECT status FROM approvals WHERE id=?", (ap,))["status"] == "superseded"
    with pytest.raises(HTTPException) as err:
        workflow.decide_approval(users["priya"], ap, "approved", "", wake=False)
    assert err.value.status_code == 409


def test_conflict_after_approval_blocks_tickets(new_case, users):
    cid, ctx, did = prd_case(new_case)
    workflow.decide_approval(users["priya"], request_prd(ctx), "approved", "", wake=False)
    run(ctx, "flag_conflict", decision_id=did, proposed_statement="Exclude 90+ DPD", raised_by="neha", rationale="r")
    ok, out = run(ctx, "create_tickets", kind="engineering", tickets=TICKETS)
    assert not ok and "CF-" in out


def test_prd_numbers_need_a_source(new_case):
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    sections = dict(SECTIONS, problem_statement="Agents spend 25% of their time on notes.",
                    goals_and_success_metrics="Reduce wrap-up from 130s to 78s per call.")
    ok, out = run(ctx, "update_prd", sections=sections, change_note="draft")
    res = json.loads(out)
    assert ok and len(res["unsourced_numbers"]) == 2
    prd = db.q1("SELECT sections FROM prds WHERE case_id=?", (cid,))["sections"]
    assert prd["problem_statement"].endswith("(unverified: no source cited)")
    ok, out = run(ctx, "request_approval", kind="prd", summary="approve")
    assert not ok and "unverified" in out
    # a citation must point at something real: a message in this case, measured data, or a knowledge item
    ok, out = run(ctx, "update_prd", sections={"problem_statement": "Agents spend 25% of their time [msg #99999]."},
                  change_note="cite")
    assert json.loads(out)["unsourced_numbers"]
    ok, out = run(ctx, "update_prd", sections={"problem_statement": "Agents spend 25% of their time [data]."},
                  change_note="cite")
    assert json.loads(out)["unsourced_numbers"]                       # no measurement was made in this case
    run(ctx, "query_database", sql="SELECT COUNT(*) FROM payments")
    ok, out = run(ctx, "update_prd", sections={
        "problem_statement": "Agents spend 25% of their time [data].",
        "goals_and_success_metrics": "Reduce wrap-up time to 78s per call (target TBD with ops)."}, change_note="cite")
    assert ok and "unsourced" not in out


def test_agreed_decisions_need_the_stakeholders_own_message(new_case, users):
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    ok, out = run(ctx, "record_decision", topic="scope", statement="All buckets", status="agreed", source_user="arjun")
    assert not ok and "evidence_message_id" in out
    workflow.add_participant(users["priya"], cid, "neha")
    workflow.post_message(users["neha"], cid, "Exclude 90+ DPD please.", wake=False)
    ok, out = run(ctx, "record_decision", topic="scope", statement="All buckets", status="agreed", source_user="arjun",
                  evidence_message_id=last_message(cid, "neha"))   # someone else's message is not arjun's agreement
    assert not ok and "not a message from arjun" in out
    ok, out = run(ctx, "record_decision", topic="scope", statement="All buckets", status="proposed", source_user="arjun")
    assert ok and json.loads(out)["status"] == "proposed"           # proposals need no evidence


# ------------------------------------------------------------------ compliance has the final say

def test_compliance_conflicts_are_decided_by_compliance(new_case, users):
    cid, ctx = new_case("Let agents call recovery customers until 9 PM.", user="arjun")
    ok, out = run(ctx, "record_decision", topic="calling_window", statement="Calls until 21:00", status="agreed",
                  source_user="arjun", evidence_message_id=last_message(cid))
    did = json.loads(out)["decision_id"]
    ok, out = run(ctx, "flag_conflict", decision_id=did, proposed_statement="Calls end at 19:00", raised_by="kavita",
                  rationale="calling hours policy", policy_refs=["POL-COMP-7"])
    assert ok, out
    cf = json.loads(out)["conflict_id"]
    assert db.q1("SELECT domain FROM conflicts WHERE id=?", (cf,))["domain"] == "compliance"
    with pytest.raises(HTTPException) as err:                         # the PM cannot overrule compliance
        workflow.resolve_conflict(users["priya"], cf, "keep_existing", wake=False)
    assert err.value.status_code == 403
    with TestClient(app) as c:
        row = next(x for x in c.get("/api/conflicts", headers=h("priya")).json() if x["id"] == cf)
        assert row["arbiter"] == "compliance" and row["can_resolve"] is False
    workflow.resolve_conflict(users["kavita"], cf, "accept_new", comment="COMP-7 applies", wake=False)
    agreed = db.q1("SELECT * FROM decisions WHERE case_id=? AND status='agreed'", (cid,))
    assert agreed["statement"] == "Calls end at 19:00" and agreed["domain"] == "compliance"


def test_compliance_controlled_settings_route_to_compliance(new_case):
    _, ctx = new_case("Extend the dialer calling window.", user="arjun")
    ok, out = run(ctx, "request_approval", kind="config_change", summary="extend window",
                  config_keys=["dialer.calling_window.end"])
    assert not ok and "POL-COMP-7" in out and "compliance_review" in out
    ok, out = run(ctx, "request_approval", kind="compliance_review", summary="extend window", approver_role="pm",
                  config_keys=["dialer.calling_window.end"])
    assert not ok and "approver must be compliance" in out
    ok, out = run(ctx, "request_approval", kind="compliance_review", summary="extend window",
                  config_keys=["dialer.calling_window.end"])
    assert ok and json.loads(out)["approver_role"] == "compliance"
    ok, out = run(ctx, "request_approval", kind="config_change", summary="new template", config_keys=["whatsapp.template_name"],
                  changes=[{"setting": "whatsapp.template_name", "proposed_value": "payment_reminder_v2"}],
                  reason="v3 was rejected by the provider", impact="reminders are delivered again")
    assert ok and json.loads(out)["approver_role"] == "engineer"     # unrelated settings are unaffected


def test_compliance_authority_comes_from_policy_metadata():
    from resolver.agent.tools_product import compliance_policies
    policies = compliance_policies()
    assert "dialer.calling_window" in policies["POL-COMP-7"]
    assert all(pid.startswith("POL-") for pid in policies)          # docs and past bugs never grant authority


# ------------------------------------------------------------------ confirmation, closure and reopening

def delivered_case(new_case):
    cid, ctx = new_case()
    run(ctx, "set_status", status="awaiting_validation", reason="answer delivered", resolution="Template re-approved")
    return cid, ctx


def test_requester_confirms_and_can_reopen(new_case, users):
    cid, _ = delivered_case(new_case)
    with TestClient(app) as c:
        assert c.post(f"/api/cases/{cid}/confirm", json={}, headers=h("neha")).status_code == 403
        assert c.post(f"/api/cases/{cid}/confirm", json={}, headers=h("priya")).status_code == 403  # not theirs
        assert c.post(f"/api/cases/{cid}/confirm", json={"text": "works"}, headers=h("riya")).status_code == 200
        case = db.get_case(cid)
        assert case["status"] == "resolved" and case["confirmed_by"] == "riya"
        assert c.post(f"/api/cases/{cid}/confirm", json={}, headers=h("riya")).status_code == 409
        r = c.post(f"/api/cases/{cid}/reopen", json={"text": "It broke again this morning."}, headers=h("riya"))
        assert r.status_code == 200 and db.get_case(cid)["status"] == "reopened"
        assert db.get_case(cid)["confirmed_at"] is None
        assert c.post(f"/api/cases/{cid}/reopen", json={"text": "again"}, headers=h("riya")).status_code == 409
    last = db.q1("SELECT * FROM messages WHERE case_id=? AND author_type='user' ORDER BY id DESC", (cid,))
    assert last["content"] == "It broke again this morning." and last["author_id"] == "riya"


def test_agent_cannot_resolve_a_requesters_case_on_its_own(new_case, users):
    cid, ctx = new_case()
    ok, out = run(ctx, "set_status", status="resolved", reason="fixed", resolution="r")
    assert not ok and "only after they confirm" in out
    run(ctx, "set_status", status="awaiting_validation", reason="delivered", resolution="r")
    run(ctx, "set_status", status="investigating", reason="looking again")
    workflow.post_message(users["riya"], cid, "thanks", wake=False)
    ok, out = run(ctx, "set_status", status="resolved", reason="r", resolution="r",
                  confirmation_message_id=last_message(cid))
    assert not ok                                                       # the case is no longer awaiting validation
    # staff-raised cases are owned by staff: no requester confirmation needed
    cid2, ctx2 = new_case("Dashboard totals differ from the ledger", user="priya")
    ok, out = run(ctx2, "set_status", status="resolved", reason="r", resolution="verified by finance")
    assert ok, out


def test_closing_needs_an_authorised_documented_reason(new_case, users):
    cid, _ = new_case()
    with TestClient(app) as c:
        assert c.post(f"/api/cases/{cid}/close", json={"text": ""}, headers=h("priya")).status_code == 400
        assert c.post(f"/api/cases/{cid}/close", json={"text": "done"}, headers=h("riya")).status_code == 403
        assert c.post(f"/api/cases/{cid}/close", json={"text": "handled by finance directly"},
                      headers=h("priya")).status_code == 200
    assert db.q1("SELECT 1 FROM notifications WHERE recipient='riya' AND message LIKE '%handled by finance%'")


# ------------------------------------------------------------------ validation and permissions

def test_booleans_are_not_accepted_as_ids(new_case):
    _, ctx = new_case()
    for tool, args in (("run_tests", {"attempt_id": True}), ("verify_fix", {"attempt_id": False, "path": "/x"}),
                       ("schedule_followup", {"in_hours": True, "reason": "r"})):
        ok, out = run(ctx, tool, **args)
        assert not ok and "must be" in out, (tool, out)


def test_only_fault_managers_can_list_faults():
    with TestClient(app) as c:
        for user, code in (("riya", 403), ("priya", 403), ("dev", 403), ("admin", 200)):
            assert c.get("/api/admin/faults", headers=h(user)).status_code == code, user
