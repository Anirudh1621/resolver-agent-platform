"""Fifth correction (V05): what the independent review of V04 found, with the related paths found while fixing it.
The sentences and records here were written for these tests.

1. One policy for what a requester reads (resolver/presentation.py): technical proposals are staff evidence, the requester gets
   the recorded status; model texts are read as a reply is, on the case page, the report, the case file and the activity.
2. An amount vouched for as exact or final needs something recorded that shows it (claims.py).
3. A reset of the sample service takes deployed repairs out, and a confirmation asked about them is refused (delivery.py).
4. Source lines are counted the same way by every tool (sandbox.text_lines).
5. Rescoring finds each completed result's own evidence, with real databases (evals/rescore.py)."""
import json
import re
import sqlite3

import pytest
from conftest import run
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_bug_resolution import FULL_FIX
from test_delivery import PASSED, SCREEN, checks, real_repair, refused, repair  # noqa: F401  (fixtures)
from test_live_findings import classify_bug
from test_reader_statements import answer

from resolver import confirmation, config, db, delivery, presentation, sandbox, workflow
from resolver.agent.context import render_case_file
from resolver.agent.registry import ToolContext, figure_lines
from resolver.main import app

BAD = "The mismatch has shrunk to nothing."


def get(cid, user, suffix=""):
    with TestClient(app) as c:
        r = c.get(f"/api/cases/{cid}{suffix}", headers={"X-User-Id": user})
    assert r.status_code == 200, r.text
    return r


# ------------------------------------------------------------------ 1. the requester's view and the staff's evidence

def test_a_requester_reads_the_status_of_a_repair_and_staff_read_the_proposal(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis=f"Wrong filter. {BAD}", root_cause="The filter counts bounced payments.", edits=FULL_FIX)
    assert ok, out
    staff, mine = get(cid, "dev").json(), get(cid, "riya").json()
    sa, ra = staff["attempts"][0], mine["attempts"][0]
    assert BAD in sa["hypothesis"] and sa["root_cause"] and sa["diff"] and not sa.get("staff_only")          # staff evidence is complete
    assert ra["staff_only"] and ra["hypothesis"] == ra["root_cause"] == ra["diff"] == ra["test_output"] == ""
    assert ra["status_text"].startswith("Repair attempt #1:") and "changes nothing in the live service" in ra["status_text"]
    assert (ra["id"], ra["attempt_no"], ra["test_status"], ra["changed_files"]) == (sa["id"], sa["attempt_no"], sa["test_status"], sa["changed_files"])
    assert BAD in db.q1("SELECT hypothesis FROM fix_attempts WHERE case_id=?", (cid,))["hypothesis"]           # nothing stored changed
    note = next(m["content"] for m in mine["messages"] if m["content"].startswith("Fix attempt #1"))
    assert BAD not in note and "Wrong filter" not in note and "Hypothesis" not in note                  # the proposal is staff evidence here too
    assert note.startswith("Fix attempt #1 prepared in an isolated workspace (") and note.endswith(presentation.STAFF_ONLY)
    assert any(BAD in m["content"] for m in staff["messages"])
    report = get(cid, "riya", "/report.md").text
    assert BAD not in report and "Repair attempt #1:" in report and "```diff" not in report
    assert BAD in get(cid, "dev", "/report.md").text and "```diff" in get(cid, "dev", "/report.md").text
    file = get(cid, "riya", "/context").text
    assert BAD not in file and "## Fix attempts" in file and presentation.STAFF_ONLY in file
    assert BAD in get(cid, "dev", "/context").text and BAD in render_case_file(cid)                            # the agent's file is unchanged


def test_a_repair_note_of_an_older_version_shows_a_requester_no_hypothesis_even_a_harmless_one(new_case):
    """Found by reading the saved Stage 1 databases through the requester view: an ordinary hypothesis in a timeline note passed
    the reply check, although the fix tab keeps the same hypothesis for staff."""
    cid, _ = new_case()
    plain = "Fix attempt #2 prepared in an isolated workspace (collections_app/report (old).py, tests/test_report.py). " \
            "Hypothesis: The weekly query counts loans instead of payments.\nA second line of the proposal."
    other = db.add_message(cid, "event", "Fix attempt prepared without a hypothesis line.", author_id="agent")
    note = db.add_message(cid, "event", plain, author_id="agent")
    said = db.add_message(cid, "agent", "Fix attempt #2 prepared in an isolated workspace (a.py). Hypothesis: counted twice.")
    mine = {m["id"]: m["content"] for m in get(cid, "riya").json()["messages"]}
    assert mine[note] == "Fix attempt #2 prepared in an isolated workspace (collections_app/report (old).py, tests/test_report.py). " \
                         + presentation.STAFF_ONLY
    assert mine[other] == "Fix attempt prepared without a hypothesis line."                     # other notes stay as written
    assert "counted twice" in mine[said]                                                        # a reply was checked when it was sent
    assert {m["id"]: m["content"] for m in get(cid, "dev").json()["messages"]}[note] == plain
    report = get(cid, "riya", "/report.md").text
    assert "counts loans instead of payments" not in report and "second line" not in report
    assert "counts loans instead of payments" in get(cid, "dev", "/report.md").text


