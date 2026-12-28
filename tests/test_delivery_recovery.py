"""A deployment that is cut off, and a repair that never arrived (delivery.py, sandbox.py). Offline, disposable data only."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from conftest import ROOT, run
from fastapi.testclient import TestClient
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, classify_bug
from test_delivery import FAILED, PASSED, SCREEN, awake, checks, events, later, live, refused, repair, status, told  # noqa: F401 (fixtures)

from resolver import claims, db, delivery, sandbox, workflow

NEW, TEST = "collections_app/extra_module.py", "tests/test_extra_module.py"
FILES = {SCREEN: "# repaired\n", NEW: "# new\n", TEST: "def test_new():\n    assert True\n"}   # one changed file, two new ones


class ProcessStopped(BaseException):
    pass


def production():
    prod = sandbox.ensure_prod()
    return {f: (prod / f).read_text(encoding="utf-8") if (prod / f).exists() else None for f in FILES}


def approval(ap):
    return db.q1("SELECT status, decided_by FROM approvals WHERE id=?", (ap,))


def stop_after(monkeypatch, n):
    """The process ends after `n` files were replaced: nothing that comes later runs, no clean-up either."""
    real, done = os.replace, []

    def replace(src, dst):
        if len(done) == n:
            raise ProcessStopped
        real(src, dst)
        done.append(dst)
    monkeypatch.setattr(sandbox.os, "replace", replace)
    monkeypatch.setattr(sandbox, "undo_deployment", lambda files: None)


def cut_off(new_case, users, repair, monkeypatch, n, files=FILES):  # noqa: F811
    cid, ctx = new_case()
    pr, ap = repair(ctx, files)
    with monkeypatch.context() as m:
        stop_after(m, n)
        if n == len(files):   # everything arrived, but the result was not recorded
            m.setattr(delivery, "_record_merge", lambda *a: (_ for _ in ()).throw(ProcessStopped()))
        with pytest.raises(ProcessStopped):
            workflow.decide_approval(users["dev"], ap, "approved", "LGTM", wake=False)
    return cid, ctx, pr, ap


def start_platform():
    from resolver.main import app
    with TestClient(app) as client:   # runs the start-up code; the background worker is off in tests
        return client.get("/api/health").status_code


# ------------------------------------------------------------------ 1. cut off: one complete version again

@pytest.mark.parametrize("how", ["worker", "restart"])
@pytest.mark.parametrize("arrived", [0, 1, 2, 3])
def test_a_stop_at_any_point_ends_in_one_complete_version(new_case, users, repair, checks, monkeypatch, arrived, how):  # noqa: F811
    checks(PASSED)
    before = production()
    cid, _, pr, ap = cut_off(new_case, users, repair, monkeypatch, arrived)
    assert [production()[f] == FILES[f] for f in FILES] == [i < arrived for i in range(3)]        # really half of it
    assert later(0) >= 1 if how == "worker" else start_platform() == 200
    if arrived == 3:
        assert production() == FILES and db.q1("SELECT status FROM pull_requests WHERE id=?", (pr,))["status"] == "merged"
        assert db.q1("SELECT actor_id FROM audit_log WHERE action='deploy.merged'")["actor_id"] == "dev"
        later(3600)
    else:
        assert production() == before and approval(ap) == {"status": "pending", "decided_by": None}
        said = events(cid)[-1]
        assert "Production is unchanged" in said and ("were put back" in said) == (arrived > 0)
        assert status(cid) == "awaiting_review" and any("waiting for approval again" in m for m in told("role:engineer"))
        assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "awaiting_validation"
    assert production() == FILES and status(cid) == "awaiting_validation"
    assert not delivery.unfinished() and delivery.recover() == 0                                   # nothing is left to do
    assert db.q1("SELECT files FROM deployments ORDER BY id DESC")["files"] == [{"path": f} for f in FILES]


def test_a_killed_process_leaves_a_deployment_that_the_next_start_repairs(new_case, users, repair, checks):  # noqa: F811
    """A real process, ended by the system between the first and the second file: no exception handler, no `finally`."""
    checks(PASSED)
    before = production()
    cid, ctx = new_case()
    _, ap = repair(ctx, FILES)
    script = f"""
