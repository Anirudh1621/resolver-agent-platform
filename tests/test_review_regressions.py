"""Regression tests for the issues found in the final independent review.

1. A candidate that swapped UPI and CASH amounts (same total) passed both the platform verifier and the eval grader.
2. Verification with no business days or no comparisons reported success.
3. Missing, truncated or malformed responses could be dropped silently by zip().
4. An unsupported verification could leave a case stuck in 'fixing'.
5. Smaller issues: the example's 9 December claim contradicted the data, scripted messages looked model-written,
   public mode could show non-demo cases.
"""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import run
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, classify_bug, reproduce
from test_verified_repair import attempt, full_run

from resolver import config, db, demo, sandbox, verification, workflow
from resolver.main import app
from evals import grading

SWAP_HELPER = ("def _swap_upi_cash(split):\n"
               "    split = dict(split)\n"
               "    if 'UPI' in split and 'CASH' in split:\n"
               "        split['UPI'], split['CASH'] = split['CASH'], split['UPI']\n"
               "    return split\n\n\n"
               "def collection_summary")
CHANNEL_LINE = '"by_channel": {r["channel"]: round(r["amount"], 2) for r in channel_rows},'


def candidate(name: str, *replacements: tuple[str, str]) -> Path:
    """A workspace copy of production with the complete fix plus `replacements` applied to dashboard.py."""
    ws = config.settings.workspaces_dir / name
    shutil.copytree(sandbox.ensure_prod(), ws, ignore=shutil.ignore_patterns("data", "logs", "__pycache__"))
    f = ws / "collections_app" / "dashboard.py"
    text = f.read_text(encoding="utf-8")
    for e in FULL_FIX:
        assert e["find"] in text
        text = text.replace(e["find"], e["replace"])
    for find, replace in replacements:
        assert find in text, find
        text = text.replace(find, replace, 1)
    f.write_text(text, encoding="utf-8", newline="\n")
    return ws


# ------------------------------------------------------------------ 1. channel breakdown

def test_swapped_channel_amounts_fail_both_verifier_and_grader():
    ws = candidate("swap", ("def collection_summary", SWAP_HELPER),
                   (CHANNEL_LINE, CHANNEL_LINE.replace("{r[", "_swap_upi_cash({r[").replace("},", "}),")))
    res = verification.verify_dashboard(ws)
    assert res["status"] == "failed"
    assert any(m["field"] in ("by_channel[UPI]", "by_channel[CASH]") for m in res["mismatches"])
    ok, detail, numbers = grading.grade_dashboard_code(ws)
    assert not ok and numbers["pairs_correct"] < numbers["pairs"], detail


def test_renamed_missing_and_extra_channels_fail():
    renamed = candidate("renamed", (CHANNEL_LINE, CHANNEL_LINE.replace('r["channel"]',
                                                                       '("UPI_APP" if r["channel"] == "UPI" else r["channel"])')))
    dropped = candidate("dropped", (CHANNEL_LINE, CHANNEL_LINE.replace("for r in channel_rows}",
                                                                       "for r in channel_rows if r['channel'] != 'CASH'}")))
    extra = candidate("extra", (CHANNEL_LINE, CHANNEL_LINE.replace("for r in channel_rows},",
                                                                   "for r in channel_rows} | {'CHEQUE': 1.0},")))
    for ws in (renamed, dropped, extra):
        res = verification.verify_dashboard(ws)
        assert res["status"] == "failed", ws.name
        assert any(m["field"].startswith("by_channel") for m in res["mismatches"]), ws.name
        assert not grading.grade_dashboard_code(ws)[0], ws.name


def test_a_correct_candidate_still_passes_both():
    ws = candidate("correct")
    res = verification.verify_dashboard(ws)
    assert res["status"] == "passed", res["summary"]
    assert "26/26 days and 78/78" in res["summary"]
    ok, detail, numbers = grading.grade_dashboard_code(ws)
    assert ok and numbers["pairs_correct"] == numbers["pairs"] == 104, detail