def test_every_follow_up_stays_on_the_requester_page_without_the_unsupported_words(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    for hours, reason in ((24, f"Check with Riya. {BAD}"), (48, BAD)):
        ok, out = run(ctx, "schedule_followup", in_hours=hours, reason=reason)
        assert ok, out
    staff, mine = get(cid, "dev").json(), get(cid, "riya").json()
    assert [(f["id"], f["due_at"], f["status"]) for f in mine["followups"]] == [(f["id"], f["due_at"], f["status"]) for f in staff["followups"]]
    assert [f["reason"] for f in mine["followups"]] == ["Check with Riya.", "A follow-up check is planned."]
    assert all(BAD in f["reason"] for f in staff["followups"])
    assert BAD not in json.dumps(mine["activity"]) and BAD in json.dumps(staff["activity"])
    assert sum(a["action"] == "tool.schedule_followup" for a in mine["activity"]) == 2                       # the steps stay visible
    row = next(a for a in mine["activity"] if a["action"] == "tool.schedule_followup")
    assert "followup_id" in json.dumps(row["details"]["result"])                                             # ids and times stay
    file = get(cid, "riya", "/context").text
    assert "## Pending follow-ups" in file and "A follow-up check is planned." in file and BAD not in file
    due = db.add_message(cid, "event", f"[FOLLOW-UP DUE] Check with Riya whether the totals still differ. {BAD}", author_id="system")
    gone = db.add_message(cid, "event", f"[FOLLOW-UP DUE] {BAD}", author_id="system")
    shown = {m["id"]: m["content"] for m in get(cid, "riya").json()["messages"]}
    assert shown[due] == "[FOLLOW-UP DUE] Check with Riya whether the totals still differ."
    assert shown[gone] == "[FOLLOW-UP DUE] " + presentation.NOT_SHOWN                          # the note stays, marked
    assert {m["id"]: m["content"] for m in get(cid, "dev").json()["messages"]}[gone] == f"[FOLLOW-UP DUE] {BAD}"


def test_records_written_by_older_versions_are_covered_and_staff_keep_the_description(new_case, users):
    cid, ap = real_repair(new_case)
    pr = db.q1("SELECT * FROM pull_requests WHERE case_id=?", (cid,))
    described = f"Changes the dashboard filter so that bounced payments are left out. {BAD}"
    title = "The dashboard total counts bounced payments."
    db.execute("UPDATE pull_requests SET title=?, description=? WHERE id=?", (f"{title} {BAD}", described, pr["id"]))
    db.execute("UPDATE approvals SET summary=? WHERE id=?", (f"Merge the repair. {BAD}", ap))
    staff, mine = get(cid, "dev").json(), get(cid, "riya").json()
    sp, rp = staff["pull_requests"][0], mine["pull_requests"][0]
    assert sp["description"] == described and sp["diff"] and sp["title"] == f"{title} {BAD}"                  # D-6: kept for staff
    assert rp["staff_only"] and rp["diff"] == "" and rp["description"] == presentation.request_status(pr)
    assert rp["title"] == title and rp["status"] == sp["status"]
    db.execute("UPDATE pull_requests SET title=? WHERE id=?", (BAD, pr["id"]))
    assert get(cid, "riya").json()["pull_requests"][0]["title"] == f"Repair request PR-{pr['id']}"       # nothing left: a neutral name
    assert BAD not in json.dumps(mine["approvals"]) and BAD in json.dumps(staff["approvals"])
    assert BAD not in get(cid, "riya", "/report.md").text and described in get(cid, "dev", "/report.md").text


def test_the_answer_to_confirm_is_the_same_for_every_reader_and_still_confirms(new_case, users):
    cid, ap = real_repair(new_case)
    assert workflow.decide_approval(users["dev"], ap, "approved", "ok", wake=False)["case_status"] == "awaiting_validation"
    staff, mine = get(cid, "dev").json(), get(cid, "riya").json()
    assert mine["to_confirm"] == staff["to_confirm"] and mine["to_confirm"]["version"] == confirmation.asked(cid)["version"]
    assert mine["case"]["resolution"] == staff["case"]["resolution"]
    with TestClient(app) as c:
        r = c.post(f"/api/cases/{cid}/confirm", headers={"X-User-Id": "riya"}, json={"text": "ok", "version": mine["to_confirm"]["version"]})
    assert r.status_code == 200, r.text
    assert db.get_case(cid)["status"] == "resolved"


def test_the_case_list_the_ticket_board_and_the_dashboard_follow_the_same_policy(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    finding = "The dashboard total counts bounced payments."
    db.update_case(cid, summary=f"{finding} {BAD}")                                      # stored by an older version, unchecked
    db.insert("tickets", {"case_id": cid, "kind": "ops_task", "title": f"{finding} {BAD}", "description": BAD, "assignee_role": "engineer",
                          "blocked_reason": BAD, "created_at": db.now(), "updated_at": db.now()})
    db.audit("case.status", {"from": "investigating", "to": "investigating", "reason": BAD}, case_id=cid, actor_type="agent", actor_id="agent")
    with TestClient(app) as c:
        def read(path, user):
            r = c.get(path, headers={"X-User-Id": user})
            assert r.status_code == 200, r.text
            return r.json()
        mine = next(x for x in read("/api/cases", "riya") if x["id"] == cid)
        assert mine["summary"] == finding
        assert BAD in next(x for x in read("/api/cases", "dev") if x["id"] == cid)["summary"]
        board = [t for t in read("/api/tickets", "riya") if t["case_id"] == cid]
        assert len(board) == 1 and board[0]["title"] == finding and BAD not in json.dumps(board)
        assert BAD in json.dumps([t for t in read("/api/tickets", "dev") if t["case_id"] == cid])
        assert BAD not in json.dumps(read("/api/overview", "riya")["activity"])
        assert BAD in json.dumps(read("/api/overview", "dev")["activity"])


def test_what_was_read_stays_visible_and_the_figure_index_is_internal(new_case):
    cid, ctx = new_case()
    ok, out = run(ctx, "query_database", sql="SELECT * FROM payments LIMIT 200")
    assert ok and len(out) > 1500
    mine = next(a for a in get(cid, "riya").json()["activity"] if a["action"] == "tool.query_database")
    staff = next(a for a in get(cid, "dev").json()["activity"] if a["action"] == "tool.query_database")
    assert "payments" in json.dumps(mine["details"]["args"]) and mine["details"]["result"] == staff["details"]["result"]
    assert "figures" not in mine["details"] and staff["details"]["figures"]


# ------------------------------------------------------------------ 2. amounts vouched for

def test_an_exact_amount_needs_a_record_that_shows_it(new_case, users):
    said = "The dashboard shows the exact amount of ₹75,000."
    cid, ctx = new_case()
    classify_bug(ctx)
    assert said not in answer(cid, said)
    cid, ctx = new_case()
    classify_bug(ctx)
    workflow.post_message(users["riya"], cid, "For 9 December the dashboard shows 75,000.", wake=False)
    assert said in answer(cid, said)


@pytest.mark.parametrize("said", ["For 9 December the dashboard shows 4,10,250 and the ledger 3,98,000.",
                                  "The correct total for that day would be about ₹3,17,400.", "The difference is ₹750.",
                                  "Is the exact amount ₹75,000?", "If the ledger is right, the actual total is ₹3,17,400."])
def test_a_reported_estimated_or_asked_amount_stays(new_case, said):
    cid, ctx = new_case()
    classify_bug(ctx)
    assert said in answer(cid, said)


def test_a_figure_read_beyond_the_stored_beginning_counts(new_case):
    """Changed in V06 (review of V05): the V05 version took any number of 4 to 9 digits after the stored beginning, which can be
    a row id, and expected it to support an amount. Now the figure is a real amount (the `amount` column) that only the part after
    the first 1,500 characters holds; an id from that part does not support an amount, and neither does a figure nobody read."""
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "query_database", sql="SELECT id, loan_id, amount, paid_at, status, channel FROM payments ORDER BY id LIMIT 200")
    assert ok
    stored = db.q1("SELECT details FROM audit_log WHERE case_id=? AND action='tool.query_database'", (cid,))["details"]
    head, rows = stored["result"], [line.split(" | ") for line in out.split("\n")[1:] if line.count(" | ") == 5]
    late = next(r for r in rows if f" {r[2]} " not in head and f" {r[2]}\n" not in head and sum(x[2] == r[2] for x in rows) == 1)
    amount = f"₹{int(float(late[2])):,}" if float(late[2]).is_integer() else f"₹{late[2]}"
    assert f"The exact amount is {amount}." in answer(cid, f"The exact amount is {amount}.")
    numeric_id = next(n for r in rows for n in re.findall(r"\d{3,}", r[0]) if n not in head and n not in {x[2].split(".")[0] for x in rows})
    assert f"₹{numeric_id}" not in answer(cid, f"The exact amount is ₹{numeric_id}.")
    assert "₹98765432" not in answer(cid, "The exact amount is ₹98765432.")


def test_figure_lines_keep_what_stands_next_to_a_figure():
    text = "intro\n2026-12-09 | P1 | 3,29,700\nno figure here\n" + "\n".join(f"row {i} 12345" for i in range(150))
    lines = figure_lines(text)
    assert lines[0] == "2026-12-09 | P1 | 3,29,700" and len(lines) == 100 and "no figure here" not in lines


# ------------------------------------------------------------------ 3. a reset takes deployed repairs out

def _stale(new_case, users):
    cid, ap = real_repair(new_case)
    assert workflow.decide_approval(users["dev"], ap, "approved", "ok", wake=False)["case_status"] == "awaiting_validation"
    return cid, confirmation.asked(cid)["version"]


@pytest.mark.parametrize("path", ["button", "http", "message"])
def test_after_a_reset_an_earlier_confirmation_is_refused_on_every_path(new_case, users, path):
    cid, version = _stale(new_case, users)
    if path == "message":
        workflow.post_message(users["riya"], cid, "Yes, the numbers are right now. It is solved.", wake=False, version=version)
        mid = db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=? AND author_id='riya'", (cid,))["id"]
    asked = len(db.q("SELECT id FROM audit_log WHERE case_id=? AND action='case.status' AND json_extract(details, '$.to')='awaiting_validation'", (cid,)))
    delivery.reset_production(users["admin"])
    if path == "button":
        refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False, version=version)
    elif path == "http":
        with TestClient(app) as c:
            r = c.post(f"/api/cases/{cid}/confirm", headers={"X-User-Id": "riya"}, json={"text": "ok", "version": version})
        assert r.status_code == 409, r.text
    else:
        ok, out = run(ToolContext(case_id=cid, turn_id="t"), "set_status", status="resolved", reason="The requester confirmed it.",
                      confirmation_message_id=mid)
        assert not ok and ("nothing to confirm" in out or "awaiting_validation" in out), out
    case = db.get_case(cid)
    assert case["status"] == "fixing" and case["confirmed_by"] is None and case["needs_human"]
    pr = db.q1("SELECT * FROM pull_requests WHERE case_id=?", (cid,))
    assert pr["status"] == "reverted" and pr["live_check"]["status"] == "passed" and pr["live_check"]["reverted_at"]   # history kept
    assert len(db.q("SELECT id FROM audit_log WHERE case_id=? AND action='case.status' AND json_extract(details, '$.to')='awaiting_validation'", (cid,))) == asked
    assert db.q1("SELECT 1 FROM audit_log WHERE case_id=? AND action='deploy.reverted'", (cid,))
    assert get(cid, "riya").json()["to_confirm"] is None


