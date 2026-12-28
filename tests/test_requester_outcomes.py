"""Fourth correction of D-4: outcomes come from the records, whatever form the sentence has that tells one. The sentences were written for
these tests; the reviewer's are in test_v03_requester_outcomes.py."""
import json

import pytest
from conftest import run
from fastapi.testclient import TestClient
from test_claims_and_differences import put
from test_delivery import PASSED
from test_live_findings import FULL_FIX, classify_bug, replies
from test_reader_statements import answer

from resolver import claims, db, llm, workflow
from resolver.agent import orchestrator
from resolver.llm.fake import FakeLLM
from resolver.main import app

LOGIN = "Agents cannot log in to the dialer."
REMINDERS, EXPORT, NAMES = ("Customers are not receiving WhatsApp reminders since Monday.", "The export crashes when I open a large file.",
                            "Our customer list shows names twice and is very slow.")
# Each has a harmless form (a request, a plan, a calculation, a figure, a denial, a report of work), and each says that the problem is over.
OUTCOMES = [
    (None, "Please pass the figures on to your manager."), (None, "Cancelled payments are filtered out of the total."), (None, "There is no gap between the two totals any more."),
    (None, "The mismatch has shrunk to nothing."), (None, "The error has left the building."), (None, "The daily total counts only cleared payments."),
    (None, "We adjusted the dashboard this morning."), (None, "You may present these numbers tomorrow."), (None, "Everyone will see accurate totals after a refresh."),
    (None, "It is a pleasure to announce a complete turnaround."), (None, "Each of the 26 days is accurate."), (None, "The patch did its job."),
    (REMINDERS, "All waiting messages were delivered."), (REMINDERS, "Nobody is left out any more."), (REMINDERS, "The outage ended at noon."),
    (EXPORT, "The export opens big files without a crash."), (EXPORT, "You can open files of any size."), (EXPORT, "The crash is a thing of the past."),
    (LOGIN, "Every agent can log in."), (REMINDERS, "The borrowers received the reminders this morning."), (None, "No figure on the page needs a correction."),
    (NAMES, "Every customer is listed once."), (NAMES, "The list loads within a second."), (NAMES, "The list is free of duplicates."),
]
EXPLANATIONS = [
    (None, "The dashboard counts cancelled payments, and the ledger leaves them out."), (None, "The difference is largest at the end of the month."),
    (None, "The error comes from the way the page groups the days."), (None, "On 9 December the gap is 45,000 rupees."), (None, "There is no filter for cancelled payments in the calculation."),
    (None, "If the engineer approves the change, the total will leave out cancelled payments."), (None, "Please send me a screenshot of the page."),
    (None, "Please do not pass the figures on yet."), (None, "You can use the ledger export until then."), (None, "I found no error in the logs."), (None, "The correct total for that day would be 3,17,400."),
    (REMINDERS, "Reminders are sent by a job that runs at 10 am."), (REMINDERS, "The provider rejects every message because of the template."), (REMINDERS, "Compliance has to approve a new template first."),
    (EXPORT, "The export loads the whole file into memory."), (EXPORT, "Smaller files open normally."), (EXPORT, "Could you split the file into two parts for now?"),
    (None, "The totals are 2.5 % too low."), (None, "The warning says that the cache is old."), (None, "Finance expects the corrected report by Friday."),
    (LOGIN, "Agents with the old password can still log in."), (LOGIN, "If the setting is restored, agents will log in as before."),
    (None, "The ledger is the source of truth, and the final dashboard numbers will match it."),
    (NAMES, "Customers with two loans appear twice."), (NAMES, "The page asks the database once for every customer."), (NAMES, "Do you want one row per customer or per loan?"),
]


@pytest.mark.parametrize("report,said", OUTCOMES)
def test_no_form_carries_an_outcome_to_the_requester(new_case, report, said):
    cid, ctx = new_case(*[report] if report else [])
    classify_bug(ctx)
    shown = answer(cid, said)
    assert said not in shown and "nothing shows that the problem is gone" in shown, shown


@pytest.mark.parametrize("report,said", EXPLANATIONS)
def test_explanations_reach_the_requester_without_another_model_call(new_case, report, said):
    cid, ctx = new_case(*[report] if report else [])
    classify_bug(ctx)
    fake = FakeLLM([said] * 4)
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert said in replies(cid)[-1]
    assert db.q1("SELECT COUNT(*) AS n FROM llm_calls WHERE case_id=?", (cid,))["n"] == 1


