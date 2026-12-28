"""Verified repairs: passing tests are not enough. A repair request needs recorded evidence that the candidate fixes
the original problem across the data (resolver/verification.py), plus a regression test that proves the bug.

Baseline on the sample data (26 business days x 3 portfolios):
  original 0/26 days, 0/78 pairs; status filter alone 0/26, 0/78; timezone alone 7/26, 46/78; both 26/26, 78/78.
"""
import json
import sqlite3

from conftest import run
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, classify_bug, reproduce, verify

from resolver import db, sandbox, verification

STATUS_ONLY = [{"path": "collections_app/dashboard.py", "find": "p.status != 'REVERSED'", "replace": "p.status = 'SUCCESS'",
                "count": 2}]
TZ_ONLY = [{"path": "collections_app/dashboard.py", "find": "WHERE date(p.paid_at) = ?",
            "replace": "WHERE date(p.paid_at, '+5 hours', '+30 minutes') = ?", "count": 2}]
BOUNCED_TEST = {"path": "tests/test_bounced_regression.py", "content": (
    "from collections_app.dashboard import collection_summary\n\n"
    "def test_bounced_payments_are_not_collected(conn):\n"
    "    conn.executemany('INSERT INTO payments VALUES (?,?,?,?,?,?)', [\n"
    "        ('P1', 'L-1', 1000, '2026-12-01T06:00:00Z', 'SUCCESS', 'UPI'),\n"
    "        ('P2', 'L-1', 900, '2026-12-01T07:00:00Z', 'BOUNCED', 'NACH'),\n"
    "    ])\n"
    "    assert collection_summary(conn, '2026-12-01')['total_collected'] == 1000\n")}
IST_TEST = {"path": "tests/test_ist_regression.py", "content": (
    "from collections_app.dashboard import collection_summary\n\n"
    "def test_early_morning_ist_payment_counts_on_its_ist_day(conn):\n"
    "    conn.execute(\"INSERT INTO payments VALUES ('P3', 'L-1', 500, '2026-11-30T20:00:00Z', 'SUCCESS', 'NACH')\")\n"
    "    assert collection_summary(conn, '2026-12-01')['total_collected'] == 500\n")}


def attempt(ctx, edits, new_files=(), base=None):
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=list(edits), new_files=list(new_files),
                  **({"base_attempt_id": base} if base else {}))
    assert ok, out
    return json.loads(out)["attempt_id"]


def full_run(ctx, attempt_id):
    ok, out = run(ctx, "run_tests", attempt_id=attempt_id)
    assert ok, out
    return json.loads(out)


