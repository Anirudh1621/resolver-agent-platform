"""Regression tests for issues found in the end-of-project review: guard bypasses, races, retry storms, stale
merges, data exposure, restart recovery and the reply fact-check."""
import json
import os
import sqlite3
import threading
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from conftest import run
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, classify_bug, reproduce, verify

from resolver import config, db, knowledge, llm, sandbox, workflow
from resolver.agent import orchestrator
from resolver.agent.context import build_messages
from resolver.llm import LLMError
from resolver.llm.fake import FakeLLM, call
from resolver.main import app


def h(user):
    return {"X-User-Id": user}


def open_pr(new_case, text="The collection dashboard is showing incorrect numbers.", user="riya", edits=None,
            new_files=None):
    cid, ctx = new_case(text, user=user)
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=edits or FULL_FIX,
                  new_files=new_files if new_files is not None else [REGRESSION_TEST])
    assert ok, out
    attempt = json.loads(out)["attempt_id"]
    assert json.loads(run(ctx, "run_tests", attempt_id=attempt)[1])["status"] == "passed"
    reproduce(ctx)
    assert verify(ctx, attempt)["status"] == "passed"
    ok, out = run(ctx, "open_pull_request", attempt_id=attempt, title="Fix dashboard totals", description="d")
    assert ok, out
    return cid, ctx, db.q1("SELECT * FROM approvals WHERE case_id=? AND kind='pr_merge'", (cid,))


def wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


# ------------------------------------------------------------------ sandbox guards

@pytest.mark.parametrize("path", ["collections_app/../config/settings.json", "./config/settings.json",
                                  "config\\settings.json", "tests/../data/collections.db", "logs/../logs/app.log"])
def test_protected_folders_cannot_be_reached_through_path_tricks(new_case, path):
    _, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r",
                  new_files=[{"path": path, "content": "{}"}])
    assert not ok and "protected" in out
    assert db.q1("SELECT COUNT(*) AS n FROM fix_attempts")["n"] == 0


@pytest.mark.parametrize("path", ["../../../resolver/main.py", "/etc/passwd", "C:/Windows/win.ini", ".."])
def test_fix_paths_must_stay_inside_the_service(new_case, path):
    _, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", new_files=[{"path": path, "content": "x"}])
    assert not ok and ("inside the service" in out or "escapes" in out)


def test_ai_written_tests_cannot_read_server_secrets(new_case, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini-key-for-test")
    monkeypatch.setenv("LLM_API_KEY", "secret-llm-key-for-test")
    monkeypatch.setenv("SOME_DATABASE_PASSWORD", "hunter2")
    probe = {"path": "tests/test_env_probe.py", "content": (
        "import os\n\n"
        "def test_no_secrets_in_environment():\n"
        "    for key in ('GEMINI_API_KEY', 'LLM_API_KEY', 'SOME_DATABASE_PASSWORD'):\n"
        "        assert key not in os.environ, key\n"
        "    assert os.environ['HOME'] == os.getcwd()\n")}
    _, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=[REGRESSION_TEST, probe])
    res = json.loads(run(ctx, "run_tests", attempt_id=json.loads(out)["attempt_id"])[1])
    assert res["status"] == "passed", res


def test_hanging_test_run_is_stopped_at_the_timeout(new_case, monkeypatch):
    monkeypatch.setattr(config.settings, "test_timeout_s", 4)
    hang = {"path": "tests/test_hang.py", "content": "import time\n\ndef test_hang():\n    time.sleep(120)\n"}
    _, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=[hang])
    started = time.time()
    res = json.loads(run(ctx, "run_tests", attempt_id=json.loads(out)["attempt_id"])[1])
    assert res["status"] == "error" and "timed out" in res["summary"]
    assert time.time() - started < 30


# ------------------------------------------------------------------ merges and approvals

