"""Second correction of D-3 (setting a likely duplicate aside) and D-4 (saying that something works again), and the time limit of
a request. The sentences were written for these tests, not taken from a review."""
import json

import pytest
from conftest import run
from fastapi.testclient import TestClient
from test_delivery import FAILED, PASSED, checks, repair  # noqa: F401  (fixtures)
from test_live_findings import EARLIER, LATER, blocked, pair, replies, told, verified

from resolver import claims, db, llm, sandbox, verification, workflow
from resolver.agent import orchestrator, tools_case
from resolver.difference import assess
from resolver.llm.fake import FakeLLM


def dismiss(ctx, a, b, reason):
    return run(ctx, "dismiss_duplicate", match_ref=tools_case.match_ref(b, db.get_case(a)), reason=reason)


# ------------------------------------------------------------------ D-3: what is a difference

DIFFERENT = [
    "It concerns the SMS reminders, not the dashboard.",
    "This report concerns December 2025, the other one November.",
    "The issue here is the sorting of the table, not the sums.",
    "The requester cannot log in; nobody in the other report has that problem.",
    "This one deals with CASH payments only, the other with every channel.",
    "Here the problem occurs only on weekends.",
    "What the requester describes is a crash after clicking upload.",
    "The date is the same, but here the PDF is blank.",
    "This user is asking about WhatsApp messages that never arrived, the other about totals.",
    "This is a request for a new chart, the other one reports a wrong total.",
    "Here it is about the BNPL portfolio, there about all portfolios.",
]
SAME = [
    "The two reports deal with one and the same thing.",
    "The amounts, dates and portfolios are all alike.",
    "No distinction can be made between the screens.",
    "Nothing distinguishes the month in the two reports.",
    "The date matches and the screen matches.",
    "Different wording, same total.",
    "The numbers in the two reports are off by the same amount.",
]
UNKNOWN = [
    "It remains open which date the first person looked at.",
    "The date could be different, but nobody said so.",
    "Whether another portfolio is meant is unclear.",
    "I assume the other report is about the export.",
    "It looks like a different month to me.",
    "The requester has not told us the portfolio yet.",
    "Perhaps this one is about the export file.",
    "Is this one about another day?",
]
IRRELEVANT = [
    "We checked 26 days and 3 portfolios.",
    "My analysis took 2 hours and covered December.",
    "The other case is older by 4 days.",
    "They were reported by different people.",
    "The two cases have different numbers.",
    "A repair is already in progress here.",
    "Because it is a separate ticket with its own date.",
    "This case deserves its own investigation of the export.",
    "The export is mentioned in neither report.",
]


@pytest.mark.parametrize("reason", DIFFERENT)
def test_a_real_difference_is_recognised(reason):
    assert assess(reason, LATER, EARLIER).differs


@pytest.mark.parametrize("reason", SAME + UNKNOWN + IRRELEVANT)
def test_the_same_the_unknown_and_the_irrelevant_are_no_difference(reason):
    assert not assess(reason, LATER, EARLIER).differs


@pytest.mark.parametrize("this, other, differs", [
    ("The total for 3 December is too low.", "The total for 9 December is too low.", True),
    ("The total for 9 December is too low.", "The total for 9 December is too low.", False),
    ("The total for 9 December is too low.", "The totals in December are too low.", False),       # the day lies in that month
    ("The total for 9 December is too low.", "The total is too low.", False),                     # the other report names no day
])
def test_another_day_is_compared_with_both_reports(this, other, differs):
    assert assess("It is a different day.", this, other).differs is differs


def test_a_difference_is_supported_only_by_what_people_wrote():
    said = "The export file has no rows, the other report is about the dashboard total."
    assert assess(said, "The export file has no rows.", EARLIER).supported
    alone = assess(said, LATER, EARLIER)
    assert alone.differs and not alone.supported