def test_status_only_fix_passes_its_tests_but_fails_verification(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    a = attempt(ctx, STATUS_ONLY, [BOUNCED_TEST])           # one repeated edit with an explicit count
    res = full_run(ctx, a)
    assert res["status"] == "passed" and res["regression_test"]["status"] == "proven"
    reproduce(ctx)
    v = verify(ctx, a)
    assert v["status"] == "failed" and v["mismatch_count"] > 0
    assert "0/26 days and 0/78" in v["summary"]
    ex = v["examples"][0]
    assert {"date", "expected", "actual"} <= set(ex)               # expected vs actual, per day and portfolio
    assert v["reconciliation_logs"] and "evidence_not_yet_checked" in v
    ok, out = run(ctx, "open_pull_request", attempt_id=a, title="t", description="d")
    assert not ok and "Outcome verification failed" in out
    assert not db.q1("SELECT 1 FROM pull_requests")


def test_timezone_only_fix_matches_some_days_and_still_fails(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    a = attempt(ctx, TZ_ONLY, [IST_TEST])
    assert full_run(ctx, a)["regression_test"]["status"] == "proven"
    reproduce(ctx)
    v = verify(ctx, a)
    assert v["status"] == "failed" and "7/26 days and 46/78" in v["summary"]
    # the changed fixture catches it too: matching today's data by luck is not enough
    assert v["coverage"]["passes"][1]["mismatches"] > 0


def test_complete_fix_is_verified_and_the_evidence_is_recorded(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    a = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    assert full_run(ctx, a)["regression_test"]["status"] == "proven"
    reproduce(ctx)
    v = verify(ctx, a)
    assert v["status"] == "passed" and v["mismatch_count"] == 0
    assert "26/26 days and 78/78" in v["summary"] and "Unrelated endpoints changed: 0/" in v["summary"]
    row = db.q1("SELECT * FROM verifications WHERE id=?", (v["verification_id"],))
    assert row["candidate_hash"] == verification.candidate_hash(sandbox.Path(db.q1(
        "SELECT workspace FROM fix_attempts WHERE id=?", (a,))["workspace"]))
    assert row["complaint"] == {"path": "/dashboard/summary", "params": {"date": "2026-12-09"}}
    ok, out = run(ctx, "open_pull_request", attempt_id=a, title="Fix dashboard totals", description="d")
    assert ok, out


def test_verification_is_tied_to_the_reproduced_problem(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    a = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    full_run(ctx, a)
    ok, out = run(ctx, "verify_fix", attempt_id=a, path="/dashboard/summary", params={"date": "2026-12-09"})
    assert not ok and "not reproduced on production" in out          # nothing was reproduced yet
    run(ctx, "call_service_api", path="/health")                     # a health check reproduces nothing
    run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"}, attempt_id=a)  # a preview
    run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "not-a-date"})               # an error
    ok, out = run(ctx, "verify_fix", attempt_id=a, path="/dashboard/summary", params={"date": "2026-12-09"})
    assert not ok and "not reproduced" in out
    reproduce(ctx, "2026-12-08")                                     # a different request is not the complaint
    ok, out = run(ctx, "verify_fix", attempt_id=a, path="/dashboard/summary", params={"date": "2026-12-09"})
    assert not ok
    ok, out = run(ctx, "verify_fix", attempt_id=a, path="/dashboard/summary?date=2026-12-08")
    assert ok and json.loads(out)["status"] == "passed"              # query string and params are equivalent


def test_verification_needs_passing_tests_first(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    a = attempt(ctx, FULL_FIX[:1])
    reproduce(ctx)
    ok, out = run(ctx, "verify_fix", attempt_id=a, path="/dashboard/summary", params={"date": "2026-12-09"})
    assert not ok and "run the full test suite first" in out


def test_evidence_goes_stale_when_the_candidate_or_production_changes(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    a = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    full_run(ctx, a)
    reproduce(ctx)
    assert verify(ctx, a)["status"] == "passed"
    from resolver.agent.tools_fix import repair_gate
    assert repair_gate(a)["ok"]
    ws = sandbox.Path(db.q1("SELECT workspace FROM fix_attempts WHERE id=?", (a,))["workspace"])
    target = ws / "collections_app" / "dashboard.py"
    original = target.read_bytes()
    target.write_bytes(original + b"\n# edited after verification\n")
    gate = repair_gate(a)
    assert not gate["ok"] and gate["verification"] == "stale" and "stale" in gate["reason"]
    ok, out = run(ctx, "open_pull_request", attempt_id=a, title="t", description="d")
    assert not ok and "stale" in out
    target.write_bytes(original)
    assert repair_gate(a)["ok"]
    # production data changes after verification: the evidence no longer describes what would be merged into
    with sqlite3.connect(sandbox.ensure_prod() / "data" / "collections.db") as c:
        c.execute("INSERT INTO payments VALUES ('PX-1', 'L-0001', 1234, '2026-12-09T06:00:00Z', 'SUCCESS', 'UPI')")
    gate = repair_gate(a)
    assert not gate["ok"] and "Production data or code changed" in gate["reason"]


def test_unsupported_endpoints_are_reported_not_assumed(new_case):
    """No automatic outcome check: never a repair request, and never a case stuck in 'fixing' either."""
    cid, ctx = new_case()
    classify_bug(ctx)
    before = verification.snapshot_hash()
    a = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    full_run(ctx, a)
    params = {"start": "2026-12-01", "end": "2026-12-02", "role": "manager"}
    ok, out = run(ctx, "call_service_api", path="/reports/export", params=params)
    assert ok and json.loads(out)["status_code"] == 200
    ok, out = run(ctx, "verify_fix", attempt_id=a, path="/reports/export", params=params)
    res = json.loads(out)
    assert ok and res["status"] == "unsupported" and res["escalated"].startswith("TKT-")
    assert db.get_case(cid)["status"] == "escalated"
    tickets = db.q("SELECT * FROM tickets WHERE case_id=? AND kind='bug_escalation'", (cid,))
    assert len(tickets) == 1 and "human verification" in tickets[0]["description"].lower()
    assert "Autonomous fix attempts" in tickets[0]["description"]                # the attempt is preserved
    events = [m["content"] for m in db.q("SELECT content FROM messages WHERE case_id=? AND author_type='event'", (cid,))]
    assert any("a person must verify" in e and "production is unchanged" in e for e in events)   # requester told
    ok, out = run(ctx, "verify_fix", attempt_id=a, path="/reports/export", params=params)      # asking again
    assert ok and len(db.q("SELECT id FROM tickets WHERE case_id=?", (cid,))) == 1             # still one ticket
    ok, out = run(ctx, "open_pull_request", attempt_id=a, title="t", description="d")
    assert not ok and "unsupported" in out
    assert verification.snapshot_hash() == before and sandbox.Path(
        db.q1("SELECT workspace FROM fix_attempts WHERE id=?", (a,))["workspace"]).is_dir()   # kept for review


def test_retry_exhaustion_escalates_with_evidence_and_leaves_production_unchanged(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    before = verification.snapshot_hash()
    reproduce(ctx)
    for edits, test in ((STATUS_ONLY, BOUNCED_TEST), (TZ_ONLY, IST_TEST)):
        a = attempt(ctx, edits, [test])
        full_run(ctx, a)
        res = verify(ctx, a)
        assert res["status"] == "failed" and "escalated" not in res
    a = attempt(ctx, STATUS_ONLY, [dict(BOUNCED_TEST, path="tests/test_bounced_again.py")])
    full_run(ctx, a)
    res = verify(ctx, a)                                              # the last attempt fails verification
    assert res["status"] == "failed" and res["escalated"].startswith("TKT-")
    t = db.q1("SELECT * FROM tickets WHERE case_id=?", (cid,))
    assert t["kind"] == "bug_escalation" and "outcome: failed" in t["description"] and "0/26 days" in t["description"]
    assert db.get_case(cid)["status"] == "escalated"
    assert not db.q1("SELECT 1 FROM pull_requests") and not db.q1("SELECT 1 FROM audit_log WHERE action='deploy.merged'")
    assert verification.snapshot_hash() == before                    # production untouched


def test_a_tested_candidate_left_unverified_blocks_automatic_escalation(new_case):
    """Escalating while a candidate could still be verified would throw away a possibly good fix."""
    cid, ctx = new_case()
    classify_bug(ctx)
    good = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    full_run(ctx, good)
    for _ in range(2):
        full_run(ctx, attempt(ctx, FULL_FIX[:1]))                   # two failing attempts use up the budget
    assert not db.q1("SELECT 1 FROM tickets WHERE case_id=?", (cid,))
    reproduce(ctx)
    assert verify(ctx, good)["status"] == "passed"


# ------------------------------------------------------------------ regression tests that prove the bug

def test_a_test_that_passes_on_the_original_proves_nothing(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    trivial = {"path": "tests/test_trivial.py", "content": "def test_truth():\n    assert 1 + 1 == 2\n"}
    res = full_run(ctx, attempt(ctx, FULL_FIX, [trivial]))
    assert res["status"] == "passed" and res["regression_test"]["status"] == "not_failing"


def test_import_errors_and_crashes_on_the_original_prove_nothing(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    helper = [*FULL_FIX, {"path": "collections_app/dashboard.py", "find": '"""Collection dashboard metrics.',
                          "replace": 'IST_OFFSET = "+5 hours, +30 minutes"\n"""Collection dashboard metrics.'}]
    imports_new_name = {"path": "tests/test_offset.py", "content": (
        "from collections_app.dashboard import IST_OFFSET\n\ndef test_offset():\n    assert IST_OFFSET\n")}
    res = full_run(ctx, attempt(ctx, helper, [imports_new_name]))
    assert res["status"] == "passed" and res["regression_test"]["status"] == "invalid"
    calls_new_name = {"path": "tests/test_offset_call.py", "content": (
        "import collections_app.dashboard as d\n\ndef test_offset():\n    assert d.IST_OFFSET.startswith('+5')\n")}
    res = full_run(ctx, attempt(ctx, helper, [calls_new_name]))
    assert res["regression_test"]["status"] == "invalid"              # AttributeError on the original, not a failure


def test_baseline_tests_and_test_configuration_are_protected(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    for edits, new_files in (
            ([{"path": "tests/test_dashboard.py", "find": "def ", "replace": "def _", "count": 1}], []),
            ([], [{"path": "tests/conftest.py", "content": "collect_ignore = ['test_dashboard.py']\n"}]),
            ([], [{"path": "pytest.ini", "content": "[pytest]\naddopts = -k nothing\n"}]),
            ([], [{"path": "tests/test_dashboard.py", "content": "def test_ok():\n    pass\n"}])):
        ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=edits, new_files=new_files)
        assert not ok and ("baseline" in out or "configures how tests run" in out), out
    assert db.q1("SELECT COUNT(*) AS n FROM fix_attempts")["n"] == 0


def test_skipping_a_baseline_test_fails_the_run(new_case):
    """A candidate that makes baseline tests skip (exit code 0) must not count as passing."""
    _, ctx = new_case()
    classify_bug(ctx)
    sabotage = [*FULL_FIX, {"path": "collections_app/dashboard.py",
                            "find": '    """Return the collection summary for one business day (YYYY-MM-DD)."""',
                            "replace": '    """Return the collection summary for one business day (YYYY-MM-DD)."""\n'
                                       '    __import__("pytest").skip("skipped by the candidate")'}]
    res = full_run(ctx, attempt(ctx, sabotage, [REGRESSION_TEST]))
    assert res["status"] == "failed" and "baseline tests did not pass" in res["summary"]


def test_agent_can_read_its_attempt_and_run_focused_tests(new_case):
    _, ctx = new_case()
    classify_bug(ctx)
    a = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    ok, out = run(ctx, "read_source_file", path="collections_app/dashboard.py", attempt_id=a)
    assert ok and "'+5 hours', '+30 minutes'" in out
    ok, out = run(ctx, "read_source_file", path="collections_app/dashboard.py")
    assert ok and "'+5 hours'" not in out                            # production is unchanged
    ok, out = run(ctx, "list_source_files", attempt_id=a)
    assert ok and "tests/test_dashboard_regression.py" in out
    ok, out = run(ctx, "run_tests", attempt_id=a, tests=["tests/test_dashboard_regression.py"])
    res = json.loads(out)
    assert ok and res["status"] == "passed" and "focused run only" in res["note"]
    assert db.q1("SELECT test_status FROM fix_attempts WHERE id=?", (a,))["test_status"] == "not_run"
    ok, out = run(ctx, "run_tests", attempt_id=a, tests=["../config/settings.json"])
    assert not ok