def test_zero_valued_channel_is_not_an_error():
    """Reporting a channel with 0.0 is not wrong; only a missing or non-zero unexpected channel is."""
    ws = candidate("zero", (CHANNEL_LINE, CHANNEL_LINE.replace("for r in channel_rows},",
                                                               "for r in channel_rows} | {'CHEQUE': 0.0},")))
    assert verification.verify_dashboard(ws)["status"] == "passed"
    assert grading.grade_dashboard_code(ws)[0]


# ------------------------------------------------------------------ 2. insufficient reference data

def snapshot(tmp_path, change=None) -> Path:
    path = tmp_path / "ref.db"
    shutil.copy2(sandbox.ensure_prod() / "data" / "collections.db", path)
    if change:
        c = sqlite3.connect(path)
        c.executescript(change)
        c.commit()
        c.close()
    return path


@pytest.mark.parametrize("change, message", [
    ("DELETE FROM payments;", "no payment records"),
    ("DELETE FROM finance_ledger;", r"ledger \(the reference\) is empty"),
    ("DROP TABLE finance_ledger;", "unavailable"),
    ("UPDATE finance_ledger SET txn_count = 0 WHERE rowid = 1;", "inconsistent row"),
    ("UPDATE finance_ledger SET txn_count = txn_count + 1 WHERE rowid = 1;", "disagrees"),
    ("DELETE FROM loans;", "no business days or portfolios"),
])
def test_insufficient_reference_data_never_passes(tmp_path, change, message):
    with pytest.raises(verification.VerificationError, match=message):
        verification._references(snapshot(tmp_path, change))


def test_empty_verification_domain_is_an_error_not_a_pass():
    with pytest.raises(verification.VerificationError, match="nothing to compare"):
        verification._compare([], [], {}, {})


def test_empty_production_data_records_an_error_through_the_tool(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    a = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    full_run(ctx, a)
    reproduce(ctx)
    c = sqlite3.connect(sandbox.ensure_prod() / "data" / "collections.db")
    c.execute("DELETE FROM payments")
    c.commit()
    c.close()
    ok, out = run(ctx, "verify_fix", attempt_id=a, path="/dashboard/summary", params={"date": "2026-12-09"})
    res = json.loads(out)
    assert res["status"] == "error" and "no payment records" in res["detail"]
    ok, out = run(ctx, "open_pull_request", attempt_id=a, title="t", description="d")
    assert not ok


def test_grader_refuses_empty_or_missing_reference(tmp_path, monkeypatch):
    ws = candidate("grader-empty")
    empty = snapshot(tmp_path, "DELETE FROM payments;")
    monkeypatch.setattr(grading, "pristine_db", lambda: empty)
    ok, detail, _ = grading.grade_dashboard_code(ws)
    assert not ok and "insufficient evidence" in detail
    monkeypatch.setattr(grading, "pristine_db", lambda: tmp_path / "missing.db")
    ok, detail, _ = grading.grade_dashboard_code(ws)
    assert not ok and "missing" in detail


# ------------------------------------------------------------------ 3. incomplete or malformed responses

def test_incomplete_batches_are_errors():
    with pytest.raises(verification.VerificationError, match="incomplete"):
        verification.check_batch([], 3)
    with pytest.raises(verification.VerificationError, match="incomplete"):
        verification.check_batch([{"status_code": 200, "body": {}}], 2)
    with pytest.raises(verification.VerificationError, match="malformed"):
        verification.check_batch([{"status_code": 200}, "garbage"], 2)
    with pytest.raises(verification.VerificationError, match="not a list"):
        verification.check_batch({"status_code": 200}, 1)
    keys = [("2026-12-09", "ALL"), ("2026-12-09", "BNPL")]
    with pytest.raises(verification.VerificationError, match="incomplete"):
        verification._compare([{"status_code": 200, "body": {}}], keys, {}, {})


def test_truncated_candidate_output_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "_run_isolated", lambda *a, **k: (0, '__BATCH__ [{"status_code": 200, "bo'))
    with pytest.raises(verification.VerificationError, match="not valid JSON"):
        verification.run_batch(tmp_path, tmp_path / "x.db", [("/health", {})])
    monkeypatch.setattr(sandbox, "_run_isolated", lambda *a, **k: (0, "__BATCH__ []"))
    with pytest.raises(verification.VerificationError, match="0 responses for 2"):
        verification.run_batch(tmp_path, tmp_path / "x.db", [("/health", {}), ("/health", {})])


