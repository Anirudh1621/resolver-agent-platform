"""Platform API added for the web app: strict auth, scoping, analytics, exports, admin and the UI host."""
import pytest
from fastapi.testclient import TestClient

from resolver import config, db, workflow
from resolver.main import app

from conftest import run


def h(user):
    return {"X-User-Id": user}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def test_requests_without_a_user_are_rejected(client):
    assert client.get("/api/cases").status_code == 401
    assert client.get("/api/cases", headers=h("nobody")).status_code == 401
    assert client.get("/api/users").status_code == 200  # the sign-in screen lists personas
    assert client.get("/api/health").json()["ok"] is True


def test_metrics_and_analytics_are_scoped_to_visible_cases(client, users):
    workflow.create_case(users["riya"], "Customers are not receiving WhatsApp messages", wake=False)
    workflow.create_case(users["arjun"], "We need AI to improve agent productivity", wake=False)
    assert client.get("/api/metrics", headers=h("riya")).json()["cases"]["total"] == 1
    assert client.get("/api/metrics", headers=h("priya")).json()["cases"]["total"] == 2
    a = client.get("/api/analytics", headers=h("neha")).json()
    assert a["outcomes"]["total"] == 0 and a["series"] == []


def test_overview_and_analytics_reflect_recorded_work(client, users, new_case):
    cid, ctx = new_case()
    run(ctx, "set_classification", category="bug", confidence=0.9, rationale="API total != ledger")
    run(ctx, "set_status", status="investigating", reason="reproducing")
    db.insert("llm_calls", {"ts": db.now(), "case_id": cid, "turn_id": "t1", "model": "m", "prompt_tokens": 1000,
                            "completion_tokens": 50, "latency_ms": 900, "cost_usd": 0, "ok": 1, "error": None})
    db.audit("turn.start", {"trigger": "new_case"}, case_id=cid, turn_id="t1")
    db.audit("turn.end", {"steps": 3}, case_id=cid, turn_id="t1")
    run(ctx, "set_status", status="awaiting_validation", reason="fix merged",
        resolution="Merged PR-1; numbers match the ledger")
    workflow.confirm_resolution(users["riya"], cid, "matches finance now", wake=False)

    ov = client.get("/api/overview", headers=h("priya")).json()
    assert ov["counts"]["resolved"] == 1 and ov["outcomes"]["autonomous_rate"] == 1.0
    assert ov["health"]["llm"]["provider"] and "faults" in ov["health"]
    assert any(a["action"] == "case.status" for a in ov["activity"])

    a = client.get("/api/analytics", headers=h("priya")).json()
    assert a["bucket"] == "hour" and sum(p["created"] for p in a["series"]) == 1
    assert sum(p["resolved"] for p in a["series"]) == 1
    assert a["llm"]["prompt_tokens"] == 1000 and a["llm"]["by_case"][0]["case_id"] == cid
    assert {t["name"] for t in a["tools"]} >= {"set_classification", "set_status"}
    assert a["classification"]["accuracy"] is None  # no human labels yet: no fabricated accuracy

    detail = client.get(f"/api/cases/{cid}", headers=h("riya")).json()
    turn = next(t for t in detail["turns"] if t["turn_id"] == "t1")
    assert turn["steps"] == 3 and turn["prompt_tokens"] == 1000 and turn["status"] == "completed"


def test_case_report_and_prd_versions(client, users, new_case):
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    run(ctx, "update_prd", sections={"problem_statement": "Wrap-up takes 68 min per agent-day"}, change_note="first draft")
    run(ctx, "update_prd", sections={"target_users": "Field collection agents"}, change_note="users")
    report = client.get(f"/api/cases/{cid}/report.md", headers=h("arjun")).text
    assert report.startswith(f"# Case #{cid}") and "## Conversation" in report and "Wrap-up takes 68 min" in report
    v1 = client.get(f"/api/cases/{cid}/prd/versions/1", headers=h("arjun")).json()
    assert v1["sections"]["problem_statement"].startswith("Wrap-up") and "target_users" not in v1["sections"]
    assert client.get(f"/api/cases/{cid}/prd/versions/9", headers=h("arjun")).status_code == 404
    assert client.get(f"/api/cases/{cid}/report.md", headers=h("riya")).status_code == 403


