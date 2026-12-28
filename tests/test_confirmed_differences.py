"""Third correction of D-3: a difference that only the agent claims does not let a repair start. It counts when the people on the
case described it, or when an authorised person confirmed it."""
import os
import subprocess
import sys

import pytest
from conftest import ROOT, run
from fastapi.testclient import TestClient
from test_live_findings import EARLIER, FULL_FIX, LATER, REGRESSION_TEST, classify_bug, pair, told, verified

from resolver import claims, db, duplicates, workflow
from resolver.agent import context, tools_case
from resolver.difference import assess

INVENTED = "This one concerns sorting in the export file."


def dismiss(ctx, b, a, reason=INVENTED):
    return run(ctx, "dismiss_duplicate", match_ref=tools_case.match_ref(b, db.get_case(a)), reason=reason)


def propose(ctx):
    return run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, new_files=[REGRESSION_TEST])


def says(users, cid, text, user="riya"):
    workflow.post_message(users[user], cid, text, wake=False)


@pytest.fixture
def web():
    from resolver.main import app
    client = TestClient(app)

    def call(method, path, user, **kw):
        return client.request(method, path, headers={"X-User-Id": user}, **kw)
    return call


def pending(new_case):
    a, b, ctx = pair(new_case)
    classify_bug(ctx)
    ok, out = dismiss(ctx, b, a)
    assert ok and "not confirmed" in out, out
    return a, b, ctx


# ------------------------------------------------------------------ pending: nothing starts, everybody can see it

@pytest.mark.parametrize("reason", [
    INVENTED,
    "This one is about the downloaded export file, the other about the screen.",
    "The other report covers this week, here the requester means 3 November.",
    "Here only the BNPL portfolio is affected, not every loan.",
    "This requester cannot open the page at all: a missing permission.",
    "Here the calls start too early, it is not about amounts.",
])
def test_a_difference_nobody_described_starts_no_repair(new_case, reason):
    """These reasons used to be enough (test_a_named_difference_is_accepted). None of them stands in the report they are about."""
    a, b, ctx = pair(new_case)
    classify_bug(ctx)
    assert dismiss(ctx, b, a, reason)[0]
    assert duplicates.answers(b)[a]["standing"] == "pending"
    assert [m["case_id"] for m in tools_case.strong_matches(b)] == [a]
    ok, out = propose(ctx)
    assert not ok and "not confirmed" in out, out
    assert not db.q("SELECT 1 FROM fix_attempts WHERE case_id=?", (b,))
    assert db.get_case(b)["duplicate_of"] is None                                  # and nothing is merged instead


def test_a_prepared_repair_is_not_submitted_and_not_merged(new_case, users):
    b, ctx = new_case(LATER)
    attempt = verified(ctx)
    a, _ = new_case(EARLIER, "neha")
    duplicates.record(b, db.get_case(a), INVENTED, 0.9, True)
    ok, out = run(ctx, "open_pull_request", attempt_id=attempt, title="Repair the total", description="Counts settled payments only.")
    assert not ok and "not confirmed" in out, out
    assert not db.q("SELECT 1 FROM pull_requests WHERE case_id=?", (b,))
    workflow.decide_duplicate(users["dev"], b, a, True, "Another screen.", wake=False)
    ok, out = run(ctx, "open_pull_request", attempt_id=attempt, title="Repair the total", description="Counts settled payments only.")
    assert ok, out
    approval = db.q1("SELECT * FROM approvals WHERE case_id=? AND kind='pr_merge'", (b,))
    workflow.decide_duplicate(users["priya"], b, a, False, "It is the same total.", wake=False)
    with pytest.raises(Exception) as stop:
        workflow.decide_approval(users["dev"], approval["id"], "approved", "ok", wake=False)
    assert "not settled" in str(getattr(stop.value, "detail", stop.value))
    assert db.q1("SELECT status FROM pull_requests WHERE case_id=?", (b,))["status"] != "merged"


