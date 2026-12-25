"""Bug path: investigation tools, isolated fix attempts, test gating, PR, human merge, escalation."""
import json

from conftest import run

from resolver import db, workflow

FULL_FIX = [
    {"path": "collections_app/dashboard.py",
     "find": "WHERE date(p.paid_at) = ? AND p.status != 'REVERSED'{portfolio_filter}\n        \"\"\",\n        params,\n    ).fetchone()",
     "replace": "WHERE date(p.paid_at, '+5 hours', '+30 minutes') = ? AND p.status = 'SUCCESS'{portfolio_filter}\n        \"\"\",\n        params,\n    ).fetchone()"},
    {"path": "collections_app/dashboard.py",
     "find": "WHERE date(p.paid_at) = ? AND p.status != 'REVERSED'{portfolio_filter}\n        GROUP BY",
     "replace": "WHERE date(p.paid_at, '+5 hours', '+30 minutes') = ? AND p.status = 'SUCCESS'{portfolio_filter}\n        GROUP BY"},
]
REGRESSION_TEST = {"path": "tests/test_dashboard_regression.py", "content": (
    "from collections_app.dashboard import collection_summary\n\n"
    "def test_bounced_excluded_and_ist_business_day(conn):\n"
    "    conn.executemany('INSERT INTO payments VALUES (?,?,?,?,?,?)', [\n"
    "        ('P1', 'L-1', 1000, '2026-12-01T06:00:00Z', 'SUCCESS', 'UPI'),\n"
    "        ('P2', 'L-1', 900, '2026-12-01T07:00:00Z', 'BOUNCED', 'NACH'),\n"
    "        ('P3', 'L-1', 500, '2026-11-30T20:00:00Z', 'SUCCESS', 'NACH'),\n"
    "    ])\n"
    "    assert collection_summary(conn, '2026-12-01')['total_collected'] == 1500\n")}


def reproduce(ctx, date="2026-12-09"):
    ok, out = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": date})
    assert ok and json.loads(out)["status_code"] == 200


def verify(ctx, attempt, date="2026-12-09"):
    ok, out = run(ctx, "verify_fix", attempt_id=attempt, path="/dashboard/summary", params={"date": date})
    assert ok, out
    return json.loads(out)


def classify_bug(ctx):
    ok, _ = run(ctx, "set_classification", category="bug", confidence=0.8, rationale="dashboard != ledger")
    assert ok


def test_read_only_database(new_case):
    _, ctx = new_case()
    ok, out = run(ctx, "query_database", sql="SELECT status, COUNT(*) AS n FROM payments GROUP BY status")
    assert ok and "BOUNCED" in out
    ok, out = run(ctx, "query_database", sql="DELETE FROM payments")
    assert not ok and "only SELECT" in out
    ok, out = run(ctx, "query_database", sql="SELECT 1; DROP TABLE payments")
    assert not ok


def test_source_access_is_sandboxed(new_case):
    _, ctx = new_case()
    ok, out = run(ctx, "read_source_file", path="../../../resolver/config.py")
    assert not ok and "escapes" in out
    ok, out = run(ctx, "read_source_file", path="collections_app/dashboard.py")
    assert ok and "collection_summary" in out


def test_reproduce_mismatch_via_api_and_ledger(new_case):
    _, ctx = new_case()
    ok, api = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})
    dashboard_total = json.loads(api)["body"]["total_collected"]
    ok, ledger = run(ctx, "query_database", sql="SELECT SUM(settled_amount) FROM finance_ledger WHERE business_date='2026-12-09'")
    assert float(ledger.splitlines()[1]) != dashboard_total


def test_api_accepts_query_in_path_and_seed_script_is_not_in_prod(new_case):
    _, ctx = new_case()
    ok, api = run(ctx, "call_service_api", path="/dashboard/summary?date=2026-12-09")
    assert json.loads(api)["status_code"] == 200
    ok, out = run(ctx, "read_source_file", path="seed.py")
    assert not ok and "not found" in out


def test_fix_requires_bug_classification_and_protects_config(new_case):
    _, ctx = new_case()
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX)
    assert not ok and "only allowed for cases classified as 'bug'" in out
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r",
                  edits=[{"path": "config/settings.json", "find": '"end": "19:00"', "replace": '"end": "21:00"'}])
    assert not ok and "protected" in out


def test_ambiguous_find_does_not_consume_attempt(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r",
                  edits=[{"path": "collections_app/dashboard.py", "find": "p.status != 'REVERSED'", "replace": "p.status = 'SUCCESS'"}])
    assert not ok and "exactly once" in out and "no attempt was consumed" in out
    assert db.q1("SELECT COUNT(*) AS n FROM fix_attempts")["n"] == 0


