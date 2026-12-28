"""Role-based access, endpoint by endpoint: who may read and change what.

riya owns the case; neha is another requester; priya (pm), dev (engineer), kavita (compliance) and admin are staff
with different permissions. Every mutating call gets its own fresh object so one role's action cannot change the
outcome for the next.
"""
import json

import pytest
from fastapi.testclient import TestClient

from conftest import run

from resolver import db, workflow
from resolver.agent.registry import ToolContext
from resolver.main import app

ROLES = ["riya", "neha", "priya", "dev", "kavita", "admin"]
STAFF = {"priya", "dev", "kavita", "admin"}


def h(user):
    return {"X-User-Id": user}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def make_case(users, text="The collection dashboard is showing incorrect numbers."):
    cid = workflow.create_case(users["riya"], text, wake=False)
    return cid, ToolContext(case_id=cid, turn_id="test")


def expect(code_for: dict, user: str) -> int:
    return code_for.get(user, code_for.get("*"))


def first_message(cid):
    return db.q1("SELECT id FROM messages WHERE case_id=? AND author_type='user' ORDER BY id", (cid,))["id"]


@pytest.mark.parametrize("user", ROLES)
def test_case_reads(client, users, user):
    cid, ctx = make_case(users)
    run(ctx, "update_prd", sections={"problem_statement": "p"}, change_note="v1")
    allowed = 200 if user in STAFF | {"riya"} else 403
    for path in (f"/api/cases/{cid}", f"/api/cases/{cid}/context", f"/api/cases/{cid}/report.md",
                 f"/api/cases/{cid}/prd.md", f"/api/cases/{cid}/prd/versions/1"):
        assert client.get(path, headers=h(user)).status_code == allowed, path
    listed = [c["id"] for c in client.get("/api/cases", headers=h(user)).json()]
    assert (cid in listed) == (allowed == 200)


@pytest.mark.parametrize("user", ROLES)
def test_case_actions(client, users, user):
    owner_or_staff = 200 if user in STAFF | {"riya"} else 403
    cid, _ = make_case(users)
    assert client.post(f"/api/cases/{cid}/messages", json={"text": "more detail"}, headers=h(user)).status_code == owner_or_staff
    assert client.post(f"/api/cases/{cid}/feedback", json={"target": "response", "verdict": "correct"},
                       headers=h(user)).status_code == owner_or_staff
    cid, _ = make_case(users)
    assert client.post(f"/api/cases/{cid}/participants", json={"text": "arjun"},
                       headers=h(user)).status_code == (200 if user in STAFF else 403)
    cid, _ = make_case(users)
    assert client.post(f"/api/cases/{cid}/close", json={"text": "handled by the finance team"},
                       headers=h(user)).status_code == expect({"priya": 200, "dev": 200, "admin": 200, "*": 403}, user)


@pytest.mark.parametrize("user", ROLES)
def test_ticket_conflict_and_approval_actions(client, users, user):
    cid, ctx = make_case(users)
    tid = json.loads(run(ctx, "create_tickets", kind="ops_task", tickets=[
        {"title": "t", "description": "d", "acceptance_criteria": ["a"]}])[1])["ticket_ids"][0]
    assert client.patch(f"/api/tickets/{tid}", json={"status": "in_progress"},
                        headers=h(user)).status_code == expect({"priya": 200, "dev": 200, "admin": 200, "*": 403}, user)

    did = json.loads(run(ctx, "record_decision", topic="scope", statement="all", status="agreed", source_user="riya",
                          evidence_message_id=first_message(cid))[1])["decision_id"]
    cf = json.loads(run(ctx, "flag_conflict", decision_id=did, proposed_statement="some", raised_by="neha",
                        rationale="r")[1])["conflict_id"]
    assert client.post(f"/api/conflicts/{cf}/resolve", json={"outcome": "keep_existing"},
                       headers=h(user)).status_code == expect({"priya": 200, "kavita": 200, "admin": 200, "*": 403}, user)

    ap = json.loads(run(ctx, "request_approval", kind="config_change", summary="revert template",
                        changes=[{"setting": "whatsapp.template_name", "proposed_value": "payment_reminder_v2"}],
                        reason="v3 was rejected", impact="reminders are delivered again")[1])["approval_id"]
    # config_change is assigned to engineers: compliance holds the permission but this one is not theirs
    assert client.post(f"/api/approvals/{ap}/decide", json={"decision": "approved"},
                       headers=h(user)).status_code == expect({"dev": 200, "admin": 200, "*": 403}, user)


@pytest.mark.parametrize("user", ROLES)
def test_operations_and_admin_endpoints(client, users, user):
    staff = 200 if user in STAFF else 403
    assert client.get("/api/audit", headers=h(user)).status_code == staff
    assert client.get("/api/admin/system", headers=h(user)).status_code == staff
    admin_only = 200 if user == "admin" else 403
    assert client.post("/api/admin/faults", json={"name": "tool_timeout", "enabled": False},
                       headers=h(user)).status_code == admin_only
    assert client.post("/api/admin/run-followups", headers=h(user)).status_code == admin_only
    assert client.post("/api/admin/reset-sandbox", headers=h(user)).status_code == admin_only
    # no LLM is configured in tests: admin passes the permission check and gets 409 from the provider check
    assert client.get("/api/admin/models", headers=h(user)).status_code == (409 if user == "admin" else 403)


@pytest.mark.parametrize("user", ROLES)
def test_inboxes_only_show_what_the_role_may_act_on(client, users, user):
    cid, ctx = make_case(users)
    run(ctx, "request_approval", kind="compliance_review", summary="calling window")
    did = json.loads(run(ctx, "record_decision", topic="scope", statement="all", status="agreed", source_user="riya",
                          evidence_message_id=first_message(cid))[1])["decision_id"]
    run(ctx, "flag_conflict", decision_id=did, proposed_statement="some", raised_by="neha", rationale="r")
    approvals = client.get("/api/approvals", headers=h(user)).json()
    assert bool(approvals) == (user in ("kavita", "admin"))
    conflicts = client.get("/api/conflicts", headers=h(user)).json()
    assert bool(conflicts) == (user in ("priya", "kavita", "admin"))
    overview = client.get("/api/overview", headers=h(user)).json()
    assert overview["counts"]["total"] == (1 if user in STAFF | {"riya"} else 0)
    assert db.q1("SELECT COUNT(*) AS n FROM cases")["n"] == 1