def test_a_reset_reverts_every_deployed_repair_and_gives_back_an_interrupted_one(new_case, users, repair, checks, monkeypatch):  # noqa: F811
    checks(PASSED)
    cases = []
    for _ in range(2):
        cid, ctx = new_case()
        _, ap = repair(ctx)
        assert workflow.decide_approval(users["dev"], ap, "approved", "ok", wake=False)["case_status"] == "awaiting_validation"
        cases.append((cid, ctx, confirmation.asked(cid)["version"]))
    cut, cut_ctx = new_case()
    pr, ap = repair(cut_ctx)
    with monkeypatch.context() as m:                      # the deployment stops half way
        m.setattr(delivery, "_record_merge", lambda *a: (_ for _ in ()).throw(RuntimeError("stopped")))
        with pytest.raises(RuntimeError):
            workflow.decide_approval(users["dev"], ap, "approved", "ok", wake=False)
    assert delivery.unfinished(cut)
    delivery.reset_production(users["admin"])
    assert not delivery.unfinished() and db.q1("SELECT status FROM approvals WHERE id=?", (ap,))["status"] == "pending"
    assert db.q1("SELECT status FROM pull_requests WHERE id=?", (pr,))["status"] == "open"
    for cid, _, version in cases:
        assert db.get_case(cid)["status"] == "fixing"
        assert {p["status"] for p in db.q("SELECT status FROM pull_requests WHERE case_id=?", (cid,))} == {"reverted"}
        refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False, version=version)
    # a new repair after the reset is asked about and can be confirmed; the old question still cannot
    cid, ctx, old = cases[0]
    _, ap = repair(ctx)
    assert workflow.decide_approval(users["dev"], ap, "approved", "ok", wake=False)["case_status"] == "awaiting_validation"
    new = confirmation.asked(cid)["version"]
    assert new != old
    refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False, version=old)
    assert workflow.confirm_resolution(users["riya"], cid, "ok", wake=False, version=new)["status"] == "resolved"