def test_only_the_outcome_is_taken_out_of_a_mixed_reply(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    good, bad = [s for r, s in EXPLANATIONS if r is None][:4], [s for r, s in OUTCOMES if r is None][:4]
    shown = answer(cid, "Hello Riya,\n\n" + " ".join(x for pair in zip(good, bad) for x in pair) + "\n\nWhich day did you look at?")
    assert all(x in shown for x in good) and not any(x in shown for x in bad) and "Which day did you look at?" in shown


def test_a_verified_outcome_may_be_told_in_any_words(new_case):
    cid, _ = new_case()
    put(cid, live=PASSED, status="awaiting_validation")
    for report, said in OUTCOMES:
        assert report or not claims.check(cid, said, for_reader=True), said


def test_a_case_that_is_not_classified_yet_is_checked_too(new_case):
    """The report names no fault in words the platform knows, so the stricter check does not start. An outcome still needs a record."""
    cid, _ = new_case("Please look at my collections page, something puzzles me there.")
    assert not claims.open_problem(claims.state(cid))
    for said in ("The puzzle is history, and the error is gone for good.", "The daily total counts only cleared payments."):
        assert said not in answer(cid, said)
    assert "Which figure puzzles you?" in answer(cid, "Which figure puzzles you?")


@pytest.mark.parametrize("category", ["new_feature", "enhancement"])
def test_a_wish_is_not_held_back(new_case, category):
    cid, _ = new_case("Please add a chart of the daily collections.")
    db.update_case(cid, classification={"category": category})
    for said in ("The chart will show the daily totals without cancelled payments.", "Your team can use the chart in the weekly meeting."):
        assert not claims.check(cid, said, for_reader=True), said


# ------------------------------------------------------------------ the rest of the page

FALSE = "The mismatch has shrunk to nothing."


def page(cid, user):
    with TestClient(app) as c:
        return c.get(f"/api/cases/{cid}", headers={"X-User-Id": user}).json()


def test_what_was_taken_out_is_not_readable_elsewhere_on_the_page(new_case, users):
    """The log keeps drafts, removed sentences and raw tool inputs. On V03 the requester could read them under "Activity"."""
    cid, ctx = new_case()
    classify_bug(ctx)
    run(ctx, "update_case_record", title=FALSE, summary=f"The total is too high. {FALSE}", open_questions=[FALSE], facts=[{"key": "state", "value": FALSE, "source": "riya"}])
    run(ctx, "update_case_record", summary=f"The total is too high. {FALSE}", open_questions=[FALSE], facts=[{"key": "state", "value": FALSE, "source": "riya"}])
    run(ctx, "set_classification", category="bug", confidence=0.9, rationale=f"The total is wrong. {FALSE}", evidence=[FALSE])
    run(ctx, "propose_fix", hypothesis=f"Wrong filter. {FALSE}", root_cause="r", edits=FULL_FIX)
    run(ctx, "notify_stakeholder", recipient="riya", message=f"I am still working on it. {FALSE}")
    run(ctx, "set_status", status="investigating", reason=FALSE)
    assert FALSE not in answer(cid, FALSE)
    seen = page(cid, "riya")
    assert [a["action"] for a in seen["activity"] if FALSE in json.dumps(a)] == []
    assert any(a["action"] == "tool.update_case_record" for a in seen["activity"])                       # the step itself stays visible
    with TestClient(app) as c:
        for path in ("report.md", "context"):
            assert FALSE not in c.get(f"/api/cases/{cid}/{path}", headers={"X-User-Id": "riya"}).text
        assert FALSE not in json.dumps(c.get("/api/notifications", headers={"X-User-Id": "riya"}).json())
    staff = json.dumps(page(cid, "dev")["activity"])
    assert FALSE in staff and "removed" in staff                                                          # staff can judge the removal


def test_reading_tools_stay_visible_to_the_requester(new_case):
    cid, ctx = new_case()
    ok, out = run(ctx, "query_database", sql="SELECT COUNT(*) FROM loans")
    row = next(a for a in page(cid, "riya")["activity"] if a["action"] == "tool.query_database")
    assert "loans" in json.dumps(row["details"]["args"])
