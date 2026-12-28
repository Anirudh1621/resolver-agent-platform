"""What a case does after an engineer decided on its repair request: deployment, live check, confirmation (delivery.py).
No model answers in any of these tests: the recorded outcome must not depend on one."""
import json
import re

import pytest
from conftest import run
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, classify_bug, reproduce, verify

from resolver import claims, db, delivery, sandbox, workflow
from resolver.agent import context

PASSED = {"status": "passed", "summary": "26 of 26 days match the finance ledger."}
FAILED = {"status": "failed", "summary": "20 of 26 days match the finance ledger."}
SCREEN = "collections_app/dashboard.py"


@pytest.fixture
def awake(monkeypatch):
    """Which agent turns were asked for (none of them runs)."""
    turns = []
    monkeypatch.setattr(workflow.orchestrator, "submit_turn", lambda cid, trigger: turns.append((cid, trigger)))
    return turns


@pytest.fixture
def repair(monkeypatch):
    """A repair request that waits for an engineer. The evidence gate has its own tests, so it is taken as passed here."""
    def preflight(ap):
        pr = db.q1("SELECT * FROM pull_requests WHERE id=?", (int(ap["subject_ref"][3:]),))
        return pr, db.q1("SELECT * FROM fix_attempts WHERE id=?", (pr["attempt_id"],))
    monkeypatch.setattr(workflow, "_pr_merge_preflight", preflight)

    def make(ctx, files=None):
        n = len(db.q("SELECT id FROM fix_attempts WHERE case_id=?", (ctx.case_id,))) + 1
        ws = sandbox.create_workspace(ctx.case_id, n)
        for rel, text in (files or {SCREEN: f"# repair {n}\n"}).items():
            (ws / rel).write_text(text, encoding="utf-8")
        attempt = db.insert("fix_attempts", {
            "case_id": ctx.case_id, "attempt_no": n, "hypothesis": "h", "root_cause": "r", "edits": {}, "diff": "d",
            "changed_files": list(files or [SCREEN]), "workspace": str(ws), "created_at": db.now()})
        pr = db.insert("pull_requests", {"case_id": ctx.case_id, "attempt_id": attempt, "title": "t", "description": "d",
                                         "diff": "d", "created_at": db.now(), "updated_at": db.now()})
        db.update_case(ctx.case_id, status="awaiting_review")
        return pr, db.insert("approvals", {"case_id": ctx.case_id, "kind": "pr_merge", "subject_ref": f"PR-{pr}", "summary": "s",
                                           "requested_role": "engineer", "created_at": db.now()})
    return make


@pytest.fixture
def checks(monkeypatch):
    """Give the live check these results, one after the other; the last one stays."""
    def will_say(*results):
        left, ran = list(results), []

        def measure(pr):
            ran.append(pr["id"])
            result = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(result, Exception):
                raise result
            return result
        monkeypatch.setattr(delivery, "_measure", measure)
        return ran
    return will_say


def status(cid):
    return db.get_case(cid)["status"]


def live(pr):
    return db.q1("SELECT live_check FROM pull_requests WHERE id=?", (pr,))["live_check"]


def path_of(cid):
    """The states the audit log says the case went through."""
    return [m["details"]["to"] for m in db.q("SELECT details FROM audit_log WHERE case_id=? AND action='case.status' ORDER BY id", (cid,))]


def events(cid):
    return [m["content"] for m in db.q("SELECT content FROM messages WHERE case_id=? AND author_type='event' ORDER BY id", (cid,))]


def refused(code, fn, *args, **kw):
    with pytest.raises(HTTPException) as e:
        fn(*args, **kw)
    assert e.value.status_code == code, e.value.detail
    return str(e.value.detail)


def told(user):
    return [n["message"] for n in db.q("SELECT message FROM notifications WHERE recipient=?", (user,))]


def later(seconds):
    """What the background worker does this many seconds from now."""
    return workflow.run_followups(advance_hours=seconds / 3600)["live_checks"]


# ------------------------------------------------------------------ the whole way, with the real service and checks

