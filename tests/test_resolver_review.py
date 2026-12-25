"""Offline review cases for Resolver. Place in tests/ beside test_verified_repair.py.
Run python -m pytest -q tests/test_resolver_review.py on a disposable checkout.
All state comes from the project's temporary pytest fixtures. No LLM is used.
"""
import json
import sqlite3

from conftest import run
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, classify_bug
from test_verified_repair import attempt, full_run

from resolver import config, db, sandbox, verification


def assert_unverified(ws):
    try:
        result = verification.verify_dashboard(ws)
    except verification.VerificationError:
        return
    assert result["status"] in ("error", "failed", "unsupported"), result["summary"]


def test_empty_reference_cannot_verify_a_repair(tmp_path):
    """There must be at least one business day to prove that totals reconcile."""
    prod = sandbox.ensure_prod()
    assert tmp_path.resolve() in prod.resolve().parents  # only change the pytest copy
    with sqlite3.connect(prod / "data" / "collections.db") as conn:
        conn.execute("DELETE FROM finance_ledger")
        conn.execute("DELETE FROM payments")
    ws = sandbox.create_workspace(1, 1)
    assert_unverified(ws)


def test_missing_batch_responses_cannot_verify_a_repair(monkeypatch):
    """Simulate a worker returning an empty result list for a nonempty batch."""
    ws = sandbox.create_workspace(1, 1)
    monkeypatch.setattr(verification, "run_batch", lambda *args, **kwargs: [])
    assert_unverified(ws)


def test_last_unsupported_attempt_gets_one_engineering_ticket(new_case, monkeypatch):
    """Exercise the last-attempt branch without incurring three rounds of pytest."""
    monkeypatch.setattr(config.settings, "max_fix_attempts", 1)
    cid, ctx = new_case("The report export totals look wrong.")
    classify_bug(ctx)
    # Reuse the project's known candidate to reach the unsupported verification path.
    aid = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    result = full_run(ctx, aid)
    assert result["status"] == "passed" and result["regression_test"]["status"] == "proven"
    params = {"start": "2026-12-01", "end": "2026-12-02", "role": "manager"}
    ok, raw = run(ctx, "call_service_api", path="/reports/export", params=params)
    assert ok and json.loads(raw)["status_code"] == 200
    ok, raw = run(ctx, "verify_fix", attempt_id=aid, path="/reports/export", params=params)
    assert ok and json.loads(raw)["status"] == "unsupported"
    assert not db.q1("SELECT id FROM pull_requests WHERE case_id=?", (cid,))
    tickets = db.q("SELECT id FROM tickets WHERE case_id=? AND kind='bug_escalation'", (cid,))
    assert (db.get_case(cid)["status"], len(tickets)) == ("escalated", 1)


def test_correct_totals_with_swapped_channel_labels_are_rejected(new_case):
    """A correct sum does not mean each payment channel is accurate."""
    from pathlib import Path
    from evals.grading import grade_dashboard_code

    _, ctx = new_case()
    classify_bug(ctx)
    swap = {
        "path": "collections_app/dashboard.py",
        "find": "p.channel AS channel",
        "replace": "CASE p.channel WHEN 'UPI' THEN 'CASH' WHEN 'CASH' THEN 'UPI' ELSE p.channel END AS channel",
    }
    aid = attempt(ctx, [*FULL_FIX, swap], [REGRESSION_TEST])
    ws = Path(db.q1("SELECT workspace FROM fix_attempts WHERE id=?", (aid,))["workspace"])
    verdict = verification.verify_dashboard(ws)
    graded, detail, _ = grade_dashboard_code(ws)
    assert (verdict["status"], graded) == ("failed", False), (verdict["summary"], detail)


def test_correct_candidate_passes_both_independent_checks(new_case):
    """Positive control. A working repair must remain eligible."""
    from pathlib import Path
    from evals.grading import grade_dashboard_code

    _, ctx = new_case()
    classify_bug(ctx)
    aid = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    ws = Path(db.q1("SELECT workspace FROM fix_attempts WHERE id=?", (aid,))["workspace"])
    verdict = verification.verify_dashboard(ws)
    graded, detail, counts = grade_dashboard_code(ws)
    assert verdict["status"] == "passed", verdict["summary"]
    assert graded and counts["pairs"] > 0 and counts["pairs_correct"] == counts["pairs"], detail
