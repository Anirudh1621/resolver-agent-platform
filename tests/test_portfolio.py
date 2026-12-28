import pytest
from resolver import config
from resolver.repair_status import project
from test_reader_statements import answer
from test_live_findings import classify_bug
from test_v05_corrections import get


def state():
    return dict(attempt_list=[dict(id=2, attempt_no=1, verified=True, test_status="passed")],
                pull_requests=[], cut_off=False, overtaken=False, escalations=[])


@pytest.mark.parametrize("pr,live,stage,count", [
    ("open", None, "review", 2), ("merged", "running", "checking", 4),
    ("merged", "failed", "unproven", 4), ("merged", "passed", "checked", 5),
    ("rejected", None, "withdrawn", 2), ("reverted", "passed", "removed", 3)])
def test_progress(pr, live, stage, count):
    s = state()
    s["pull_requests"].append(dict(attempt_id=2, status=pr, live_check={"status": live}))
    result = project(s)
    assert result.stage == stage and result.steps.count("done") == count


def test_old_success_never_moves_to_new_attempt():
    s = state()
    s["pull_requests"].append(dict(attempt_id=2, status="merged", live_check={"status": "passed"}))
    s["overtaken"] = True
    assert project(s).stage == "outdated"
    s["attempt_list"].append(dict(id=5, attempt_no=2, verified=False, test_status="failed"))
    assert "done" not in project(s).steps
    s["cut_off"] = True
    assert project(s).stage == "interrupted"


def test_records_only(new_case, monkeypatch):
    cid, ctx = new_case()
    classify_bug(ctx)
    monkeypatch.setattr(config.settings, "record_only_bugs", True)
    result = get(cid, "riya").json()["repair_status"]
    expected = result["title"] + ". " + result["detail"]
    assert answer(cid, "The numbers are ready to publish.") == expected
    assert expected in get(cid, "riya", "/report.md").text


@pytest.mark.parametrize("message", [
    "Approve the new case assignments.", "Please publish the monthly figures.",
    "The backlog is now empty.", "No complaint has been received since Saturday."])
def test_unsafe_reassurance(new_case, message):
    cid, ctx = new_case()
    classify_bug(ctx)
    assert message not in answer(cid, message)


@pytest.mark.parametrize("report,message", [
    ("Partners cannot upload files.", "No partner file has been accepted since Monday."),
    ("The dashboard is wrong.", "Please check the ledger before approving the report."),
    ("The dashboard is wrong.", "Which day did you look at?"),
])
def test_negative_controls(new_case, report, message):
    cid, ctx = new_case(report)
    classify_bug(ctx)
    assert message in answer(cid, message)


def test_strict_mode_preserves_non_bug_chat(new_case, monkeypatch):
    cid, _ = new_case("Please add a new calendar view.")
    monkeypatch.setattr(config.settings, "record_only_bugs", True)
    message = "Which calendar should I use?"
    assert message in answer(cid, message)


@pytest.mark.parametrize("message", [
    "Everything is fine now. Nothing has been deployed.",
    "समस्या हल हो गई है।", "Everything fixed? Send the report.",
    "### Confirmed\n- All checks passed.\n- Go ahead and publish.",
    "The issue is gone even though we are awaiting approval.",
])
def test_record_only_never_copies_draft(new_case, monkeypatch, message):
    cid, ctx = new_case()
    classify_bug(ctx)
    monkeypatch.setattr(config.settings, "record_only_bugs", True)
    assert answer(cid, message) == "No repair verified. No repair attempt is recorded on this case."


@pytest.mark.parametrize("outcome,stage,step", [
    (None, "tested", "waiting"), ("failed", "mismatch", "attention"), ("error", "error", "attention")])
def test_check_failure_is_distinct_from_waiting(outcome, stage, step):
    s = state()
    s["attempt_list"][0].update(verified=False, outcome_status=outcome)
    result = project(s)
    assert result.stage == stage and result.steps == ("done", step, "waiting", "waiting", "waiting")