def real_repair(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    attempt = json.loads(run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=[REGRESSION_TEST])[1])["attempt_id"]
    run(ctx, "run_tests", attempt_id=attempt)
    reproduce(ctx)
    verify(ctx, attempt)
    ok, out = run(ctx, "open_pull_request", attempt_id=attempt, title="Fix dashboard totals", description="...")
    assert ok, out
    return cid, db.q1("SELECT * FROM approvals WHERE case_id=? AND kind='pr_merge'", (cid,))["id"]


def test_the_requester_can_confirm_a_merged_repair_without_any_agent_answer(new_case, users):
    cid, ap = real_repair(new_case)
    refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)     # nothing is deployed yet
    assert workflow.decide_approval(users["dev"], ap, "approved", "LGTM", wake=False)["case_status"] == "awaiting_validation"
    assert live(1)["status"] == "passed" and "match the finance ledger" in live(1)["summary"]
    assert path_of(cid)[-3:] == ["awaiting_review", "deployed", "awaiting_validation"]
    assert status(cid) == "awaiting_validation" and db.get_case(cid)["confirmed_by"] is None   # a person still decides
    refused(403, workflow.confirm_resolution, users["dev"], cid, wake=False)
    assert workflow.confirm_resolution(users["riya"], cid, "The numbers match now.", wake=False)["status"] == "resolved"
    assert not db.q1("SELECT 1 FROM messages WHERE case_id=? AND author_type='agent'", (cid,))


def test_a_repair_that_is_not_right_in_production_is_found_and_can_be_checked_again(new_case, users, monkeypatch, awake):
    cid, ap = real_repair(new_case)
    deploy, files = sandbox.merge_to_prod, []
    monkeypatch.setattr(sandbox, "merge_to_prod", lambda *a: files.append(a))     # says "done", but the old code keeps running
    assert workflow.decide_approval(users["dev"], ap, "approved", "", wake=False)["case_status"] == "deployed"
    assert live(1)["status"] == "failed" and re.search(r"\b0 of 26 days", live(1)["summary"]), live(1)
    assert "nothing to confirm" in refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)
    assert db.get_case(cid)["needs_human"] == 1 and any("live check of PR-1 failed" in m for m in told("role:engineer"))
    deploy(*files[0])
    assert workflow.check_live_again(users["dev"], cid)["case_status"] == "awaiting_validation"
    assert db.get_case(cid)["needs_human"] == 0
    assert workflow.confirm_resolution(users["riya"], cid, "ok", wake=False)["status"] == "resolved"


# ------------------------------------------------------------------ approval: deployed, or nothing changed

def test_the_agent_is_told_only_after_the_state_is_recorded(new_case, users, repair, checks, monkeypatch):
    checks(PASSED)
    cid, ctx = new_case()
    _, ap = repair(ctx)
    seen = []
    monkeypatch.setattr(workflow.orchestrator, "submit_turn", lambda c, trigger: seen.append((trigger, status(c))))
    workflow.decide_approval(users["dev"], ap, "approved")
    assert seen == [("approval", "awaiting_validation")]


@pytest.mark.parametrize("error", [PermissionError("the file is in use"), RuntimeError("disk is full")])
def test_a_failed_deployment_changes_nothing_and_can_be_repeated(new_case, users, repair, checks, monkeypatch, error):
    ran = checks(PASSED)
    cid, ctx = new_case()
    pr, ap = repair(ctx, {SCREEN: "# new\n", "collections_app/extra_module.py": "# new\n"})
    prod, real, done = sandbox.ensure_prod(), sandbox.os.replace, []
    before = (prod / SCREEN).read_bytes()

    def second_file_fails(src, dst):
        if done:
            raise error
        done.append(dst)
        real(src, dst)
    monkeypatch.setattr(sandbox.os, "replace", second_file_fails)
    refused(500, workflow.decide_approval, users["dev"], ap, "approved", wake=False)
    monkeypatch.setattr(sandbox.os, "replace", real)
    assert (prod / SCREEN).read_bytes() == before and not (prod / "collections_app/extra_module.py").exists()
    assert not list(prod.rglob("*.part"))
    assert status(cid) == "awaiting_review" and not ran and live(pr) == {}
    assert db.q1("SELECT status, decided_by FROM approvals WHERE id=?", (ap,)) == {"status": "pending", "decided_by": None}
    assert db.q1("SELECT status FROM pull_requests WHERE id=?", (pr,))["status"] == "open"
    assert "could not be deployed" in events(cid)[-1] and "Production is unchanged" in events(cid)[-1]
    refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "awaiting_validation"
    assert (prod / SCREEN).read_text(encoding="utf-8") == "# new\n" and (prod / "collections_app/extra_module.py").exists()