import os, sys
sys.path.insert(0, {str(ROOT)!r})
from resolver import auth, db, sandbox, workflow
workflow.startup()
def preflight(ap):
    pr = db.q1("SELECT * FROM pull_requests WHERE id=?", (int(ap["subject_ref"][3:]),))
    return pr, db.q1("SELECT * FROM fix_attempts WHERE id=?", (pr["attempt_id"],))
workflow._pr_merge_preflight = preflight
real, done = os.replace, []
def replace(src, dst):
    if done:
        os._exit(9)
    real(src, dst)
    done.append(dst)
sandbox.os.replace = replace
workflow.decide_approval(auth.get_user("dev"), {ap}, "approved", wake=False)
"""
    ended = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=100)
    assert ended.returncode == 9, ended.stderr
    prod = sandbox.ensure_prod()
    assert production() == {**before, SCREEN: FILES[SCREEN]} and [p.name for p in prod.rglob("*.part")] == ["extra_module.py.part"]
    assert approval(ap)["status"] == "approved" and delivery.unfinished()["state"] == "copying"
    assert start_platform() == 200
    assert production() == before and not list(prod.rglob("*.part"))                              # a leftover would make evidence look stale
    assert approval(ap)["status"] == "pending" and status(cid) == "awaiting_review"
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "awaiting_validation"


def test_a_recovery_that_is_cut_off_itself_is_repeated(new_case, users, repair, checks, monkeypatch):  # noqa: F811
    checks(PASSED)
    before = production()
    cid, _, _, ap = cut_off(new_case, users, repair, monkeypatch, 2)
    unlink = Path.unlink

    def stops(path, missing_ok=False):
        unlink(path, missing_ok=missing_ok)
        if path.name == "extra_module.py":
            raise ProcessStopped
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", stops)
        with pytest.raises(ProcessStopped):
            delivery.recover()
    assert production() == {**before, SCREEN: FILES[SCREEN]} and approval(ap)["status"] == "approved"   # still open, nothing claimed
    assert not any("unchanged" in e for e in events(cid))
    assert delivery.recover() == 1 and production() == before and approval(ap)["status"] == "pending"
    assert delivery.recover() == 0 and len([e for e in events(cid) if "could not be deployed" in e]) == 1


def test_changes_to_other_files_survive_the_recovery(new_case, users, repair, checks, monkeypatch):  # noqa: F811
    cut_off(new_case, users, repair, monkeypatch, 1)
    other = sandbox.ensure_prod() / "config" / "settings.json"
    other.write_text('{"changed": "by a person"}', encoding="utf-8")
    assert delivery.recover() == 1 and other.read_text(encoding="utf-8") == '{"changed": "by a person"}'


def test_a_rollback_that_fails_is_not_called_unchanged(new_case, users, repair, checks, monkeypatch):  # noqa: F811
    checks(PASSED)
    before = production()
    cid, ctx = new_case()
    _, ap = repair(ctx, FILES)
    real, done = os.replace, []

    def locked(src, dst):
        if done:
            raise PermissionError("the file is in use")
        done.append(dst)
        real(src, dst)
    with monkeypatch.context() as m:
        m.setattr(sandbox.os, "replace", locked)
        m.setattr(Path, "write_bytes", lambda *a: (_ for _ in ()).throw(PermissionError("the file is in use")))
        why = refused(500, workflow.decide_approval, users["dev"], ap, "approved", wake=False)
        assert "needs recovery" in why and "still pending" not in why
        assert production() == {**before, SCREEN: FILES[SCREEN]}
        assert not any("unchanged" in e for e in events(cid)) and "cut off" in events(cid)[-1]
        assert db.get_case(cid)["needs_human"] == 1 and SCREEN in told("role:engineer")[-1]
        assert [later(60), later(120)] == [0, 0]                                                    # still locked: tried again, said once
        assert len([m for m in told("role:engineer") if "needs recovery" in m]) == 1
    assert later(180) == 1 and production() == before                                               # the lock is gone
    assert db.get_case(cid)["needs_human"] == 0 and approval(ap)["status"] == "pending"
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "awaiting_validation"


# ------------------------------------------------------------------ 1. cut off, and it cannot be proven what belongs there

@pytest.fixture
def unclear(new_case, users, repair, checks, monkeypatch):  # noqa: F811
    """The first file arrived, and then somebody changed it."""
    checks(PASSED)
    cid, ctx, pr, ap = cut_off(new_case, users, repair, monkeypatch, 2)
    (sandbox.ensure_prod() / SCREEN).write_text("# changed by a person\n", encoding="utf-8")
    assert start_platform() == 200
    return cid, ctx, pr, ap


def test_unknown_content_is_never_overwritten_and_blocks_other_changes(new_case, users, repair, unclear):  # noqa: F811
    cid, ctx, pr, ap = unclear
    assert production() == {SCREEN: "# changed by a person\n", NEW: FILES[NEW], TEST: None}
    assert not any("unchanged" in e for e in events(cid)) and delivery.unfinished(cid)["state"] == "recovery_required"
    assert later(3600) == 0 and len([m for m in told("role:engineer") if "needs recovery" in m]) == 1
    assert [i["tone"] for i in claims.status_items(cid) if "cut off" in i["text"]] == ["attention"]
    assert not any("not deployed" in i["text"] for i in claims.status_items(cid))
    for said in ("Production is unchanged.", "Nothing was deployed.", "The live service was not changed."):
        assert claims.check(cid, said), said
    # nothing may be built on half a repair, or put on top of it
    other, octx = new_case("The export is wrong too.")
    classify_bug(octx)
    _, second = repair(octx, {"collections_app/reports.py": "# another repair\n"})
    assert "needs recovery" in refused(409, workflow.decide_approval, users["dev"], second, "approved", wake=False)
    assert "needs recovery" in workflow.approval_blockers(db.q1("SELECT * FROM approvals WHERE id=?", (second,)))[0]
    assert f"#{cid}" not in delivery.production_busy()                                              # it is shown on other people's cases
    attempts = len(db.q("SELECT id FROM fix_attempts"))
    ok, out = run(octx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=[REGRESSION_TEST])
    assert not ok and "needs recovery" in out and len(db.q("SELECT id FROM fix_attempts")) == attempts
    for tool, args in (("run_tests", {}), ("verify_fix", {"path": "/dashboard/summary"}), ("correct_test", {"path": TEST, "content": "x"})):
        ok, out = run(ctx, tool, attempt_id=1, **args)
        assert not ok and "needs recovery" in out, (tool, out)
    # this case can neither be confirmed nor closed over it
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="please check", instead_of_repair="Use the ledger report until then.")
    assert not ok and "has not been merged" in out
    refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)
    assert "has not ended yet" in refused(409, workflow.close_case, users["priya"], cid, "not needed any more")
    from resolver.main import app
    with TestClient(app) as client:
        shown = client.get(f"/api/cases/{cid}", headers={"X-User-Id": "dev"}).json()["pull_requests"][0]
        assert SCREEN in shown["recovery"]["detail"] and "neither version" in shown["recovery"]["detail"]
        assert "needs recovery" in client.get(f"/api/cases/{cid}/report.md", headers={"X-User-Id": "dev"}).text


def test_an_engineer_can_put_the_old_version_back(users, unclear):
    cid, _, pr, ap = unclear
    refused(403, workflow.check_live_again, users["riya"], cid)
    again = workflow.check_live_again(users["dev"], cid)
    assert again["status"] == "recovery_required" and NEW in again["summary"]                       # a part of the repair is still there
    (sandbox.ensure_prod() / NEW).unlink()
    assert later(60) == 0                                                                           # the person's change: not for the platform to judge
    assert workflow.check_live_again(users["dev"], cid)["status"] == "recovered"
    assert "Dev" in events(cid)[-1] or users["dev"]["name"] in events(cid)[-1]
    assert "unchanged" not in events(cid)[-1] and production()[SCREEN] == "# changed by a person\n"
    assert approval(ap)["status"] == "pending" and not delivery.production_busy() and db.get_case(cid)["needs_human"] == 0


def test_an_engineer_can_complete_the_new_version(users, unclear):
    cid, _, pr, _ = unclear
    for rel, text in FILES.items():
        (sandbox.ensure_prod() / rel).write_text(text, encoding="utf-8", newline="\n")
    if os.name == "nt":  # the prepared files were written in text mode by the fixture
        ws = Path(db.q1("SELECT workspace FROM fix_attempts")["workspace"])
        for rel in FILES:
            (sandbox.ensure_prod() / rel).write_bytes((ws / rel).read_bytes())
    assert workflow.check_live_again(users["dev"], cid)["case_status"] == "awaiting_validation"
    assert live(pr)["status"] == "passed" and db.q1("SELECT status FROM pull_requests WHERE id=?", (pr,))["status"] == "merged"
    assert workflow.confirm_resolution(users["riya"], cid, "ok", wake=False)["status"] == "resolved"


def test_a_reset_of_the_sample_service_ends_it(users, unclear):
    cid, _, _, ap = unclear
    from resolver.main import app
    with TestClient(app) as client:
        assert client.post("/api/admin/reset-sandbox", headers={"X-User-Id": "riya"}).status_code == 403
        assert client.post("/api/admin/reset-sandbox", headers={"X-User-Id": "admin"}).status_code == 200
    assert not delivery.unfinished() and approval(ap)["status"] == "pending" and production()[NEW] is None
    assert "reset the sample service" in events(cid)[-1] and "unchanged" not in events(cid)[-1]


@pytest.mark.parametrize("engineer", ["completes it", "takes it out"])
def test_half_a_deployment_of_an_older_version_is_not_guessed(new_case, users, repair, checks, engineer):  # noqa: F811
    """Older versions saved no plan, so nobody knows what the first file replaced."""
    checks(PASSED)
    cid, ctx = new_case()
    pr, ap = repair(ctx, FILES)
    a = db.q1("SELECT * FROM fix_attempts")
    original = (sandbox.ensure_prod() / SCREEN).read_bytes()
    db.update("approvals", "id", ap, {"status": "approved", "decided_by": "dev", "decided_at": db.now()})
    sandbox.merge_to_prod(Path(a["workspace"]), [SCREEN])
    assert later(5) == 0 and not delivery.unfinished()                                              # it could still be under way there
    assert later(3600) == 0 and delivery.unfinished()["state"] == "recovery_required"
    assert not any("unchanged" in e for e in events(cid)) and approval(ap)["status"] == "approved"
    if engineer == "completes it":
        sandbox.merge_to_prod(Path(a["workspace"]), [NEW, TEST])
        assert later(3600) >= 1 and status(cid) == "awaiting_validation"
    else:
        (sandbox.ensure_prod() / SCREEN).write_bytes(original)
        assert workflow.check_live_again(users["dev"], cid)["status"] == "recovered" and approval(ap)["status"] == "pending"


# ------------------------------------------------------------------ 1. only one deployment or recovery at a time

def test_a_recovery_waits_for_a_running_deployment(new_case, users, repair, checks, monkeypatch):  # noqa: F811
    checks(PASSED)
    cid, ctx = new_case()
    _, ap = repair(ctx, FILES)
    copy, seen, worker = sandbox.merge_to_prod, [], []

    def slow(ws, changed):
        copy(ws, changed[:1])
        worker.append(threading.Thread(target=lambda: seen.append(delivery.recover())))
        worker[0].start()
        worker[0].join(0.5)
        assert worker[0].is_alive() and not seen                                                    # it may not judge half a deployment
        copy(ws, changed)
    monkeypatch.setattr(sandbox, "merge_to_prod", slow)
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "awaiting_validation"
    worker[0].join(30)
    assert seen == [0] and production() == FILES


def test_a_deployment_that_was_given_back_does_not_go_on(new_case, users, repair, checks, monkeypatch):  # noqa: F811
    before = production()
    cid, ctx = new_case()
    _, ap = repair(ctx, FILES)
    install = delivery.install
    monkeypatch.setattr(delivery, "install", lambda *a: (delivery.recover(), install(*a))[1])       # another process was faster
    assert "given back" in refused(500, workflow.decide_approval, users["dev"], ap, "approved", wake=False)
    assert production() == before and approval(ap)["status"] == "pending"


# ------------------------------------------------------------------ 2. a repair that was not deployed cannot be confirmed

def ask(ctx, **kw):
    return run(ctx, "set_status", status="awaiting_validation", reason="please check", **kw)


def force(cid):
    """A state from an older version, or a decision that came in between."""
    db.update_case(cid, status="awaiting_validation")


INSTEAD = "The dashboard leaves out cheques by design. The finance ledger report shows the full total."


def rejected(ctx, users, repair):  # noqa: F811
    pr, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "rejected", "Handle refunds too", wake=False)
    return pr


def test_a_rejected_repair_is_refused_at_both_steps(new_case, users, repair):  # noqa: F811
    cid, ctx = new_case()
    rejected(ctx, users, repair)
    ok, out = ask(ctx)
    assert not ok and "PR-1 was rejected and is not installed" in out and "instead_of_repair" in out
    assert status(cid) == "fixing"
    force(cid)
    assert "PR-1 was rejected" in refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)
    refused(409, workflow.confirm_resolution, users["admin"], cid, wake=False)
    assert any("Nothing to confirm yet" in i["text"] and i["tone"] == "attention" for i in claims.status_items(cid))
    msg = db.add_message(cid, "user", "Yes, solved.", author_id="riya")                             # the same rule for a confirmation in words
    ok, out = run(ctx, "set_status", status="resolved", reason="confirmed", resolution="done", confirmation_message_id=msg)
    assert not ok and "PR-1 was rejected" in out and status(cid) == "awaiting_validation"
    assert workflow.reopen_case(users["riya"], cid, "It is still wrong.", wake=False)["status"] == "reopened"   # the requester is not stuck


def test_a_corrected_repair_can_be_confirmed(new_case, users, repair, checks):  # noqa: F811
    checks(PASSED)
    cid, ctx = new_case()
    rejected(ctx, users, repair)
    _, ap = repair(ctx)
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "awaiting_validation"
    assert workflow.confirm_resolution(users["riya"], cid, "ok", wake=False)["status"] == "resolved"


def test_an_older_deployed_repair_does_not_stand_in_for_a_rejected_one(new_case, users, repair, checks):  # noqa: F811
    checks(PASSED)
    cid, ctx = new_case()
    first, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    workflow.reopen_case(users["riya"], cid, "Still wrong for 3 December.", wake=False)
    rejected(ctx, users, repair)
    ok, out = ask(ctx)
    assert not ok and "PR-2 was rejected" in out
    db.execute("UPDATE pull_requests SET live_check=json_set(live_check, '$.status', 'error') WHERE id=?", (first,))
    assert workflow.check_live_again(users["dev"], cid)["case_status"] == "fixing"                  # a late pass of PR-1 changes nothing
    force(cid)
    assert "PR-2 was rejected" in refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)
    _, ap = repair(ctx)
    assert workflow.decide_approval(users["dev"], ap, "approved", wake=False)["case_status"] == "awaiting_validation"


def test_a_new_attempt_after_the_deployment_counts_too(new_case, users, repair, checks):  # noqa: F811
    checks(PASSED)
    cid, ctx = new_case()
    classify_bug(ctx)
    _, ap = repair(ctx, {NEW: "# repair 1\n"})
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    workflow.reopen_case(users["riya"], cid, "Still wrong for 3 December.", wake=False)
    ok, out = ask(ctx)
    assert ok, out                                                                                  # an explanation about the deployed repair
    workflow.reopen_case(users["riya"], cid, "No, it is still wrong.", wake=False)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=[REGRESSION_TEST])
    assert ok, out
    ok, out = ask(ctx)
    assert not ok and "attempt #2 was never deployed" in out


def test_an_attempt_nobody_reviewed_is_no_solution(new_case, users):
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=[REGRESSION_TEST])
    assert ok, out
    ok, out = ask(ctx)
    assert not ok and "attempt #1 was never deployed" in out
    ok, out = ask(ctx, instead_of_repair=INSTEAD)
    assert ok, out


def test_a_repair_closed_with_its_case_is_not_confirmed_after_reopening(new_case, users, repair):  # noqa: F811
    cid, ctx = new_case()
    repair(ctx)
    workflow.close_case(users["priya"], cid, "handled elsewhere")
    workflow.reopen_case(users["riya"], cid, "Not solved.", wake=False)
    ok, out = ask(ctx)
    assert not ok and "PR-1 was closed" in out


def test_another_answer_has_to_be_said_and_is_shown(new_case, users, repair):  # noqa: F811
    cid, ctx = new_case()
    rejected(ctx, users, repair)
    for said, why in (("Please confirm.", "concretely"), ("The repair is deployed and the dashboard is fixed now.", "contradict")):
        ok, out = ask(ctx, instead_of_repair=said)
        assert not ok and why in out and status(cid) == "fixing"
    ok, out = ask(ctx, instead_of_repair=INSTEAD)
    assert ok, out
    assert any(e.startswith("The repair PR-1 was rejected and is not installed. Offered instead: The dashboard leaves out") for e in events(cid))
    assert any("PR-1 was rejected and is not installed. Offered instead" in i["text"] for i in claims.status_items(cid))
    assert db.get_case(cid)["confirmed_by"] is None                                                 # the requester still decides
    assert workflow.confirm_resolution(users["riya"], cid, "ok", wake=False)["status"] == "resolved"


def test_another_answer_counts_only_for_what_it_was_said_about(new_case, users, repair):  # noqa: F811
    cid, ctx = new_case()
    rejected(ctx, users, repair)
    assert ask(ctx, instead_of_repair=INSTEAD)[0]
    workflow.reopen_case(users["riya"], cid, "That does not help me.", wake=False)
    ok, out = ask(ctx)
    assert not ok and "PR-1 was rejected" in out                                                    # the requester turned it down
    assert ask(ctx, instead_of_repair=INSTEAD)[0]
    rejected(ctx, users, repair)
    force(cid)
    assert "PR-2 was rejected" in refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False)


def test_another_answer_opens_no_way_around_a_review_or_a_failed_live_check(new_case, users, repair, checks):  # noqa: F811
    checks(FAILED)
    cid, ctx = new_case()
    _, ap = repair(ctx)
    ok, out = ask(ctx, instead_of_repair=INSTEAD)
    assert not ok and "has not been merged" in out and not db.q1("SELECT 1 FROM audit_log WHERE action='case.other_answer'")
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    ok, out = ask(ctx, instead_of_repair=INSTEAD)
    assert not ok and "live check of PR-1 has not passed" in out
    ok, out = run(ctx, "set_status", status="resolved", reason="done", resolution="r", instead_of_repair=INSTEAD)
    assert not ok and status(cid) == "deployed"


def test_a_case_raised_by_staff_follows_the_same_rule(new_case, users, repair):  # noqa: F811
    cid, ctx = new_case(user="priya")
    rejected(ctx, users, repair)
    ok, out = run(ctx, "set_status", status="resolved", reason="done", resolution="See the ledger report.")
    assert not ok and "PR-1 was rejected" in out
    ok, out = run(ctx, "set_status", status="resolved", reason="answered", resolution="See the ledger report.", instead_of_repair=INSTEAD)
    assert ok and status(cid) == "resolved", out


def test_an_answer_without_any_repair_needs_nothing_new(new_case, users):
    for extra in ({}, {"instead_of_repair": INSTEAD}):                                              # not needed here: accepted, and no line about a repair
        cid, ctx = new_case("Calls are blocked after 7 PM.")
        ok, out = ask(ctx, resolution="This is the calling window rule.", **extra)
        assert ok, out
        assert not any("not installed" in e for e in events(cid))
        assert workflow.confirm_resolution(users["riya"], cid, "ok", wake=False)["status"] == "resolved"


def test_the_plan_is_saved_before_the_first_file_is_touched(new_case, users, repair, checks, monkeypatch):  # noqa: F811
    checks(PASSED)
    cid, ctx = new_case()
    _, ap = repair(ctx, FILES)
    copy, seen = sandbox.merge_to_prod, []

    def look(ws, changed):
        import sqlite3

        from resolver import config
        other = sqlite3.connect(config.settings.db_path)                                            # what another process would find now
        seen.append((other.execute("SELECT status FROM approvals").fetchone()[0], json.loads(other.execute("SELECT files FROM deployments").fetchone()[0])))
        other.close()
        copy(ws, changed)
    monkeypatch.setattr(sandbox, "merge_to_prod", look)
    workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    (state, files), = seen
    assert state == "approved" and [f["path"] for f in files] == list(FILES) and files[1]["before"] is None and files[0]["before"]
