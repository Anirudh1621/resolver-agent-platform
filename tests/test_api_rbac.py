"""HTTP API and role-based access control."""
from fastapi.testclient import TestClient

from resolver import db
from resolver.main import app


def h(user):
    return {"X-User-Id": user}


def test_rbac_end_to_end():
    with TestClient(app) as c:
        cid = c.post("/api/cases", json={"text": "Customers are not receiving WhatsApp messages"}, headers=h("riya")).json()["id"]
        # other requesters cannot see Riya's case; staff can
        assert c.get(f"/api/cases/{cid}", headers=h("neha")).status_code == 403
        assert c.get(f"/api/cases/{cid}", headers=h("priya")).status_code == 200
        assert [x["id"] for x in c.get("/api/cases", headers=h("neha")).json()] == []
        # a requester cannot loop people in; the PM can, after which the stakeholder can view and reply
        assert c.post(f"/api/cases/{cid}/participants", json={"text": "neha"}, headers=h("riya")).status_code == 403
        assert c.post(f"/api/cases/{cid}/participants", json={"text": "neha"}, headers=h("priya")).status_code == 200
        assert c.get(f"/api/cases/{cid}", headers=h("neha")).status_code == 200
        assert c.get(f"/api/cases/{cid}", headers=h("arjun")).status_code == 403
        # approvals are role-bound
        aid = db.insert("approvals", {"case_id": cid, "kind": "config_change", "requested_role": "engineer",
                                      "summary": "revert template", "created_at": db.now()})
        assert c.post(f"/api/approvals/{aid}/decide", json={"decision": "approved"}, headers=h("riya")).status_code == 403
        assert c.post(f"/api/approvals/{aid}/decide", json={"decision": "approved"}, headers=h("priya")).status_code == 403
        assert c.post(f"/api/approvals/{aid}/decide", json={"decision": "approved"}, headers=h("dev")).status_code == 200
        assert c.post(f"/api/approvals/{aid}/decide", json={"decision": "approved"}, headers=h("dev")).status_code == 409
        # admin-only operations
        assert c.post("/api/admin/faults", json={"name": "llm_down", "enabled": True}, headers=h("dev")).status_code == 403
        assert c.post("/api/admin/faults", json={"name": "llm_down", "enabled": True}, headers=h("admin")).status_code == 200
        assert db.q1("SELECT * FROM audit_log WHERE action='rbac.denied'")
        assert c.get("/api/cases/999", headers=h("admin")).status_code == 404
        assert c.get("/api/users", headers=h("nobody")).status_code == 200
        assert c.get("/api/me", headers=h("nobody")).status_code == 401