def test_a_rejected_repair_sends_the_case_back_to_work(new_case, users, repair, checks):
    ran = checks(PASSED)
    cid, ctx = new_case()
    pr, ap = repair(ctx)
    before = (sandbox.ensure_prod() / SCREEN).read_bytes()
    assert workflow.decide_approval(users["dev"], ap, "rejected", "Handle refunds too", wake=False)["case_status"] == "fixing"
    assert (sandbox.ensure_prod() / SCREEN).read_bytes() == before and not ran
    assert db.q1("SELECT status, review_comment FROM pull_requests WHERE id=?", (pr,)) == {"status": "rejected", "review_comment": "Handle refunds too"}
    assert path_of(cid) == ["fixing"] and "Nothing was deployed" in events(cid)[-1]
    refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)
    refused(409, workflow.check_live_again, users["dev"], cid)                   # there is nothing to check
    assert later(3600) == 0 and status(cid) == "fixing"
    _, again = repair(ctx)                                                       # the corrected repair goes the normal way
    assert workflow.decide_approval(users["dev"], again, "approved", wake=False)["case_status"] == "awaiting_validation"


# ------------------------------------------------------------------ the live check has no good answer

def test_a_failed_live_check_never_asks_for_confirmation(new_case, users, repair, checks, awake):
    ran = checks(FAILED)
    cid, ctx = new_case()
    pr, ap = repair(ctx)
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "deployed"
    refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)
    assert "FAILED" in events(cid)[-1] and not told("riya")
    assert later(86400) == 0 and ran == [pr]                                     # a clear "no" is not repeated by itself
    assert workflow.check_live_again(users["dev"], cid)["status"] == "failed" and awake == [(cid, "live_check")]
    checks(PASSED)
    assert workflow.check_live_again(users["dev"], cid)["case_status"] == "awaiting_validation"
    assert "already passed" in refused(409, workflow.check_live_again, users["dev"], cid)
    assert live(pr)["tries"] == 3


def test_a_check_that_cannot_run_is_repeated_and_then_given_to_an_engineer(new_case, users, repair, checks, awake):
    ran = checks(OSError("the sample service did not start"))
    cid, ctx = new_case()
    pr, ap = repair(ctx)
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "deployed"
    assert live(pr)["status"] == "error" and "tried again" in events(cid)[-1] and not db.get_case(cid)["needs_human"]
    assert later(5) == 0                                                         # not in a tight loop
    assert [later(3600), later(3600), later(3600)] == [1, 1, 0] and len(ran) == 3
    assert db.get_case(cid)["needs_human"] == 1 and len([m for m in told("role:engineer") if "has no result" in m]) == 1
    checks(PASSED)
    assert workflow.check_live_again(users["dev"], cid)["case_status"] == "awaiting_validation"


def test_the_worker_can_get_the_missing_answer(new_case, users, repair, checks, awake):
    checks(OSError("busy"), PASSED)
    cid, ctx = new_case()
    _, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    assert later(3600) == 1 and status(cid) == "awaiting_validation" and told("riya")
    checks(OSError("busy"), FAILED)
    cid, ctx = new_case("Another screen is wrong")
    _, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    assert later(3600) == 1 and status(cid) == "deployed" and (cid, "live_check") in awake


