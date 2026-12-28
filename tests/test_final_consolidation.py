"""Final consolidation: repair progress from records, the recorded lines next to it, and two kinds of finding without a fault word."""
import json

import pytest
from conftest import run
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, reproduce, verify
from test_live_findings import classify_bug
from test_v05_corrections import get
from resolver import claims, db, repair_status, statements, workflow

DASHBOARD = "Dashboard collections for 2026-12-05 are higher than the ledger."
SCANNER = "The address on scanned KYC documents is read incorrectly."


@pytest.mark.parametrize("report,said", [
    (DASHBOARD, "Dashboard total above the finance ledger."),
    (DASHBOARD, "The dashboard total is above the ledger."),
    (DASHBOARD, "Totals more than the ledger on every day we compared."),
    (SCANNER, "The scanner mixes up the house number and the postcode."),
    (SCANNER, "The scanner confuses the house number with the postcode."),
])
def test_a_difference_or_a_mix_up_is_a_finding(report, said):
    assert not statements.unplaced(said, report=report)


@pytest.mark.parametrize("report,said", [
    (DASHBOARD, "The dashboard total is no longer above the ledger."),
    (DASHBOARD, "The total is now equal to the ledger."),
    (SCANNER, "The scanner no longer mixes up the house number and the postcode."),
    (SCANNER, "The scanner stopped mixing up the fields."),
])
def test_a_difference_that_is_said_to_be_over_is_still_held_back(report, said):
    assert statements.unplaced(said, report=report)


def test_a_classification_reason_that_names_the_fault_reaches_the_requester(new_case):
    cid, ctx = new_case(DASHBOARD)
    ok, _ = run(ctx, "set_classification", category="bug", confidence=0.85, rationale="Dashboard total above the finance ledger.")
    assert ok
    page = json.dumps(get(cid, "riya").json())
    assert "Dashboard total above the finance ledger." in page and "Removed by the platform" not in page


PARTIAL_FIX = [{**edit, "replace": edit["find"].replace("p.status != 'REVERSED'", "p.status = 'SUCCESS'")} for edit in FULL_FIX]
BOUNCED_TEST = {"path": "tests/test_dashboard_bounced.py", "content": (     # proves only half of the problem
    "from collections_app.dashboard import collection_summary\n\n"
    "def test_bounced_excluded(conn):\n"
    "    conn.executemany('INSERT INTO payments VALUES (?,?,?,?,?,?)', [\n"
    "        ('P1', 'L-1', 1000, '2026-12-01T06:00:00Z', 'SUCCESS', 'UPI'),\n"
    "        ('P2', 'L-1', 900, '2026-12-01T07:00:00Z', 'BOUNCED', 'NACH'),\n"
    "    ])\n"
    "    assert collection_summary(conn, '2026-12-01')['total_collected'] == 1000\n")}
# on top of the deployed repair: the day boundary is right again, but bounced payments are counted again
BACK_TO_BOUNCED = [{"path": e["path"], "find": e["replace"], "replace": e["replace"].replace("p.status = 'SUCCESS'", "p.status != 'REVERSED'")} for e in FULL_FIX]
DAY_TEST = {"path": "tests/test_dashboard_day.py", "content": (
    "from collections_app.dashboard import collection_summary\n\n"
    "def test_ist_business_day(conn):\n"
    "    conn.executemany('INSERT INTO payments VALUES (?,?,?,?,?,?)', [\n"
    "        ('P1', 'L-1', 1000, '2026-12-01T06:00:00Z', 'SUCCESS', 'UPI'),\n"
    "        ('P3', 'L-1', 500, '2026-11-30T20:00:00Z', 'SUCCESS', 'NACH'),\n"
    "    ])\n"
    "    assert collection_summary(conn, '2026-12-01')['total_collected'] == 1500\n")}


def _attempt(ctx, edits, test=REGRESSION_TEST):
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=edits, new_files=[test])
    assert ok, out
    attempt = json.loads(out)["attempt_id"]
    run(ctx, "run_tests", attempt_id=attempt)
    return attempt