def test_a_removed_repair_is_not_checked_again_and_is_named_as_removed(new_case, users, repair, checks):  # noqa: F811
    ran = checks(PASSED)
    cid, ctx = new_case()
    _, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "approved", "ok", wake=False)
    with TestClient(app) as c:
        assert c.post("/api/admin/reset-sandbox", headers={"X-User-Id": "admin"}).status_code == 200
    before = list(ran)
    with pytest.raises(HTTPException):
        workflow.check_live_again(users["dev"], cid, wake=False)
    assert ran == before and delivery.merged_repair(cid) is None
    assert "removed from production" in (delivery.undelivered(cid) or "")
    from resolver.agent import orchestrator
    assert "NOT installed now" in orchestrator._work_facts(cid) and "PR-1 [reverted]" in render_case_file(cid)


# ------------------------------------------------------------------ 4. one way of counting lines

@pytest.mark.parametrize("text,lines,ends", [
    ("", [], []), ("a", ["a"], ["a"]), ("a\n", ["a"], ["a\n"]), ("a\r\nb\r\n", ["a", "b"], ["a\r\n", "b\r\n"]),
    ("a\n\nb", ["a", "", "b"], ["a\n", "\n", "b"]), ("\n\n", ["", ""], ["\n", "\n"]),
    ("x\u2028y\fz\n2", ["x\u2028y\fz", "2"], ["x\u2028y\fz\n", "2"]), ("a\rb\n", ["a\rb"], ["a\rb\n"]),
])
def test_text_lines(text, lines, ends):
    assert sandbox.text_lines(text) == lines and sandbox.text_lines(text, keepends=True) == ends
    assert "".join(sandbox.text_lines(text, keepends=True)) == text