def test_partial_fix_fails_tests_and_pr_is_refused(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="bounced counted", root_cause="status filter", edits=FULL_FIX[:1])
    attempt = json.loads(out)["attempt_id"]
    ok, out = run(ctx, "run_tests", attempt_id=attempt)
    res = json.loads(out)
    assert res["status"] == "failed" and "test_by_channel_sums_to_total" in res["summary"]
    ok, out = run(ctx, "open_pull_request", attempt_id=attempt, title="t", description="d")
    assert not ok and "repair request blocked" in out and "Tests for attempt #1 failed" in out


def test_full_fix_pr_merge_deploys_and_validates(new_case, users):
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=[REGRESSION_TEST])
    attempt = json.loads(out)["attempt_id"]
    ok, out = run(ctx, "run_tests", attempt_id=attempt)
    assert json.loads(out)["status"] == "passed", out
    assert json.loads(out)["regression_test"]["status"] == "proven"
    # passing tests are not enough: the outcome must be verified on this attempt before a repair request
    ok, out = run(ctx, "open_pull_request", attempt_id=attempt, title="Fix dashboard totals", description="...")
    assert not ok and "has not been verified" in out
    reproduce(ctx)
    res = verify(ctx, attempt)
    assert res["status"] == "passed" and res["mismatch_count"] == 0
    ok, out = run(ctx, "open_pull_request", attempt_id=attempt, title="Fix dashboard totals", description="...")
    assert ok, out
    body = db.q1("SELECT description FROM pull_requests")["description"]
    assert "## Evidence recorded by the platform" in body and f"verification #{res['verification_id']}" in body
    ap = db.q1("SELECT * FROM approvals WHERE case_id=? AND kind='pr_merge'", (cid,))
    # production untouched until a human merges
    ok, api = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})
    before = json.loads(api)["body"]["total_collected"]
    workflow.decide_approval(users["dev"], ap["id"], "approved", "LGTM", wake=False)
    ok, api = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})
    after = json.loads(api)["body"]["total_collected"]
    ok, ledger = run(ctx, "query_database", sql="SELECT SUM(settled_amount) FROM finance_ledger WHERE business_date='2026-12-09'")
    assert before != after and abs(after - float(ledger.splitlines()[1])) < 0.01
    assert db.q1("SELECT status FROM pull_requests")["status"] == "merged"


def test_attempt_budget_then_automatic_escalation(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    db.execute("INSERT OR REPLACE INTO faults (name, enabled) VALUES ('tests_fail', 1)")
    for i in range(3):
        ok, out = run(ctx, "propose_fix", hypothesis=f"h{i}", root_cause="r", edits=FULL_FIX)
        attempt = json.loads(out)["attempt_id"]
        ok, out = run(ctx, "run_tests", attempt_id=attempt)
        res = json.loads(out)
        assert res["status"] == "failed"
        if i < 2:
            assert "escalated" not in res and db.get_case(cid)["status"] != "escalated"
    # The last failure escalates in code, whatever the model does next.
    assert res["escalated"].startswith("TKT-") and "AUTOMATICALLY" in res["guidance"]
    assert db.get_case(cid)["status"] == "escalated"
    t = db.q1("SELECT * FROM tickets WHERE case_id=?", (cid,))
    assert t["kind"] == "bug_escalation" and "Attempt #3" in t["description"]
    assert db.q1("SELECT 1 FROM notifications WHERE recipient='role:engineer' AND case_id=?", (cid,))
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX)
    assert not ok and "maximum" in out
    # The agent's own report enriches the same ticket instead of creating a second one.
    ok, out = run(ctx, "escalate_to_engineering", summary="could not fix", severity="high",
                  evidence=["dashboard 10% above ledger"], hypotheses=["OPEN: downstream export"])
    assert ok and json.loads(out)["ticket_id"] == t["id"]
    tickets = db.q("SELECT * FROM tickets WHERE case_id=?", (cid,))
    assert len(tickets) == 1 and "dashboard 10% above ledger" in tickets[0]["description"]


def test_no_auto_escalation_when_an_attempt_passed(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="full", root_cause="r", edits=FULL_FIX,
                  new_files=[REGRESSION_TEST])
    assert json.loads(run(ctx, "run_tests", attempt_id=json.loads(out)["attempt_id"])[1])["status"] == "passed"
    db.execute("INSERT OR REPLACE INTO faults (name, enabled) VALUES ('tests_fail', 1)")
    for _ in range(2):
        ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX)
        res = json.loads(run(ctx, "run_tests", attempt_id=json.loads(out)["attempt_id"])[1])
    assert res["status"] == "failed" and "escalated" not in res
    assert not db.q("SELECT * FROM tickets WHERE case_id=?", (cid,))