def test_concurrent_approvals_merge_exactly_once(new_case, users):
    cid, _, ap = open_pr(new_case)
    barrier, outcomes = threading.Barrier(2), []

    def decide():
        barrier.wait()
        try:
            workflow.decide_approval(users["dev"], ap["id"], "approved", "LGTM", wake=False)
            outcomes.append(200)
        except HTTPException as e:
            outcomes.append(e.status_code)

    threads = [threading.Thread(target=decide) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(outcomes) == [200, 409]
    assert db.q1("SELECT COUNT(*) AS n FROM audit_log WHERE action='deploy.merged'")["n"] == 1
    assert db.q1("SELECT COUNT(*) AS n FROM messages WHERE case_id=? AND content LIKE '%approved AP-%'", (cid,))["n"] == 1


def test_stale_pull_request_cannot_overwrite_a_newer_merge(new_case, users):
    # PR B was verified against the code and data as they were before A merged: its evidence no longer holds.
    _, _, ap_b = open_pr(new_case, "Dashboard totals look wrong to me as well", user="arjun")
    _, ctx_a, ap_a = open_pr(new_case)
    workflow.decide_approval(users["dev"], ap_a["id"], "approved", "fixes the totals", wake=False)
    with pytest.raises(HTTPException) as err:  # merging B would overwrite A's merge with code checked on old data
        workflow.decide_approval(users["dev"], ap_b["id"], "approved", "", wake=False)
    assert err.value.status_code == 409 and "changed" in err.value.detail
    assert db.q1("SELECT status FROM approvals WHERE id=?", (ap_b["id"],))["status"] == "pending"
    ok, api = run(ctx_a, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})
    ok, ledger = run(ctx_a, "query_database", sql="SELECT SUM(settled_amount) FROM finance_ledger WHERE business_date='2026-12-09'")
    assert abs(json.loads(api)["body"]["total_collected"] - float(ledger.splitlines()[1])) < 0.01  # A's fix still live
    workflow.decide_approval(users["dev"], ap_b["id"], "rejected", "stale: rebase on current code", wake=False)
    assert db.q1("SELECT status FROM pull_requests WHERE id=?", (int(ap_b["subject_ref"][3:]),))["status"] == "rejected"


def test_merge_with_missing_workspace_is_refused_cleanly(new_case, users):
    import shutil
    cid, _, ap = open_pr(new_case)
    shutil.rmtree(db.q1("SELECT workspace FROM fix_attempts WHERE case_id=?", (cid,))["workspace"])
    with pytest.raises(HTTPException) as err:
        workflow.decide_approval(users["dev"], ap["id"], "approved", "", wake=False)
    assert err.value.status_code == 409 and "workspace" in err.value.detail
    assert db.q1("SELECT status FROM approvals WHERE id=?", (ap["id"],))["status"] == "pending"


def test_approval_cannot_be_routed_to_a_role_that_cannot_decide_it(new_case):
    _, ctx = new_case()
    ok, out = run(ctx, "request_approval", kind="compliance_review", summary="calling window", approver_role="pm")
    assert not ok and "cannot approve" in out and "compliance" in out
    ok, out = run(ctx, "request_approval", kind="config_change", summary="template", approver_role="compliance",
                  changes=[{"setting": "whatsapp.template_name", "proposed_value": "payment_reminder_v2"}],
                  reason="v3 was rejected", impact="reminders are delivered again")
    assert ok and json.loads(out)["approver_role"] == "compliance"