def test_reading_searching_and_the_diff_agree_on_every_line(new_case):
    _, ctx = new_case()
    path = "collections_app/columns.py"
    body = "one = 1\r\n\r\ntwo = 'a\u2028b\fc'\r\n\r\nTARGET = 3\r\nlast = 4"            # CRLF, blank lines, no final line break
    (sandbox.ensure_prod() / path).write_bytes(body.encode("utf-8"))
    ok, found = run(ctx, "search_code", pattern="TARGET")
    assert ok and f"{path}:5:" in found, found
    ok, page = run(ctx, "read_source_file", path=path, start_line=5, end_line=6)
    assert ok and "TARGET = 3" in page and "last = 4" in page and "two" not in page, page
    ok, page = run(ctx, "read_source_file", path=path, start_line=3, end_line=3)
    assert ok and "a\u2028b\fc" in page and "TARGET" not in page, page
    ok, page = run(ctx, "read_source_file", path=path, start_line=7)
    assert not ok or "TARGET" not in page, page                                       # beyond the end: nothing of the file
    diff = sandbox.render_diff(body, body.replace("TARGET = 3", "TARGET = 30"), "a", "b")
    head = re.search(r"^@@ -(\d+)", diff, re.M)
    old_no, lines = int(head[1]), diff[head.end():].split("\n")[1:]
    for line in lines:                                                                  # count the old side down to the change
        if line.startswith("-TARGET"):
            break
        old_no += not line.startswith("+")
    assert old_no == 5, diff


# ------------------------------------------------------------------ 5. rescoring with real databases