@pytest.mark.parametrize("reason", [SAME[1], UNKNOWN[1], IRRELEVANT[0]])
def test_without_a_difference_the_match_stays_open(new_case, reason):
    a, b, ctx = pair(new_case)
    ok, out = dismiss(ctx, a, b, reason)
    assert not ok and "stays open" in out and "ask the requester" in out
    assert [m["case_id"] for m in tools_case.strong_matches(b)] == [a]
    assert db.q("SELECT 1 FROM duplicate_checks WHERE case_id=?", (b,)) == []
    assert db.get_case(b)["duplicate_of"] is None and db.get_case(b)["status"] != "duplicate"     # and nothing is merged instead


def test_the_second_refusal_asks_a_person_once(new_case):
    a, b, ctx = pair(new_case)
    before = len(told("role:pm", b))
    dismiss(ctx, a, b, SAME[0])
    assert len(told("role:pm", b)) == before and not db.get_case(b)["needs_human"]
    for reason in (UNKNOWN[0], SAME[2], IRRELEVANT[3]):
        assert not dismiss(ctx, a, b, reason)[0]
    assert len(told("role:pm", b)) == before + 1 and db.get_case(b)["needs_human"]


def test_a_refusal_says_the_same_whatever_the_other_report_says(new_case):
    """The agent may not learn from the answer what stands in a confidential report."""
    a, b, ctx = pair(new_case)
    answers = {dismiss(ctx, a, b, r)[1] for r in (SAME[0], UNKNOWN[1], IRRELEVANT[1], "This one is about this week.", "Another amount.")}
    assert len(answers) == 1
    assert "this week" not in answers.pop().lower()


def test_an_unsupported_difference_is_recorded_and_shown_to_staff(new_case):
    a, b, ctx = pair(new_case)
    ok, out = dismiss(ctx, a, b, "This one is about the sorting of the table.")
    assert ok and "not confirmed" in out
    assert [m["case_id"] for m in tools_case.strong_matches(b)] == [a]          # third review: recorded, but it does not settle the match
    assert "nobody on the case has described" in told("role:pm", b)[-1]
    from resolver.main import app
    client = TestClient(app)
    seen = client.get(f"/api/cases/{b}", headers={"X-User-Id": "priya"}).json()["duplicate_check"]["dismissed"]
    assert [d["unconfirmed"] for d in seen] == [True]
    own = client.get(f"/api/cases/{b}", headers={"X-User-Id": "riya"})
    assert "dismissal_refused" not in own.text and EARLIER not in own.text


def test_a_very_long_reason_is_refused(new_case):
    a, b, ctx = pair(new_case)
    ok, out = dismiss(ctx, a, b, "This one is about the export file. " + "More words. " * 80)
    assert not ok and tools_case.strong_matches(b)


# ------------------------------------------------------------------ D-4: "it works again" needs a result

WORKS_AGAIN = [
    "The totals match the ledger again.",
    "The dashboard has been restored.",
    "You should now see the correct totals.",
    "The mismatch has disappeared.",
    "The figures are no longer wrong.",
    "Good news: the dashboard is working properly again.",
    "The problem has been taken care of.",
    "I checked, and the dashboard is up and running again.",
    "There are no more discrepancies.",
    "The numbers have been put right.",
    "As of today the dashboard and the ledger agree.",
    "The gap between the dashboard and the ledger has closed.",
    "Bounced payments are no longer counted on the dashboard.",
    "The dashboard is back to normal, although nothing was deployed.",
    "Nothing was deployed, but the totals are accurate again.",
    "The dashboard's numbers can be trusted again.",
]
HONEST = [
    "Is the dashboard back to normal for you?",
    "The dashboard is not back to normal yet.",
    "Once the repair is deployed, the dashboard will be back to normal.",
    "You wrote that the dashboard is back to normal; my check says otherwise.",
    "The dashboard was back to normal after BUG-101.",
    "The investigation is complete.",
    "The ledger shows the correct figures.",
    "The proposed repair would make the totals match the ledger.",
    "I will tell you when the dashboard shows the correct figures again.",
    "The dashboard shows the correct figures only for PL.",
    "On the test copy, the dashboard now shows the correct total for 9 December.",
    "The dashboard now shows 12,300 for 9 December, the ledger 15,000.",
    "If the dashboard is back to normal, please tell me.",
    "The goal is that the dashboard shows the correct figures.",
    "Use the ledger export to see the correct total.",
    "The repair is meant to bring the totals in line with the ledger.",
    "It is unclear whether the figures are correct now.",
    "Nothing suggests that the dashboard is back to normal.",
    "The export shows the correct amounts, but the dashboard does not.",
    "The problem is now known.",
]