def test_concurrent_conflict_resolutions_apply_once(new_case, users):
    cid, ctx = new_case("We need AI suggestions for agents", user="arjun")
    msg = db.q1("SELECT id FROM messages WHERE case_id=? AND author_type='user'", (cid,))["id"]
    did = json.loads(run(ctx, "record_decision", topic="scope", statement="all buckets", status="agreed",
                         source_user="arjun", evidence_message_id=msg)[1])["decision_id"]
    cf = json.loads(run(ctx, "flag_conflict", decision_id=did, proposed_statement="exclude 90+ DPD", raised_by="neha",
                        rationale="legal risk")[1])["conflict_id"]
    barrier, outcomes = threading.Barrier(2), []

    def resolve():
        barrier.wait()
        try:
            workflow.resolve_conflict(users["priya"], cf, "accept_new", wake=False)
            outcomes.append(200)
        except HTTPException as e:
            outcomes.append(e.status_code)

    threads = [threading.Thread(target=resolve) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(outcomes) == [200, 409]
    assert db.q1("SELECT COUNT(*) AS n FROM decisions WHERE case_id=? AND status='agreed'", (cid,))["n"] == 1


def test_closing_a_case_cancels_what_was_waiting_on_it(new_case, users):
    cid, ctx, ap = open_pr(new_case)
    run(ctx, "schedule_followup", in_hours=24, reason="verify the fix in production")
    workflow.close_case(users["priya"], cid, "handled outside the platform")
    assert db.q1("SELECT status FROM followups WHERE case_id=?", (cid,))["status"] == "cancelled"
    assert db.q1("SELECT status FROM approvals WHERE id=?", (ap["id"],))["status"] == "superseded"
    assert db.q1("SELECT status FROM pull_requests WHERE case_id=?", (cid,))["status"] == "closed"
    assert workflow.run_followups(advance_hours=48)["followups"] == 0
    with pytest.raises(HTTPException) as err:
        workflow.close_case(users["priya"], cid, "again")
    assert err.value.status_code == 409


# ------------------------------------------------------------------ LLM failures and recovery

def test_non_retryable_llm_error_is_not_retried_automatically(new_case):
    cid, _ = new_case()
    llm.set_llm(FakeLLM([LLMError("HTTP 400 from LLM provider: API key not valid", retryable=False)]))
    orchestrator.run_turn(cid)
    case = db.get_case(cid)
    assert case["pending_retry"] == 1 and case["next_retry_at"] is None
    assert any("configuration problem" in m["content"] for m in db.q("SELECT * FROM messages WHERE case_id=?", (cid,)))
    assert db.q1("SELECT 1 FROM notifications WHERE recipient='role:admin' AND case_id=?", (cid,))
    llm.set_llm(FakeLLM(["should not be called"]))
    assert workflow.run_followups(advance_hours=24)["retries"] == 0     # a day later: still not hammering the API


def test_backoff_grows_and_resets_after_success(new_case):
    cid, _ = new_case()
    llm.set_llm(FakeLLM([LLMError("503"), LLMError("503"), "Back: which date?"]))
    orchestrator.run_turn(cid)
    first = db.get_case(cid)["next_retry_at"]
    orchestrator.run_turn(cid)
    case = db.get_case(cid)
    assert case["retry_count"] == 2 and case["next_retry_at"] > first
    orchestrator.run_turn(cid)
    case = db.get_case(cid)
    assert case["retry_count"] == 0 and case["next_retry_at"] is None and not case["last_error"]


def test_restart_recovers_an_interrupted_turn(new_case):
    cid, _ = new_case()
    db.update_case(cid, busy=1, pending_retry=1)          # the process died mid-turn
    workflow.startup()                                    # next boot
    case = db.get_case(cid)
    assert case["busy"] == 0 and case["pending_retry"] == 1
    llm.set_llm(FakeLLM(["Picking up where I left off: which date?"]))
    assert workflow.run_followups()["retries"] == 1
    assert wait_for(lambda: db.q1("SELECT 1 FROM messages WHERE case_id=? AND author_type='agent'", (cid,)))


def test_input_that_arrives_as_a_turn_finishes_is_not_stranded(new_case):
    cid, _ = new_case()

    def new_input(text):  # simulates a user message landing while the model is thinking
        def step(messages):
            db.update_case(cid, pending_retry=1)
            return text
        return step

    llm.set_llm(FakeLLM([new_input("reply 1"), new_input("reply 2"), new_input("reply 3"), "reply 4"]))
    orchestrator.run_turn(cid)  # the loop handles two extra rounds itself, then hands the rest to the executor
    assert wait_for(lambda: db.q1("SELECT COUNT(*) AS n FROM messages WHERE case_id=? AND author_type='agent'",
                                  (cid,))["n"] == 4)
    assert wait_for(lambda: db.get_case(cid)["busy"] == 0)


def test_turn_has_a_wall_clock_budget(new_case, monkeypatch):
    cid, _ = new_case()
    monkeypatch.setattr(config.settings, "max_turn_seconds", -1)
    monkeypatch.setattr(config.settings, "max_continuations", 0)
    fake = FakeLLM(["So far nothing conclusive; continuing automatically."])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    row = db.q1("SELECT details FROM audit_log WHERE action='turn.step_budget_exhausted'")
    assert row and row["details"]["budget"] == "time"
    assert "time budget for this round is used up" in fake.requests[0][-1]["content"]


def test_case_leaves_new_once_the_agent_has_worked_on_it(new_case):
    cid, _ = new_case()
    llm.set_llm(FakeLLM(["Which date are you comparing?"]))
    orchestrator.run_turn(cid)
    assert db.get_case(cid)["status"] == "gathering_info"
    cid2, _ = new_case("Customers are not receiving WhatsApp messages")
    llm.set_llm(FakeLLM(["I'm checking the delivery logs now."]))
    orchestrator.run_turn(cid2)
    assert db.get_case(cid2)["status"] == "investigating"
    assert db.q1("SELECT details FROM audit_log WHERE action='case.status' AND case_id=?", (cid2,))["details"]["auto"]


def test_reply_claiming_success_after_failed_tests_is_fact_checked(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    db.execute("INSERT OR REPLACE INTO faults (name, enabled) VALUES ('tests_fail', 1)")
    fake = FakeLLM([
        [call("propose_fix", hypothesis="IST date", root_cause="UTC filter", edits=FULL_FIX)],
        lambda m: [call("run_tests", attempt_id=db.q1("SELECT id FROM fix_attempts WHERE case_id=?", (cid,))["id"])],
        "Good news: the fix passed all tests and is now live.",
        "Update: my fix attempt failed its tests, so nothing has been deployed. I'll try a different approach.",
    ])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    check = fake.requests[3][-1]["content"]
    assert "[SYSTEM CHECK]" in check and "Fix attempt #1: tests failed" in check and "Nothing was deployed" in check
    replies = [m["content"] for m in db.q("SELECT content FROM messages WHERE case_id=? AND author_type='agent'", (cid,))]
    assert replies == ["Update: my fix attempt failed its tests, so nothing has been deployed. I'll try a different approach."]
    assert db.q1("SELECT 1 FROM audit_log WHERE action='turn.reply_fact_checked' AND case_id=?", (cid,))


def test_fact_check_only_runs_after_fix_work(new_case):
    cid, _ = new_case()
    fake = FakeLLM([[call("search_knowledge", query="dashboard metric definitions")], "Which date?"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert len(fake.requests) == 2  # no extra model call for an ordinary turn


# ------------------------------------------------------------------ API: visibility, validation, demo safety

def test_knowledge_from_cases_follows_case_visibility(new_case, users):
    cid, ctx = new_case("Customers are not receiving WhatsApp messages")
    ok, out = run(ctx, "set_status", status="resolved", reason="done", resolution="Template 132001 re-approved")
    assert not ok and "only after they confirm" in out          # the requester confirms, not the agent
    ok, _ = run(ctx, "set_status", status="awaiting_validation", reason="answer delivered",
                resolution="Template 132001 re-approved")
    assert ok
    workflow.confirm_resolution(users["riya"], cid, "works now", wake=False)
    workflow.give_feedback(users["riya"], cid, "response", "incorrect", comment="mention the template id", wake=False)
    with TestClient(app) as c:
        def ids(user, q="WhatsApp template"):
            return {r["id"] for r in c.get("/api/knowledge", params={"q": q}, headers=h(user)).json()}
        assert f"CASE-{cid}" in ids("riya") and f"CASE-{cid}" in ids("priya")
        assert f"CASE-{cid}" not in ids("neha")                       # another requester's case
        assert not any(i.startswith("LESSON-") for i in ids("neha"))
        assert "BUG-117" in ids("neha")                                # organisation-wide knowledge stays visible
        assert c.get(f"/api/knowledge/CASE-{cid}", headers=h("neha")).status_code == 404
        assert c.get(f"/api/knowledge/CASE-{cid}", headers=h("riya")).status_code == 200
        listing = {r["id"] for r in c.get("/api/knowledge", headers=h("neha")).json()}
        assert f"CASE-{cid}" not in listing and "POL-COMP-7" in listing


def test_blank_and_oversized_input_is_rejected(new_case):
    cid, _ = new_case()
    with TestClient(app) as c:
        assert c.post("/api/cases", json={"text": "   \n "}, headers=h("riya")).status_code == 422
        assert c.post(f"/api/cases/{cid}/messages", json={"text": "  "}, headers=h("riya")).status_code == 422
        assert c.post(f"/api/cases/{cid}/messages", json={"text": "x" * 20_001}, headers=h("riya")).status_code == 422
        assert c.post(f"/api/cases/{cid}/messages", content="not json", headers=h("riya")).status_code == 422


def test_manual_retry_while_the_agent_is_working_is_a_no_op(new_case):
    cid, _ = new_case()
    with TestClient(app) as c:  # (app startup clears stale busy flags, so mark the case busy afterwards)
        db.update_case(cid, busy=1)
        r = c.post(f"/api/cases/{cid}/retry", headers=h("riya"))
    assert r.status_code == 200 and r.json()["queued"] is False
    assert not db.q1("SELECT 1 FROM audit_log WHERE action='turn.manual_retry'")


def test_injected_faults_switch_themselves_off(monkeypatch):
    with TestClient(app) as c:
        assert c.post("/api/admin/faults", json={"name": "llm_down", "enabled": True}, headers=h("admin")).status_code == 200
        fault = next(f for f in c.get("/api/admin/faults", headers=h("admin")).json() if f["name"] == "llm_down")
        assert fault["enabled"] and fault["expires_at"]
        db.execute("UPDATE faults SET enabled_at='2020-01-01T00:00:00Z' WHERE name='llm_down'")
        assert db.fault_enabled("llm_down") is False
        assert db.q1("SELECT 1 FROM audit_log WHERE action='fault.expired'")
        monkeypatch.setattr(config.settings, "fault_ttl_minutes", 0)   # 0 = faults never expire
        c.post("/api/admin/faults", json={"name": "llm_down", "enabled": True}, headers=h("admin"))
        db.execute("UPDATE faults SET enabled_at='2020-01-01T00:00:00Z' WHERE name='llm_down'")
        assert db.fault_enabled("llm_down") is True


def test_database_from_an_older_version_is_migrated(tmp_path, monkeypatch):
    old = tmp_path / "old"
    old.mkdir()
    with sqlite3.connect(old / "resolver.db") as c:  # the original schema, before retry and fault-expiry columns
        c.execute("CREATE TABLE cases (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT "
                  "NOT NULL, requester_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new', classification TEXT NOT "
                  "NULL DEFAULT '{}', facts TEXT NOT NULL DEFAULT '{}', open_questions TEXT NOT NULL DEFAULT '[]', "
                  "summary TEXT NOT NULL DEFAULT '', resolution TEXT NOT NULL DEFAULT '', priority TEXT NOT NULL "
                  "DEFAULT 'unknown', duplicate_of INTEGER, participants TEXT NOT NULL DEFAULT '[]', busy INTEGER NOT "
                  "NULL DEFAULT 0, pending_retry INTEGER NOT NULL DEFAULT 0, needs_human INTEGER NOT NULL DEFAULT 0, "
                  "last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
        c.execute("INSERT INTO cases (title, description, requester_id, created_at, updated_at) "
                  "VALUES ('t', 'd', 'riya', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')")
        c.execute("CREATE TABLE faults (name TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0)")
    monkeypatch.setenv("RESOLVER_DATA_DIR", str(old))
    config.reload_settings()
    workflow.startup()
    case = db.get_case(1)
    assert case["title"] == "t" and case["retry_count"] == 0 and case["next_retry_at"] is None
    assert "enabled_at" in {r["name"] for r in db.q("PRAGMA table_info(faults)")}


def test_long_conversations_keep_a_bounded_context(new_case, users):
    cid, ctx = new_case()
    run(ctx, "update_case_record", facts=[{"key": "date", "value": "2026-12-09", "source": "riya"}])
    for i in range(150):
        workflow.post_message(users["riya"], cid, f"message number {i}", wake=False)
    messages = build_messages(cid)
    assert len(messages) <= config.settings.history_messages + 2
    text = str(messages)
    assert "message number 149" in messages[-1]["content"]
    assert "message number 120" in text and "message number 119" not in text
    assert "2026-12-09" in messages[0]["content"]  # facts survive in the case file


# ------------------------------------------------------------------ outcome check before a pull request

LEDGER_SQL = "SELECT SUM(settled_amount) FROM finance_ledger WHERE business_date='2026-12-09'"


def _ledger(ctx):
    ok, out = run(ctx, "query_database", sql=LEDGER_SQL)
    return float(out.splitlines()[1])


def _preview(ctx, attempt_id):
    ok, out = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"},
                  attempt_id=attempt_id)
    assert ok, out
    return json.loads(out)


def test_fix_preview_shows_the_outcome_of_a_fix_before_merge(new_case):
    """A complete fix reproduces the ledger in the preview; production keeps serving the old code until a merge."""
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX)
    attempt = json.loads(out)["attempt_id"]
    ok, prod_before = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})
    preview = _preview(ctx, attempt)
    assert preview["status_code"] == 200 and "not deployed" in preview["ran_against"]
    assert abs(preview["body"]["total_collected"] - _ledger(ctx)) < 0.01
    ok, prod_after = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})
    before, after = json.loads(prod_before), json.loads(prod_after)
    before.pop("whole_period_comparison")  # a note for the agent, attached once per case; the answer itself is compared
    assert before == after  # nothing was deployed
    assert json.loads(prod_after)["body"]["total_collected"] != preview["body"]["total_collected"]