def test_everybody_sees_that_it_waits(new_case, web):
    a, b, ctx = pending(new_case)
    assert "Duplicate check" in told("role:pm", b)[-1] and INVENTED in told("role:pm", b)[-1]
    seen = web("GET", f"/api/cases/{b}", "priya").json()["duplicate_check"]
    assert seen["may_decide"] and not seen["open"]
    assert [(d["id"], d["standing"], d["holds"], d["unconfirmed"]) for d in seen["dismissed"]] == [(a, "pending", True, True)]
    assert "what is different here" in str(claims.status_items(b))
    assert "NOT CONFIRMED YET" in str(context.build_messages(b))
    own = web("GET", f"/api/cases/{b}", "riya").text                               # the requester learns nothing about the other case
    assert EARLIER not in own and INVENTED not in own and f"#{a}" not in own


def _in_a_new_process(code: str) -> str:
    """A real restart: another process opens the same database."""
    r = subprocess.run([sys.executable, "-c", "from resolver import config, db, duplicates, workflow\n"
                        "from resolver.agent import orchestrator, tools_case\nfrom resolver.agent.registry import ToolContext, execute\n"
                        "workflow.startup()\n" + code], cwd=ROOT, env=dict(os.environ), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_it_survives_a_restart(new_case, users):
    a, b, ctx = pending(new_case)
    ask = (f"print(duplicates.answers({b})[{a}]['standing'], len(tools_case.strong_matches({b})), "
           f"'not confirmed' in execute(ToolContext(case_id={b}, turn_id='t'), 'propose_fix', dict(hypothesis='h', root_cause='r', edits={FULL_FIX!r}))[1])")
    assert _in_a_new_process(ask) == "pending 1 True"
    workflow.decide_duplicate(users["dev"], b, a, False, "The same total.", wake=False)
    assert _in_a_new_process(ask) == "not_different 1 True"
    workflow.decide_duplicate(users["dev"], b, a, True, "Another screen after all.", wake=False)
    assert _in_a_new_process(f"print(duplicates.answers({b})[{a}]['standing'], len(tools_case.strong_matches({b})))") == "different 0"


def test_saying_it_again_changes_nothing(new_case):
    a, b, ctx = pending(new_case)
    before = len(told("role:pm", b))
    for reason in (INVENTED, "This one is about the login page.", INVENTED):
        dismiss(ctx, b, a, reason)
    assert not propose(ctx)[0]
    assert len(db.q("SELECT 1 FROM duplicate_checks WHERE case_id=?", (b,))) == 1
    assert len(told("role:pm", b)) == before + 2                                   # told about new reasons only


def test_the_question_ends_when_the_other_case_is_solved(new_case):
    a, b, ctx = pending(new_case)
    db.update_case(a, status="resolved")
    assert propose(ctx)[0]


# ------------------------------------------------------------------ confirmed by what people wrote

@pytest.mark.parametrize("said", [
    "It is about the export file: the rows are sorted in the wrong order.",
    "The dashboard is fine for me. What is wrong is the sorting in the downloaded CSV export.",
])
def test_the_requester_describes_it(new_case, users, said):
    a, b, ctx = pending(new_case)
    says(users, b, said)
    row = duplicates.answers(b)[a]
    assert row["standing"] == "different" and row["confirmed_via"] == "report"
    ok, out = propose(ctx)
    assert ok, out
    says(users, b, "Thank you.")                                                   # later messages do not take it back
    assert duplicates.answers(b)[a]["standing"] == "different"


@pytest.mark.parametrize("said", [
    "No, this is not about sorting or the export file.",
    "The export file is correct, only the screen is wrong.",
    "I do not know whether sorting in the export file is affected.",
    "Do you mean the sorting in the export file?",
    "Good morning, any news?",
    "Yes, please hurry.",
])
def test_an_answer_that_does_not_describe_it(new_case, users, said):
    a, b, ctx = pending(new_case)
    says(users, b, said)
    assert duplicates.answers(b)[a]["standing"] == "pending" and not propose(ctx)[0]


def test_a_plain_yes_answers_the_question_before_it(new_case, users):
    a, b, ctx = pending(new_case)
    db.add_message(b, "agent", "Is your report about the sorting in the export file?")
    says(users, b, "Yes")
    assert duplicates.answers(b)[a]["standing"] == "different"


def test_a_report_with_its_own_problem_can_go_on_at_once(new_case):
    a, _ = new_case(EARLIER, "neha")
    b, ctx = new_case("Dashboard collections total is lower than the finance ledger for 3 November, only in the BNPL portfolio.")
    classify_bug(ctx)
    if tools_case.strong_matches(b):
        ok, out = dismiss(ctx, b, a, "This one is about 3 November and only the BNPL portfolio.")
        assert ok and "not confirmed" not in out, out
    assert propose(ctx)[0]


def test_what_the_agent_found_out_is_no_support(new_case):
    a, b, ctx = pending(new_case)
    db.add_message(b, "agent", "Your report is about sorting in the export file.")
    run(ctx, "update_case_record", summary="Sorting in the export file is wrong.")
    assert duplicates.answers(b)[a]["standing"] == "pending"


@pytest.mark.parametrize("reason,said,supported", [
    ("This one is about 3 November.", "I mean 3 November.", True),
    ("This one is about 3 November.", "I mean 4 November.", False),
    ("Only the BNPL portfolio is affected.", "It is only wrong for BNPL.", True),
    ("This one is about sorting in the export file.", "The export file has a wrong total.", False),           # half of it
    ("This one is about the login page.", "I am unable to sign in to the dashboard.", True),
])
def test_everything_the_reason_names_has_to_be_told(reason, said, supported):
    assert assess(reason, LATER + "\n" + said, EARLIER).supported is supported


# ------------------------------------------------------------------ confirmed by an authorised person

@pytest.mark.parametrize("user,code", [("riya", 403), ("arjun", 404), ("neha", 404), ("kavita", 403), ("priya", 200), ("dev", 200), ("admin", 200)])
def test_who_may_decide(new_case, web, user, code):
    a, b, ctx = pair(new_case, first="arjun")
    classify_bug(ctx)
    dismiss(ctx, b, a)
    r = web("POST", f"/api/cases/{b}/duplicate-check", user, json={"other": a, "different": True, "comment": "Another screen."})
    assert r.status_code == code or code in (403, 404) and r.status_code in (403, 404), r.text
    assert propose(ctx)[0] is (code == 200)


def test_staff_confirm_and_the_work_goes_on(new_case, web):
    a, b, ctx = pending(new_case)
    r = web("POST", f"/api/cases/{b}/duplicate-check", "priya", json={"other": a, "different": True, "comment": "SECRET comment"})
    assert r.json() == {"ok": True, "standing": "different"}
    row = duplicates.answers(b)[a]
    assert (row["confirmed_via"], row["confirmed_by"], row["comment"]) == ("staff", "priya", "SECRET comment")
    own = web("GET", f"/api/cases/{b}", "riya").text
    assert "confirmed that this is a different problem" in own and "SECRET" not in own and f"#{a}" not in own
    assert db.get_case(a)["duplicate_of"] is None and db.get_case(b)["duplicate_of"] is None
    assert propose(ctx)[0]
    assert web("POST", f"/api/cases/{b}/duplicate-check", "dev", json={"other": a, "different": True}).status_code == 409


def test_after_a_no_only_a_person_can_change_it(new_case, users, web):
    a, b, ctx = pending(new_case)
    assert web("POST", f"/api/cases/{b}/duplicate-check", "dev", json={"other": a, "different": False}).json()["standing"] == "not_different"
    dismiss(ctx, b, a, "This one is about the login page.")
    says(users, b, "It is about sorting in the export file.")
    dismiss(ctx, b, a)
    assert duplicates.answers(b)[a]["standing"] == "not_different" and not propose(ctx)[0]
    assert db.get_case(b)["duplicate_of"] is None                                  # "not different" links nothing
    assert web("POST", f"/api/cases/{b}/duplicate-check", "priya", json={"other": a, "different": True}).status_code == 200
    assert propose(ctx)[0]


def test_only_a_real_question_can_be_answered(new_case, web):
    a, b, ctx = pair(new_case)
    c, _ = new_case("Please add a dark theme.", "neha")
    assert web("POST", f"/api/cases/{b}/duplicate-check", "priya", json={"other": c, "different": True, "comment": "a b c"}).status_code == 404
    assert web("POST", f"/api/cases/{b}/duplicate-check", "priya", json={"other": 999, "different": True}).status_code == 404
    assert web("POST", f"/api/cases/{b}/duplicate-check", "priya", json={"other": a, "different": True}).status_code == 409    # no reason at all yet
    assert web("POST", f"/api/cases/{b}/duplicate-check", "priya", json={"other": a, "different": True, "comment": "It is another screen."}).status_code == 200
    db.update_case(b, status="closed")
    assert web("POST", f"/api/cases/{b}/duplicate-check", "priya", json={"other": a, "different": False}).status_code == 409


# ------------------------------------------------------------------ no way around it

def test_linking_and_reopening_is_a_dismissal_too(new_case):
    a, b, ctx = pair(new_case)
    classify_bug(ctx)
    assert run(ctx, "mark_duplicate", match_ref=tools_case.match_ref(b, db.get_case(a)), rationale="Both report the same dashboard total.")[0]
    ok, out = run(ctx, "set_status", status="reopened", reason=INVENTED)
    assert ok, out
    assert db.get_case(b)["duplicate_of"] is None and duplicates.answers(b)[a]["standing"] == "pending"
    classify_bug(ctx)
    assert not propose(ctx)[0]


@pytest.mark.parametrize("change", ["title", "summary_here", "summary_there"])
def test_new_descriptions_do_not_hide_a_match(new_case, change):
    a, b, ctx = pair(new_case)
    classify_bug(ctx)
    long = " ".join(f"investigated detail{i} component{i}" for i in range(120))
    if change == "title":
        run(ctx, "update_case_record", title="Sorting order of the CSV export download is wrong in the browser")
    else:
        db.update_case(b if change == "summary_here" else a, summary=long)
    assert [m["case_id"] for m in tools_case.strong_matches(b)] == [a] and not propose(ctx)[0]


def test_many_solved_reports_do_not_hide_the_open_one(new_case):
    a, _ = new_case(EARLIER, "neha")
    db.update_case(a, status="investigating")
    for _ in range(6):
        c, _ = new_case(LATER, "neha")
        db.update_case(c, status="closed")
    b, _ = new_case(LATER, "riya")
    assert [m["case_id"] for m in tools_case.strong_matches(b)] == [a]


# ------------------------------------------------------------------ confidential cases and older databases

def test_the_answer_is_the_same_for_a_confidential_match(new_case):
    """The agent may not learn from it what the hidden report says."""
    answers = set()
    for first in ("neha", "riya"):                                                 # hidden from this case's audience, and visible
        a, _ = new_case(EARLIER, first)
        b, ctx = new_case(LATER)
        for m in [m for m in tools_case.strong_matches(b) if m["case_id"] != a]:
            db.update_case(m["case_id"], status="closed")
        ok, out = dismiss(ctx, b, a)
        assert ok and EARLIER not in out
        answers.add(out)
        db.update_case(a, status="closed")
        db.update_case(b, status="closed")
    assert len(answers) == 1


@pytest.mark.parametrize("score,described,held", [(0.9, False, True), (None, False, True), (0.9, True, False), (0.05, False, False)])
def test_rows_of_an_older_version(new_case, users, score, described, held):
    """Older versions kept only the reason and the similarity. The rows stay as they are and are judged by the same rule."""
    a, b, ctx = pair(new_case)
    classify_bug(ctx)
    if described:
        says(users, b, "It is about the sorting in the export file.")
    db.insert("duplicate_checks", {"case_id": b, "other_case_id": a, "score": score, "reason": INVENTED, "decided_by": "agent", "created_at": db.now()})
    assert propose(ctx)[0] is not held
    kept = db.q1("SELECT reason, decided_by FROM duplicate_checks WHERE case_id=?", (b,))
    assert kept == {"reason": INVENTED, "decided_by": "agent"}


def test_an_older_table_gets_the_new_columns(new_case):
    names = ["needs_confirmation", "decision", "confirmed_via", "confirmed_by", "confirmed_at", "comment"]
    a, b, ctx = pair(new_case)
    db.insert("duplicate_checks", {"case_id": b, "other_case_id": a, "score": 0.9, "reason": INVENTED, "decided_by": "agent", "created_at": db.now()})
    for n in names:
        db.execute(f"ALTER TABLE duplicate_checks DROP COLUMN {n}")
    db.init_db()
    assert set(names) <= {r["name"] for r in db.q("PRAGMA table_info(duplicate_checks)")}
    assert duplicates.answers(b)[a]["standing"] == "pending"


def test_a_follow_up_can_wait_for_it(new_case):
    a, b, ctx = pending(new_case)
    from resolver.agent.tools_product import waiting_for
    assert "same problem" in str(waiting_for(b))