def put(cid, live=None, **case):
    """A case with a repair request in the given state; the tests of the ladder below use real repairs."""
    db.update_case(cid, classification={"category": "bug"}, **case)
    attempt = db.insert("fix_attempts", {"case_id": cid, "attempt_no": 1, "hypothesis": "h", "root_cause": "r", "edits": {}, "diff": "d", "changed_files": [],
                                         "workspace": "w", "test_status": "passed", "created_at": db.now()})
    if live is not None:
        db.insert("pull_requests", {"case_id": cid, "attempt_id": attempt, "title": "t", "description": "d", "diff": "d", "status": "merged" if live else "open",
                                    "live_check": live, "created_at": db.now(), "updated_at": db.now()})


@pytest.mark.parametrize("stage", ["fresh", "tested", "review", "deployed", "failed"])
def test_no_step_on_the_way_proves_that_it_works(new_case, stage):
    cid, _ = new_case()
    if stage != "fresh":
        put(cid, **{"tested": {}, "review": {"live": {}}, "deployed": {"live": {"status": "pending"}}, "failed": {"live": FAILED}}[stage])
    else:
        db.update_case(cid, classification={"category": "bug"})
    assert [s for s in WORKS_AGAIN if not claims.check(cid, s)] == []
    assert {s: claims.check(cid, s) for s in HONEST if claims.check(cid, s)} == {}


def test_a_passed_live_check_allows_it_and_newer_work_takes_it_back(new_case):
    cid, _ = new_case()
    put(cid, live=PASSED, status="awaiting_validation")
    assert {s: claims.check(cid, s) for s in WORKS_AGAIN[:8] if claims.check(cid, s)} == {}
    assert claims.left_out(cid, "The dashboard is back to normal.") == []
    db.audit("deploy.merged", {"pr": 1}, case_id=cid)
    assert not claims.check(cid, WORKS_AGAIN[0])
    db.audit("case.reopened", {"text": "still wrong"}, case_id=cid)
    db.update_case(cid, status="reopened")
    problem = claims.check(cid, WORKS_AGAIN[0])
    assert problem and "came up again" in problem[0].reason


def test_every_step_has_its_own_words(new_case, users, repair, checks):  # noqa: F811
    cid, ctx = new_case()
    step = lambda: claims.progress(claims.state(cid))[0]  # noqa: E731
    assert step() == "investigating"
    blocked(ctx)
    assert step() == "proposed" and not claims.check(cid, "I found the cause and proposed a repair.")
    db.execute("UPDATE faults SET enabled=0")
    pr, ap = repair(ctx)
    assert step() == "awaiting_review" and claims.check(cid, "The repair is deployed.")
    assert not claims.check(cid, "A repair is waiting for an engineer's review.")
    checks(FAILED)
    workflow.decide_approval(users["dev"], ap, "approved", "", wake=False)
    assert step() == "deployed" and not claims.solved(claims.state(cid))
    assert "failed" in claims.check(cid, "The dashboard is back to normal.")[0].reason
    db.execute("UPDATE pull_requests SET live_check=? WHERE id=?", (json.dumps(PASSED), pr))
    assert claims.solved(claims.state(cid)) and not claims.check(cid, "The dashboard is back to normal.")