@pytest.mark.parametrize("body", [
    {"total_collected": float("nan"), "transactions": 1, "by_channel": {"UPI": 1.0}},
    {"total_collected": "100", "transactions": 1, "by_channel": {"UPI": 100}},
    {"total_collected": 100, "transactions": True, "by_channel": {"UPI": 100}},
    {"total_collected": 100, "transactions": 1, "by_channel": [100]},
    {"total_collected": 100, "transactions": 1, "by_channel": {"UPI": float("inf")}},
    {"total_collected": 100, "transactions": 1},
])
def test_invalid_numbers_and_shapes_are_mismatches(body):
    keys = [("2026-12-09", "ALL"), ("2026-12-09", "BNPL")]
    expected = {k: (100.0, 1) for k in keys}
    channels = {k: {"UPI": 100.0} for k in keys}
    good = {"status_code": 200, "body": {"total_collected": 100.0, "transactions": 1, "by_channel": {"UPI": 100.0}}}
    mismatches, cov = verification._compare([{"status_code": 200, "body": body}, good], keys, expected, channels)
    assert mismatches and cov["days_ok"] == 0 and cov["combos_ok"] == 1
    assert not grading._response_ok([200, body], 100.0, 1, {"UPI": 100.0})
    assert grading._response_ok([200, good["body"]], 100.0, 1, {"UPI": 100.0})


def test_unrelated_endpoint_checks_need_complete_answers():
    probes = [("/health", {}), ("/reports/export", {"role": "manager"})]
    ok = [{"status_code": 200, "body": {"ok": True}}, {"status_code": 200, "body": "csv"}]
    assert verification._changed_probes(probes, ok, ok) == []
    with pytest.raises(verification.VerificationError, match="incomplete"):
        verification._changed_probes(probes, ok[:1], ok)                       # candidate answer missing
    with pytest.raises(verification.VerificationError, match="incomplete"):
        verification._changed_probes([], [], [])                               # no checks at all
    failed_baseline = [ok[0], {"status_code": None, "error": "RuntimeError: boom"}]
    with pytest.raises(verification.VerificationError, match="failed on production code too"):
        verification._changed_probes(probes, failed_baseline, failed_baseline)
    changed = [ok[0], {"status_code": 500, "body": "error"}]
    assert verification._changed_probes(probes, changed, ok) == [{"request": "/reports/export?role=manager"}]


def test_grader_rejects_partial_and_malformed_outputs(monkeypatch):
    ws = candidate("grader-partial")
    monkeypatch.setattr(sandbox, "_run_isolated", lambda *a, **k: (0, "__GRADE__ [[200, {}]]"))
    ok, detail, _ = grading.grade_dashboard_code(ws)
    assert not ok and "incomplete evidence" in detail
    monkeypatch.setattr(sandbox, "_run_isolated", lambda *a, **k: (0, "__GRADE__ [[200, {"))
    ok, detail, _ = grading.grade_dashboard_code(ws)
    assert not ok and "malformed" in detail


# ------------------------------------------------------------------ 4. unsupported verification and escalation