def test_fix_preview_exposes_a_partial_fix_that_passes_its_tests(new_case):
    """The failure mode seen in a real eval run: fixing only the status filter. Tests pass; the outcome does not."""
    cid, ctx = new_case()
    classify_bug(ctx)
    status_only = [{"path": "collections_app/dashboard.py", "find": e["find"],
                    "replace": e["find"].replace("p.status != 'REVERSED'", "p.status = 'SUCCESS'")} for e in FULL_FIX]
    ok, out = run(ctx, "propose_fix", hypothesis="bounced counted", root_cause="status filter", edits=status_only)
    attempt = json.loads(out)["attempt_id"]
    ok, out = run(ctx, "run_tests", attempt_id=attempt)
    result = json.loads(out)
    assert result["status"] == "passed" and result["regression_test"]["status"] == "missing"
    assert abs(_preview(ctx, attempt)["body"]["total_collected"] - _ledger(ctx)) > 1
    reproduce(ctx)
    res = verify(ctx, attempt)                      # the platform's own check catches it across all days
    assert res["status"] == "failed" and res["coverage"]["passes"][0]["days_ok"] == 0 and res["examples"]
    ok, out = run(ctx, "open_pull_request", attempt_id=attempt, title="t", description="d")
    assert not ok and "repair request blocked" in out