def test_only_one_check_runs_at_a_time_and_a_dead_one_is_taken_over(new_case, users, repair, checks):
    ran = checks(PASSED)
    cid, ctx = new_case()
    pr, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "rejected", wake=False)
    db.execute("UPDATE pull_requests SET status='merged', live_check=? WHERE id=?",
               ({"status": "running", "tries": 1, "at": db.now(), "token": "other"}, pr))
    db.update_case(cid, status="deployed")
    assert "running at the moment" in refused(409, workflow.check_live_again, users["dev"], cid)
    assert later(10) == 0 and not ran
    db.execute("UPDATE pull_requests SET live_check=json_set(live_check, '$.at', '2026-01-01T00:00:00Z') WHERE id=?", (pr,))
    assert later(0) == 1 and ran == [pr] and status(cid) == "awaiting_validation"


def test_a_late_answer_does_not_replace_a_newer_check(new_case, users, repair, monkeypatch):
    cid, ctx = new_case()
    pr, ap = repair(ctx)

    def slow(p):  # while this one hangs, another process took the check over and found the repair wrong
        db.execute("UPDATE pull_requests SET live_check=? WHERE id=?", ({**FAILED, "tries": 2, "at": db.now()}, pr))
        return PASSED
    monkeypatch.setattr(delivery, "_measure", slow)
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "deployed"
    assert live(pr)["status"] == "failed"


# ------------------------------------------------------------------ something else is still open

def test_open_work_holds_the_confirmation_back_until_it_is_done(new_case, users, repair, checks):
    checks(PASSED)
    cid, ctx = new_case()
    _, ap = repair(ctx)
    ticket = db.insert("tickets", {"case_id": cid, "kind": "engineering", "title": "Tell the agents", "description": "d",
                                   "acceptance_criteria": [], "assignee_role": "engineer", "created_at": db.now(), "updated_at": db.now()})
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "deployed"
    items = claims.status_items(cid)
    assert any(i["tone"] == "pending" and f"TKT-{ticket}" in i["text"] and "Before you can confirm" in i["text"] for i in items), items
    refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)
    workflow.update_ticket(users["dev"], ticket, "in_progress", wake=False)
    assert status(cid) == "deployed" and not told("riya")
    workflow.update_ticket(users["dev"], ticket, "done", wake=False)
    assert status(cid) == "awaiting_validation" and len(told("riya")) == 1
    assert workflow.confirm_resolution(users["riya"], cid, "ok", wake=False)["status"] == "resolved"


def test_an_open_approval_holds_it_back_too(new_case, users, repair, checks):
    checks(PASSED)
    cid, ctx = new_case()
    _, ap = repair(ctx)
    ok, out = run(ctx, "request_approval", kind="config_change", summary="revert template",
                  changes=[{"setting": "whatsapp.template_name", "proposed_value": "payment_reminder_v2"}], reason="r", impact="i")
    assert ok, out
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "deployed"
    assert workflow.decide_approval(users["dev"], json.loads(out)["approval_id"], "rejected", wake=False)["case_status"] == "awaiting_validation"


def test_a_case_that_was_reopened_is_not_moved_by_old_evidence(new_case, users, repair, checks):
    checks(PASSED)
    cid, ctx = new_case()
    pr, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    workflow.reopen_case(users["riya"], cid, "Still wrong for 3 December.", wake=False)
    assert not delivery.advance(cid) and later(86400) == 0 and status(cid) == "reopened"
    db.execute("UPDATE pull_requests SET live_check=json_set(live_check, '$.status', 'error') WHERE id=?", (pr,))
    workflow.check_live_again(users["dev"], cid)
    assert live(pr)["status"] == "passed" and status(cid) == "reopened"          # the requester's word is newer
    second, ap = repair(ctx)
    assert "PR-2 is still open" in delivery.blockers(cid)
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "awaiting_validation"
    assert live(second)["status"] == "passed"