def test_ticket_board_respects_case_visibility(client, users):
    mine = workflow.create_case(users["riya"], "Customers are not receiving WhatsApp messages", wake=False)
    other = workflow.create_case(users["arjun"], "Dialer is slow", wake=False)
    for cid in (mine, other):
        db.insert("tickets", {"case_id": cid, "kind": "config_change", "title": f"t{cid}", "description": "d",
                              "assignee_role": "engineer", "created_at": db.now(), "updated_at": db.now()})
    assert [t["case_id"] for t in client.get("/api/tickets", headers=h("riya")).json()] == [mine]
    assert len(client.get("/api/tickets", headers=h("dev")).json()) == 2


def test_admin_endpoints_are_permission_checked(client):
    assert client.get("/api/admin/system", headers=h("riya")).status_code == 403
    system = client.get("/api/admin/system", headers=h("dev")).json()
    assert system["agent"]["tools"] >= 25 and "cases" in system["tables"]
    assert "api_key" not in str(system).lower()
    roles = client.get("/api/roles", headers=h("riya")).json()
    assert {r["role"] for r in roles["roles"]} == {"requester", "pm", "engineer", "compliance", "finance", "admin"}
    assert all(t["risk"] != "production_write" for t in roles["agent_tools"])
    assert client.post("/api/admin/model", json={"model": "x"}, headers=h("dev")).status_code == 403
    assert client.post("/api/admin/model", json={"model": "gemini-x"}, headers=h("admin")).json()["model"] == "gemini-x"
    assert config.settings.llm_model == "gemini-x"
    assert db.q1("SELECT * FROM audit_log WHERE action='settings.model_changed'")


def test_audit_log_filters(client, users):
    workflow.create_case(users["riya"], "Dialer is slow", wake=False)
    client.post("/api/admin/faults", json={"name": "llm_down", "enabled": True}, headers=h("riya"))  # denied
    rows = client.get("/api/audit?action=rbac&failed_only=true", headers=h("priya")).json()
    assert rows and all(r["action"].startswith("rbac") and not r["ok"] for r in rows)
    assert client.get("/api/audit", headers=h("riya")).status_code == 403


def test_request_validation_and_headers(client):
    r = client.post("/api/cases", json={"text": ""}, headers=h("riya"))
    assert r.status_code == 422
    r = client.post("/api/approvals/1/decide", json={"decision": "maybe"}, headers=h("dev"))
    assert r.status_code == 422
    r = client.get("/api/me", headers=h("riya"))
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["X-Request-ID"]


def test_eval_results_are_parsed_with_ground_truth(client):
    data = client.get("/api/evals", headers=h("riya")).json()
    assert data["summary"]["runs"] >= 1 and data["runs"][0]["model"]
    graded = [c for run_ in data["runs"] for c in run_["cases"] if c["category_correct"] is not None]
    assert data["summary"]["classification_graded"] == len(graded)
    assert client.get("/api/evals/latest", headers=h("riya")).text.startswith("# Eval run")
    assert client.get("/api/evals/..%2F..%2Fsecrets", headers=h("riya")).status_code in (400, 404)


def test_web_ui_is_served_with_client_side_routing(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config.settings, "web_dist", tmp_path / "missing")
    assert "has not been built" in client.get("/cases/3").text
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<div id=root></div>")
    (dist / "favicon.svg").write_text("<svg/>")
    monkeypatch.setattr(config.settings, "web_dist", dist)
    assert client.get("/cases/3").text == "<div id=root></div>"
    assert client.get("/favicon.svg").text == "<svg/>"
    assert client.get("/api/does-not-exist", headers=h("riya")).status_code == 404
    assert client.get("/../secrets.txt").status_code in (200, 404)  # never escapes the dist folder