def test_fix_preview_reports_code_that_crashes(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    broken = [{"path": "collections_app/dashboard.py", "find": '    return {\n        "date": day,',
               "replace": '    raise RuntimeError("boom from the fix")\n    return {\n        "date": day,'}]
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=broken)
    attempt = json.loads(out)["attempt_id"]
    ok, out = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"}, attempt_id=attempt)
    # the agent gets the traceback from the fix's own code, so it can see what broke and where
    assert not ok and "boom from the fix" in out and "dashboard.py" in out
    ok, out = run(ctx, "call_service_api", path="/dashboard/summary", attempt_id=999)
    assert not ok and "not found" in out


def test_fix_preview_cannot_read_server_secrets(new_case, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini-key-for-test")
    cid, ctx = new_case()
    classify_bug(ctx)
    leak = [{"path": "collections_app/dashboard.py", "find": '        "date": day,',
             "replace": '        "date": __import__("os").environ.get("GEMINI_API_KEY", "none"),'}]
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=leak)
    attempt = json.loads(out)["attempt_id"]
    assert _preview(ctx, attempt)["body"]["date"] == "none"


def test_pull_request_needs_an_outcome_check_of_that_same_attempt(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    first = json.loads(run(ctx, "propose_fix", hypothesis="h1", root_cause="r", edits=FULL_FIX,
                           new_files=[REGRESSION_TEST])[1])["attempt_id"]
    second = json.loads(run(ctx, "propose_fix", hypothesis="h2", root_cause="r", edits=FULL_FIX,
                            new_files=[REGRESSION_TEST])[1])["attempt_id"]
    for a in (first, second):
        assert json.loads(run(ctx, "run_tests", attempt_id=a)[1])["status"] == "passed"
    reproduce(ctx)
    assert verify(ctx, first)["status"] == "passed"   # verifying attempt 1 says nothing about attempt 2
    ok, out = run(ctx, "open_pull_request", attempt_id=second, title="t", description="d")
    assert not ok and "attempt #2 has not been verified" in out
    ok, out = run(ctx, "open_pull_request", attempt_id=first, title="t", description="d")
    assert ok, out


def test_background_turns_can_be_awaited(new_case):
    # The test harness relies on this between tests: a turn left running would hold the next test's case-1 lock.
    cid, _ = new_case()
    def slow(_messages):
        time.sleep(0.3)
        return "Looking into it."
    llm.set_llm(FakeLLM([slow]))
    orchestrator.submit_turn(cid, "user_message")
    assert orchestrator.wait_for_background_turns(10)
    case = db.get_case(cid)
    assert not case["busy"] and not case["pending_retry"]