@pytest.mark.parametrize("newer_work", ["another repair", "reopened and investigated"])
def test_a_late_pass_does_not_interrupt_newer_work(new_case, users, repair, checks, newer_work):
    cid, ctx = new_case()
    classify_bug(ctx)
    pr, ap = repair(ctx, {"collections_app/extra_module.py": "# repair 1\n"})
    if newer_work == "another repair":                                           # the check has no result, so the agent tries something else
        checks(OSError("busy"))
        workflow.decide_approval(users["dev"], ap, "approved", wake=False)
        ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=[REGRESSION_TEST])
        assert ok and status(cid) == "fixing", out
    else:
        checks(PASSED)
        workflow.decide_approval(users["dev"], ap, "approved", wake=False)
        workflow.reopen_case(users["riya"], cid, "Still wrong for 3 December.", wake=False)
        ok, out = run(ctx, "set_status", status="investigating", reason="looking at 3 December")
        assert ok, out
        db.execute("UPDATE pull_requests SET live_check=json_set(live_check, '$.status', 'error') WHERE id=?", (pr,))
    before = status(cid)
    checks(PASSED)
    assert workflow.check_live_again(users["dev"], cid)["case_status"] == before == status(cid)
    assert live(pr)["status"] == "passed" and later(86400) == 0 and status(cid) == before


# ------------------------------------------------------------------ the agent cannot go around it

def test_the_agent_cannot_ask_for_confirmation_without_evidence(new_case, users, repair, checks):
    ran = checks(FAILED)
    cid, ctx = new_case()
    _, ap = repair(ctx)
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="please check")
    assert not ok and "has not been merged" in out
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="please check")
    assert not ok and "has not passed" in out and len(ran) == 2                  # it was checked again, and is still wrong
    ok, out = run(ctx, "set_status", status="awaiting_review", reason="waiting")
    assert not ok and "already merged" in out
    ok, out = run(ctx, "set_status", status="resolved", reason="done", resolution="fixed")
    assert not ok and "has not passed" in out
    assert status(cid) == "deployed"
    checks(PASSED)
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="please check")
    assert ok, out
    assert status(cid) == "awaiting_validation"


def test_cases_without_a_repair_are_not_affected(new_case, users):
    cid, ctx = new_case("Calls are blocked after 7 PM.")
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="explained: working as designed", resolution="This is the rule.")
    assert ok, out
    assert workflow.confirm_resolution(users["riya"], cid, "ok", wake=False)["status"] == "resolved"


@pytest.mark.parametrize("said, wrong_while_failed", [
    ("The dashboard problem is fixed.", True), ("The error no longer appears.", True), ("The repair is verified.", True),
    ("The repair is deployed.", False), ("The live check failed, so the problem is not fixed yet.", False)])
def test_the_reply_must_match_the_live_check(new_case, users, repair, checks, said, wrong_while_failed):
    checks(FAILED)
    cid, ctx = new_case()
    _, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    assert bool([c for c in claims.check(cid, said) if "live service" in c.reason]) == wrong_while_failed
    checks(PASSED)
    workflow.check_live_again(users["dev"], cid)
    assert not [c for c in claims.check(cid, said) if "live service" in c.reason]


# ------------------------------------------------------------------ after a restart, and older data

@pytest.mark.parametrize("files_arrived", [True, False])
def test_a_merge_cut_off_by_a_restart_is_finished_or_given_back(new_case, users, repair, checks, files_arrived):
    checks(PASSED)
    cid, ctx = new_case()
    pr, ap = repair(ctx)
    attempt = db.q1("SELECT * FROM fix_attempts")
    db.update("approvals", "id", ap, {"status": "approved", "decided_by": "dev", "comment": "LGTM", "decided_at": db.now()})
    if files_arrived:
        sandbox.merge_to_prod(sandbox.Path(attempt["workspace"]), attempt["changed_files"])
    assert later(5) == 0 and status(cid) == "awaiting_review"                    # it could still be under way
    assert later(3600) >= 1
    if files_arrived:
        assert status(cid) == "awaiting_validation" and live(pr)["status"] == "passed"
        assert db.q1("SELECT actor_id FROM audit_log WHERE action='deploy.merged'")["actor_id"] == "dev"
    else:
        assert status(cid) == "awaiting_review" and db.q1("SELECT status FROM approvals WHERE id=?", (ap,))["status"] == "pending"
        assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "awaiting_validation"