def test_a_failed_outcome_check_is_named_and_not_shown_as_waiting(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    attempt = _attempt(ctx, PARTIAL_FIX, BOUNCED_TEST)   # counts successful payments only, but keeps the wrong day
    reproduce(ctx)
    assert verify(ctx, attempt)["status"] == "failed"
    detail = get(cid, "riya").json()
    assert detail["repair_status"]["stage"] == "mismatch" and detail["repair_status"]["steps"][1] == "attention"
    line = next(i for i in detail["status_items"] if i.get("part") == "repair")
    assert line == {"tone": "attention", "text": claims.OUTCOME_NOT_MET["failed"], "part": "repair"}
    assert claims.IN_PROGRESS not in json.dumps(detail["status_items"])


def test_every_line_that_only_names_the_stage_is_marked_and_results_stay_unmarked(new_case, users):
    cid, ctx = new_case()
    classify_bug(ctx)
    attempt = _attempt(ctx, FULL_FIX)
    reproduce(ctx)
    verify(ctx, attempt)
    ok, out = run(ctx, "open_pull_request", attempt_id=attempt, title="Fix dashboard totals", description="...")
    assert ok, out
    items = claims.status_items(cid)
    assert [i.get("part") for i in items if "waiting for an engineer's review" in i["text"]] == ["repair"]
    ap = db.q1("SELECT id FROM approvals WHERE case_id=? AND kind='pr_merge'", (cid,))["id"]
    workflow.decide_approval(users["dev"], ap, "approved", "LGTM", wake=False)
    items = claims.status_items(cid)
    assert [i.get("part") for i in items if i["text"] == "Repair approved by an engineer and deployed"] == ["repair"]
    assert [i.get("part") for i in items if i["text"].startswith("Live service checked after the deployment")] == [None]


def test_an_older_passing_deployment_never_counts_for_a_newer_attempt(new_case, users):
    cid, ctx = new_case()
    classify_bug(ctx)
    first = _attempt(ctx, FULL_FIX)
    reproduce(ctx)
    verify(ctx, first)
    run(ctx, "open_pull_request", attempt_id=first, title="Fix dashboard totals", description="...")
    ap = db.q1("SELECT id FROM approvals WHERE case_id=? AND kind='pr_merge'", (cid,))["id"]
    workflow.decide_approval(users["dev"], ap, "approved", "LGTM", wake=False)
    assert get(cid, "riya").json()["repair_status"]["stage"] == "checked"
    _attempt(ctx, BACK_TO_BOUNCED, DAY_TEST)     # new work after the deployment; the first repair's own test now fails
    status = get(cid, "riya").json()["repair_status"]
    assert status["attempt"] == 2 and status["stage"] == "testing"
    assert status["steps"] == ["attention", "waiting", "waiting", "waiting", "waiting"]
    assert "Live check passed" not in get(cid, "riya", "/report.md").text.split("## Recorded repair progress")[1].split("##")[0]


def test_the_projection_reads_only_records():
    s = dict(attempt_list=[dict(id=1, attempt_no=1, verified=False, test_status="passed", outcome_status=None)],
             pull_requests=[], cut_off=False, overtaken=False, escalations=[], category="bug", measured_wrong=False)
    assert repair_status.project(s).stage == "tested"
    assert repair_status.project({**s, "attempt_list": [], "category": "new_feature"}) is None


def test_no_example_text_is_removed_by_the_platform(new_case):
    """The examples are written by the setup script through the real tool layer, so every line they store has to pass
    the same reader checks. A removal on a first start would put a wrong reason on the demo screen."""
    from resolver import demo
    assert demo.seed_examples() == 3
    tables = [r["name"] for r in db.q("SELECT name FROM sqlite_master WHERE type='table'")]
    stored = json.dumps({t: [dict(r) for r in db.q(f"SELECT * FROM {t}")] for t in tables}, default=str)
    assert "Removed by the platform" not in stored
    from fastapi.testclient import TestClient
    from resolver.main import app
    seen = 0
    with TestClient(app) as c:
        for cid in (1, 2, 3):
            for user in ("riya", "arjun", "priya", "dev"):
                for suffix in ("", "/report.md"):
                    r = c.get(f"/api/cases/{cid}{suffix}", headers={"X-User-Id": user})
                    assert r.status_code in (200, 403) and "Removed by the platform" not in r.text
                    seen += r.status_code == 200
    assert seen >= 8