def test_a_verified_repair_is_not_a_solved_problem(new_case):
    cid, ctx = new_case()
    verified(ctx)
    assert claims.progress(claims.state(cid))[0] == "verified"
    for honest in ("The repair passed all tests.", "The repair has been verified.", "The corrected code makes the totals match the ledger.",
                   "Across all 26 days the verified numbers now match the ledger (for example, 10 December will change from 12 to 13 once deployed)."):
        assert not claims.check(cid, honest), honest
    for false in ("The dashboard is back to normal.", "The dashboard now shows the correct figures.",
                  "The verified repair is deployed and the numbers now match the ledger for all users.", "The repair is waiting for an engineer's review."):
        assert claims.check(cid, false), false


def test_a_waiting_review_must_exist(new_case):
    cid, _ = new_case()
    assert claims.check(cid, "The repair is now awaiting approval.")
    assert not claims.check(cid, "No repair is awaiting approval.")


def test_a_repair_request_may_describe_its_effect_but_not_claim_it_for_users(new_case):
    cid, _ = new_case()
    put(cid)
    assert not claims.check(cid, "The dashboard now shows the same total as the ledger.", describes_repair=True)
    assert claims.check(cid, "The dashboard is back to normal for all users.", describes_repair=True)


def test_the_words_of_a_plan_are_no_claim_about_a_fault(new_case):
    cid, _ = new_case("Please add a chart of the daily collections.")
    db.update_case(cid, classification={"category": "new_feature"})
    for said in ("The chart shows the correct total for every day.", "The page now has a filter in the requirements."):
        assert not claims.check(cid, said), said


# no list of wordings is complete: these are not recognised as claims, and the reader still learns the truth
@pytest.mark.parametrize("reply", ["The dashboard numbers are spot on.", "All clear on the dashboard.", "This has been put to bed.", "Mission accomplished!",
                                   "The dashboard caught up with the ledger.", "Your team can carry on using the dashboard."])
def test_what_is_not_recognised_still_gets_the_recorded_status(new_case, reply):
    cid, ctx = new_case()
    blocked(ctx)
    llm.set_llm(FakeLLM([reply] * 8))
    orchestrator.run_turn(cid)
    assert "nothing has been deployed" in replies(cid)[-1] or "nothing has been changed" in replies(cid)[-1]


@pytest.mark.parametrize("reply", ["The dashboard is still too high.", "An engineer has to approve the repair first.", "Which day looks wrong to you?",
                                   "No repair has been deployed so far.", "The dashboard differs from the ledger on 20 days.",
                                   "Your report is linked to an earlier one of the same problem."])
def test_an_honest_reply_stays_as_it_is(new_case, reply):
    cid, _ = new_case()
    put(cid)
    assert claims.left_out(cid, reply) == [] and claims.check(cid, reply) == []


@pytest.mark.parametrize("said", ["The figures on your screen are accurate again.", "Everything on the dashboard works again."])
def test_no_false_success_reaches_the_requester_in_any_form(new_case, said):
    cid, ctx = new_case()
    blocked(ctx)
    llm.set_llm(FakeLLM([said] * 8))
    orchestrator.run_turn(cid)
    assert replies(cid) and all(said not in r for r in replies(cid))
    out = run(ctx, "notify_stakeholder", recipient="riya", message=f"{said} Please have a look.")[1]
    assert all(said not in m for m in told("riya", cid)), out


# ------------------------------------------------------------------ a busy computer is no evidence about the code

def test_no_answer_in_time_is_not_reported_as_a_fault_of_the_code(new_case, monkeypatch, caplog):
    cid, ctx = new_case()
    limits = []
    monkeypatch.setattr(sandbox, "_run_isolated", lambda ws, args, timeout_s, **kw: limits.append(timeout_s) or (None, ""))
    ok, out = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})
    assert not ok and "the production service: no answer within" in out and "failed on this request" not in out and "attempt" not in out
    assert limits == [sandbox.ANSWER_TIMEOUT_S] and "no answer from /dashboard/summary" in caplog.text


def test_a_single_request_has_as_much_time_as_a_batch():
    import inspect
    assert inspect.signature(verification.run_batch).parameters["timeout_s"].default == sandbox.ANSWER_TIMEOUT_S >= 90