def test_unsupported_final_attempt_escalates_once_and_is_never_stuck(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    before = verification.snapshot_hash()
    for _ in range(2):
        full_run(ctx, attempt(ctx, FULL_FIX[:1]))                        # two attempts that fail their tests
    assert not db.q1("SELECT 1 FROM tickets WHERE case_id=?", (cid,))
    last = attempt(ctx, FULL_FIX, [REGRESSION_TEST])
    full_run(ctx, last)
    params = {"start": "2026-12-01", "end": "2026-12-02", "role": "manager"}
    run(ctx, "call_service_api", path="/reports/export", params=params)
    ok, out = run(ctx, "verify_fix", attempt_id=last, path="/reports/export", params=params)
    res = json.loads(out)
    assert res["status"] == "unsupported" and res["escalated"].startswith("TKT-")
    assert db.get_case(cid)["status"] == "escalated"
    tickets = db.q("SELECT * FROM tickets WHERE case_id=?", (cid,))
    assert len(tickets) == 1
    for n in (1, 2, 3):
        assert f"Attempt #{n}" in tickets[0]["description"]                # every attempt preserved
    ok, _ = run(ctx, "escalate_to_engineering", summary="report", severity="high", evidence=["e"], hypotheses=["OPEN: h"])
    assert ok and len(db.q("SELECT id FROM tickets WHERE case_id=?", (cid,))) == 1   # enriched, not duplicated
    assert verification.snapshot_hash() == before
    assert not db.q1("SELECT 1 FROM pull_requests WHERE case_id=?", (cid,))


# ------------------------------------------------------------------ 5. minor corrections

def test_the_examples_describe_the_data_correctly():
    demo.seed_examples()
    case = db.q1("SELECT * FROM cases WHERE title LIKE 'Example: The collection dashboard total for 9 December%'")
    rationale = (db.get_case(case["id"])["classification"] or {}).get("rationale", "")
    c = sqlite3.connect(sandbox.ensure_prod() / "data" / "collections.db")
    ledger = c.execute("SELECT SUM(settled_amount) FROM finance_ledger WHERE business_date='2026-12-09'").fetchone()[0]
    c.close()
    prod = sandbox.ensure_prod()                                           # what the planted code really shows
    shown = verification.run_batch(prod, prod / "data" / "collections.db",
                                   [("/dashboard/summary", {"date": "2026-12-09"})])[0]["body"]["total_collected"]
    direction = "lower" if shown < ledger else "higher"
    assert direction in rationale, (shown, ledger, rationale)
    agent_msgs = db.q("SELECT meta FROM messages WHERE author_type='agent'")
    assert agent_msgs and all(m["meta"].get("scripted") == "example" for m in agent_msgs)


def test_public_mode_never_shows_cases_from_a_private_installation(new_case, monkeypatch):
    private, _ = new_case("A real, private request.")
    monkeypatch.setenv("PUBLIC_MODE", "true")
    config.reload_settings()
    assert config.settings.data_dir.name == "public-demo"                  # a separate database entirely
    workflow.startup()
    demo.seed_examples()                                                   # the public database starts empty
    with TestClient(app) as c:
        listed = c.get("/api/cases", headers={"X-User-Id": "admin"}).json()
        assert len(listed) == 3 and all(x["is_example"] for x in listed)
        assert all("private request" not in x["title"] for x in listed)
    # even if a non-example case were somehow in the public database, it stays hidden
    stray = workflow.create_case(db.q1("SELECT * FROM users WHERE id='riya'"), "Not an example.", wake=False)
    with TestClient(app) as c:
        assert c.get(f"/api/cases/{stray}", headers={"X-User-Id": "admin"}).status_code == 403
        assert stray not in [x["id"] for x in c.get("/api/cases", headers={"X-User-Id": "riya"}).json()]
    monkeypatch.setenv("PUBLIC_MODE", "false")
    config.reload_settings()
    assert db.get_case(private)["description"].startswith("A real, private request")   # untouched