def test_a_case_left_behind_by_an_older_version_is_picked_up(new_case, repair, checks, awake):
    ran = checks(PASSED)
    cid, ctx = new_case()
    pr, ap = repair(ctx)
    db.execute("UPDATE pull_requests SET status='merged' WHERE id=?", (pr,))     # how it was stored before: no check, no new status
    db.execute("UPDATE approvals SET status='approved', decided_at=? WHERE id=?", (db.now(), ap))
    assert later(0) == 1 and ran == [pr]
    assert path_of(cid) == ["deployed", "awaiting_validation"] and status(cid) == "awaiting_validation"
    assert later(0) == 0


def test_a_repair_without_an_automatic_check_needs_a_person(new_case, users, repair):
    cid, ctx = new_case()
    pr, ap = repair(ctx)                                                         # no verification was ever recorded for it
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "deployed"
    assert live(pr)["status"] == "unsupported" and db.get_case(cid)["needs_human"] == 1
    refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)


# ------------------------------------------------------------------ every view tells the same story

@pytest.mark.parametrize("result, tone, words", [
    (PASSED, "done", "Live service checked after the deployment"), (FAILED, "attention", "live check after the deployment failed"),
    (OSError("busy"), "attention", "has no result yet")])
def test_timeline_audit_status_box_api_and_report_agree(new_case, users, repair, checks, result, tone, words):
    checks(result)
    cid, ctx = new_case()
    pr, ap = repair(ctx)
    now = workflow.decide_approval(users["dev"], ap, "approved", "LGTM", wake=False)["case_status"]
    want = result["status"] if isinstance(result, dict) else "error"
    assert status(cid) == now == path_of(cid)[-1] == ("awaiting_validation" if want == "passed" else "deployed")
    checked = db.q1("SELECT details, ok FROM audit_log WHERE case_id=? AND action='deploy.checked'", (cid,))
    assert (checked["details"]["pr"], checked["details"]["status"], bool(checked["ok"])) == (pr, want, want == "passed")
    moves = [re.match(r"Status: (\w+) -> (\w+)", e).groups() for e in events(cid) if e.startswith("Status: ")]
    assert moves == ([("deployed", "awaiting_validation")] if want == "passed" else [])
    assert any(i["tone"] == tone and words in i["text"] for i in claims.status_items(cid)), claims.status_items(cid)
    assert f"live check by the platform: {want}" in str(context.build_messages(cid))
    from resolver.main import app
    with TestClient(app) as client:
        shown = client.get(f"/api/cases/{cid}", headers={"X-User-Id": "riya"}).json()
        assert shown["case"]["status"] == now
        assert shown["pull_requests"][0]["live_check"]["status"] == want and "token" not in shown["pull_requests"][0]["live_check"]
        report = client.get(f"/api/cases/{cid}/report.md", headers={"X-User-Id": "dev"}).text
        assert re.search(rf"live (service )?check[^\n]*{want}", report, re.I), report
        assert client.post(f"/api/cases/{cid}/confirm", json={}, headers={"X-User-Id": "riya"}).status_code == (200 if want == "passed" else 409)


@pytest.mark.parametrize("user, code", [("riya", 403), ("neha", 403), ("priya", 403), ("kavita", 403), ("dev", 200), ("admin", 200)])
def test_only_engineers_may_run_the_live_check(new_case, users, repair, checks, awake, user, code):
    checks(FAILED)
    cid, ctx = new_case()
    _, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    from resolver.main import app
    with TestClient(app) as client:
        assert client.post(f"/api/cases/{cid}/check-live", headers={"X-User-Id": user}).status_code == code
        assert client.post("/api/cases/999/check-live", headers={"X-User-Id": user}).status_code in (403, 404)
    assert live(1)["tries"] == (2 if code == 200 else 1)


def test_the_public_demo_does_not_run_live_checks(new_case, users, repair, checks, monkeypatch):
    ran = checks(FAILED)
    cid, ctx = new_case()
    _, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    from resolver import config
    from resolver.main import app
    monkeypatch.setenv("PUBLIC_MODE", "true")
    config.reload_settings()
    with TestClient(app) as client:
        assert client.post(f"/api/cases/{cid}/check-live", headers={"X-User-Id": "dev"}).status_code == 403
    assert len(ran) == 1
