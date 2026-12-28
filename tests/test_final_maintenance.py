"""Final maintenance: figures shown as today's only with a current, passed live check of the same repair; strict mode also
covers a complaint that nobody has classified yet."""
import json

import pytest
from conftest import run
from test_bug_resolution import FULL_FIX, reproduce, verify
from test_final_consolidation import BACK_TO_BOUNCED, DAY_TEST, PARTIAL_FIX, BOUNCED_TEST, _attempt
from test_live_findings import classify_bug
from test_reader_statements import answer
from test_v05_corrections import get
from resolver import claims, config, db, workflow

LIVE = "Live service checked after the deployment"


def _deployed(new_case, users):
    cid, ctx = new_case()
    classify_bug(ctx)
    attempt = _attempt(ctx, FULL_FIX)
    reproduce(ctx)
    verify(ctx, attempt)
    ok, out = run(ctx, "open_pull_request", attempt_id=attempt, title="Fix dashboard totals", description="...")
    assert ok, out
    ap = db.q1("SELECT id FROM approvals WHERE case_id=? AND kind='pr_merge'", (cid,))["id"]
    workflow.decide_approval(users["dev"], ap, "approved", "LGTM", wake=False)
    return cid, ctx


def _figures(items):
    return [i for i in items if " before, " in i["text"]]


def _everywhere(cid):
    """The status lines, the case page and the exported report, as one text."""
    return json.dumps(claims.status_items(cid)) + json.dumps(get(cid, "riya").json()) + get(cid, "riya", "/report.md").text


def test_a_current_passed_deployment_shows_its_figures_as_today(new_case, users):
    cid, _ = _deployed(new_case, users)
    items = claims.status_items(cid)
    assert get(cid, "riya").json()["repair_status"]["stage"] == "checked"
    assert any(i["text"].startswith(LIVE) for i in items)
    figures = _figures(items)
    assert figures and all(f["tone"] == "done" and f["text"].endswith(" now") for f in figures), figures


def test_a_reopened_case_shows_the_earlier_result_as_history_only(new_case, users):
    cid, _ = _deployed(new_case, users)
    workflow.reopen_case(users["riya"], cid, "The total is wrong again today.", wake=False)
    assert get(cid, "riya").json()["repair_status"]["stage"] == "outdated"
    items = claims.status_items(cid)
    assert not any(i["text"].startswith(LIVE) for i in items)
    assert any(i["text"].startswith("Earlier result, no longer current") for i in items)
    figures = _figures(items)
    assert figures and all(f["tone"] != "done" and "no longer current" in f["text"] for f in figures), figures
    text = _everywhere(cid)
    assert " now\"" not in text and " now\n" not in text and LIVE not in text


def test_a_new_attempt_does_not_inherit_the_earlier_success(new_case, users):
    cid, ctx = _deployed(new_case, users)
    _attempt(ctx, BACK_TO_BOUNCED, DAY_TEST)
    items = claims.status_items(cid)
    assert not any(i["text"].startswith(LIVE) for i in items)
    assert all(f["tone"] != "done" and not f["text"].endswith(" now") for f in _figures(items))


@pytest.mark.parametrize("live", [{"status": "failed"}, {"status": "error"}, {"status": "pending"}, {"status": "running"},
                                  {"status": "unavailable"}, {}])
def test_no_passed_live_check_means_no_figures_of_today(new_case, users, live):
    cid, _ = _deployed(new_case, users)
    db.execute("UPDATE pull_requests SET live_check=? WHERE case_id=? AND status='merged'", (json.dumps(live), cid))
    items = claims.status_items(cid)
    assert not any(i["text"].startswith(LIVE) for i in items)
    figures = _figures(items)
    assert figures and all(f["tone"] != "done" and not f["text"].endswith(" now") for f in figures), figures
    assert ("once the live check passes" in figures[0]["text"]) == (live.get("status") in ("pending", "running"))


def test_a_deployment_cut_off_after_a_passed_check_is_not_today(new_case, users, monkeypatch):
    from resolver import delivery
    cid, _ = _deployed(new_case, users)
    monkeypatch.setattr(delivery, "unfinished", lambda case_id: {"pr": 0})
    items = claims.status_items(cid)
    assert not any(i["text"].startswith(LIVE) for i in items)
    assert all(not f["text"].endswith(" now") for f in _figures(items))


# ------------------------------------------------------------------ strict mode

@pytest.fixture
def strict(monkeypatch):
    monkeypatch.setattr(config.settings, "record_only_bugs", True)


def test_strict_mode_answers_an_unclassified_complaint_from_the_records(new_case, strict):
    cid, _ = new_case("The dashboard total is wrong.")
    snapshot = claims.state(cid)
    assert claims.open_problem(snapshot) and snapshot["category"] is None
    shown = answer(cid, "Good news: the dashboard is fixed now.")
    assert shown == f"Not solved yet: {claims.progress(snapshot)[1]}."
    assert not db.get_case(cid)["classification"] and not db.q("SELECT id FROM fix_attempts WHERE case_id=?", (cid,))


def test_strict_mode_keeps_an_unclassified_feature_request(new_case, strict):
    cid, _ = new_case("Please add a CSV export of the payments list.")
    assert not claims.open_problem(claims.state(cid))
    message = "Should the export include bounced payments?"
    assert message in answer(cid, message)


def test_strict_mode_reports_a_failed_repair_as_failed(new_case, strict):
    cid, ctx = new_case()
    classify_bug(ctx)
    attempt = _attempt(ctx, PARTIAL_FIX, BOUNCED_TEST)
    reproduce(ctx)
    assert verify(ctx, attempt)["status"] == "failed"
    status = get(cid, "riya").json()["repair_status"]
    assert answer(cid, "The repair worked.") == f"{status['title']}. {status['detail']}"
    assert status["stage"] == "mismatch"


def test_without_strict_mode_an_unclassified_complaint_gets_the_ordinary_reply(new_case):
    assert config.settings.record_only_bugs is False
    cid, _ = new_case("The dashboard total is wrong.")
    message = "Which day did you look at?"
    assert message in answer(cid, message)