def _evidence(folder, name):
    """An evidence folder holding a copy of a real platform database."""
    (folder / name / "prod").mkdir(parents=True)
    src = sqlite3.connect(config.settings.db_path)
    dst = sqlite3.connect(folder / name / "resolver.db")
    src.backup(dst)
    src.close()
    dst.close()
    return name


V2 = {"group": "outcome", "check": "the saved v2 check", "passed": False}


def test_rescoring_a_batch_scores_each_completed_result_with_its_own_evidence(tmp_path, new_case):
    from evals import rescore
    cid, ctx = new_case()
    classify_bug(ctx)
    ids = list(rescore.specs())[:3]
    batch = tmp_path / "runs" / "batch"
    done = [_evidence(batch, f"eval-{ids[0]}-aa11"), _evidence(batch, f"eval-{ids[1]}-bb22")]
    _evidence(batch, f"eval-{ids[0]}-zz99")                                           # an interrupted attempt of the same scenario
    (batch / "batch.json").write_text(json.dumps({"results": [
        {"id": ids[0], "evidence": done[0], "passed": True, "score": "9/9", "checks": [V2], "complete": True},
        {"id": ids[1], "evidence": done[1], "passed": False, "score": "3/9", "checks": [], "complete": True},
        {"id": ids[2], "evidence": f"eval-{ids[2]}-gone", "passed": True, "checks": [], "complete": True}],
        "interrupted": [{"id": ids[0]}]}), encoding="utf-8")
    problems = []
    got = rescore.rescore(tmp_path / "runs", problems)
    assert [(g["id"], g["v2_passed"], g["v2_score"]) for g in got] == [(ids[0], True, "9/9"), (ids[1], False, "3/9")]
    assert any(c["check"] == V2["check"] and c["result"] == "fail" for c in got[0]["checks"]) and V2["check"] in json.dumps(got[0]["failed"])
    assert not any(c["check"] == V2["check"] for c in got[1]["checks"])
    assert any("eval-" + ids[0] + "-zz99" in p and "interrupted" in p for p in problems)
    assert any(ids[2] in p and "missing" in p for p in problems) and len(problems) == 2
    assert "## Evidence that was not scored or not matched" in rescore.markdown(got, problems)


def test_rescoring_reports_duplicate_and_ambiguous_results(tmp_path, new_case):
    from evals import rescore
    cid, ctx = new_case()
    ids = list(rescore.specs())[:2]
    batch = tmp_path / "b" / "batch"
    one = _evidence(batch, f"eval-{ids[0]}-aa11")
    (batch / "batch.json").write_text(json.dumps({"results": [
        {"id": ids[0], "evidence": one, "passed": True, "checks": [V2]}, {"id": ids[0], "evidence": one, "passed": False, "checks": []}]}),
        encoding="utf-8")
    legacy = tmp_path / "b" / "runs" / "20261201"
    (legacy / ids[1]).mkdir(parents=True)
    (legacy / ids[1] / "result.json").write_text(json.dumps({"results": [{"id": ids[1], "passed": True, "checks": [V2]},
                                                                          {"id": ids[1], "passed": False, "checks": []}]}), encoding="utf-8")
    _evidence(legacy / ids[1] / "tmp", f"eval-{ids[1]}-cc33")
    problems = []
    got = rescore.rescore(tmp_path / "b", problems)
    assert [g["id"] for g in got] == [ids[1]] and not any(c["check"] == V2["check"] for c in got[0]["checks"])
    assert any("2 results for " + ids[0] in p for p in problems) and any("2 results that could be its own" in p for p in problems)


def test_rescoring_a_single_saved_run_matches_its_result_by_evidence_name(tmp_path, new_case):
    from evals import rescore
    new_case()
    sid = list(rescore.specs())[0]
    run_dir = tmp_path / "runs" / "20261202" / sid
    name = _evidence(run_dir / "tmp", f"eval-{sid}-dd44")
    other = _evidence(run_dir / "tmp", f"eval-{sid}-ee55")
    run_dir.joinpath("result.json").write_text(json.dumps({"results": [
        {"id": sid, "evidence": name, "passed": True, "score": "1/1", "checks": [V2]},
        {"id": sid, "evidence": other, "passed": False, "score": "0/1", "checks": []}]}), encoding="utf-8")
    problems = []
    got = rescore.rescore(tmp_path / "runs", problems)
    assert sorted((g["v2_passed"], any(c["check"] == V2["check"] for c in g["checks"])) for g in got) == [(False, False), (True, True)]
    assert problems == []
