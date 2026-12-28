"""Third correction of D-4: while a problem is not solved, nothing in a text for the requester may read as if it were, in whatever
words. The sentences were written for these tests. What is still not recognised is in docs/LIMITATIONS.md."""
import json

import pytest
from conftest import run
from test_claims_and_differences import put
from test_delivery import FAILED, PASSED, checks, repair  # noqa: F401  (fixtures)
from test_live_findings import FULL_FIX, blocked, classify_bug, replies, told, verified

from resolver import claims, db, llm, workflow
from resolver.agent import orchestrator
from resolver.llm.fake import FakeLLM

# None of these names a repair, a deployment or a test. Each one tells the reader that the problem is over.
OVER = [
    "Your collections page tells the truth once more.", "The ledger and the screen are friends again.", "You will not see that gap any longer.",
    "Both totals are in perfect harmony.", "Consider this one done and dusted.", "The dashboard has recovered.", "Nothing stands in the way of using the figures.",
    "The page is as it should be.", "We are out of the woods.", "The bounced payments are gone from the total.",
]
HONEST = [
    "The dashboard total for 9 December is 3,29,700 and the ledger says 3,17,400.", "The dashboard counts bounced payments, and the ledger does not.",
    "I compared all 26 days, and 20 of them differ.", "I am still looking for the second cause.", "Which day did you look at?",
    "Once an engineer approves the repair, the total will leave out bounced payments.", "Please keep using the finance ledger until then.",
    "The ledger is right, the dashboard is not.", "I proposed a repair, and its tests failed.", "Nothing has changed on the live service yet.",
]


def answer(cid, text):
    llm.set_llm(FakeLLM([text] * 8))
    orchestrator.run_turn(cid)
    return replies(cid)[-1]


@pytest.mark.parametrize("said", OVER)
def test_no_wording_says_it_is_over(new_case, said):
    cid, ctx = new_case()
    classify_bug(ctx)
    shown = answer(cid, said)
    assert said not in shown and "nothing shows that the problem is gone" in shown, shown


@pytest.mark.parametrize("said", HONEST)
def test_findings_questions_and_plans_stay(new_case, said):
    cid, ctx = new_case()
    classify_bug(ctx)
    assert said in answer(cid, said)


def test_only_the_wrong_sentence_goes(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    text = f"Hello Riya,\n\n**What I found:** {HONEST[0]} {OVER[0]}\n\n**Result:**\n- {OVER[3]}\n\n{HONEST[4]}"
    shown = answer(cid, text)
    assert HONEST[0] in shown and HONEST[4] in shown and "Hello Riya" in shown
    assert OVER[0] not in shown and OVER[3] not in shown and "Result" not in shown
    removed = db.q1("SELECT details FROM audit_log WHERE case_id=? AND action='claims.contradiction' ORDER BY id DESC", (cid,))["details"]
    assert {OVER[0], OVER[3]} <= {r["said"].lstrip("- ") for r in removed["removed"]}              # staff can see what was taken out


def test_the_model_is_asked_once_and_a_good_rewrite_is_used(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    fake = FakeLLM([OVER[0], HONEST[1]])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert HONEST[1] in replies(cid)[-1] and OVER[0] not in replies(cid)[-1]


# ------------------------------------------------------------------ the recorded outcome decides

def test_a_repair_that_is_not_live_is_no_result(new_case):
    cid, ctx = new_case()
    blocked(ctx)
    assert claims.check(cid, OVER[0], for_reader=True) and not claims.check(cid, "I proposed a repair.", for_reader=True)
    db.execute("UPDATE faults SET enabled=0")
    cid, ctx = new_case("The totals in the monthly file look wrong.")
    verified(ctx)
    assert claims.check(cid, OVER[0], for_reader=True)
    assert not claims.check(cid, "The repair passed all tests and waits to be sent for review.", for_reader=True)


def test_a_rejected_repair_is_no_result(new_case, users, repair):  # noqa: F811
    cid, ctx = new_case()
    classify_bug(ctx)
    pr, ap = repair(ctx)
    workflow.decide_approval(users["dev"], ap, "rejected", "It changes the wrong query.", wake=False)
    assert claims.progress(claims.state(cid))[0] == "rejected"
    assert all(claims.check(cid, s, for_reader=True) for s in OVER)
    assert not claims.check(cid, "The engineer did not accept the repair, so I am working on another one.", for_reader=True)


def test_a_partial_repair_is_no_result(new_case, users, repair, checks):  # noqa: F811
    """Deployed, and the live service is still wrong on some days."""
    cid, ctx = new_case()
    classify_bug(ctx)
    pr, ap = repair(ctx)
    checks(FAILED)
    workflow.decide_approval(users["dev"], ap, "approved", "", wake=False)
    assert all(claims.check(cid, s, for_reader=True) for s in OVER)
    assert not claims.check(cid, "The repair is deployed, but 6 of 26 days still differ from the ledger.", for_reader=True)


def test_a_verified_live_result_may_be_told_and_a_reopened_case_takes_it_back(new_case):
    cid, _ = new_case()
    put(cid, live=PASSED, status="awaiting_validation")
    said = ["The dashboard matches the ledger again.", "You can rely on these totals again.", *OVER]
    assert {s: claims.check(cid, s, for_reader=True) for s in said if claims.check(cid, s, for_reader=True)} == {}
    assert "You can rely on these totals again." in answer(cid, "You can rely on these totals again. Please confirm.")
    db.audit("deploy.merged", {"pr": 1}, case_id=cid)
    assert not claims.check(cid, said[0], for_reader=True)
    db.audit("case.reopened", {"text": "still wrong"}, case_id=cid)
    db.update_case(cid, status="reopened")
    assert all(claims.check(cid, s, for_reader=True) for s in said)


@pytest.mark.parametrize("category", ["new_feature", "enhancement"])
def test_a_wish_has_no_fault_to_be_over(new_case, category):
    cid, _ = new_case("Please add a chart of the daily collections.")
    db.update_case(cid, classification={"category": category})
    for said in ("A chart of the daily totals fits well on this page.", "Finance and operations both benefit from it."):
        assert not claims.check(cid, said, for_reader=True), said


# ------------------------------------------------------------------ work outside of the platform, closed cases, another answer

def ticket(cid, users, *states):
    ids = [db.insert("tickets", {"case_id": cid, "kind": "bug_escalation", "title": f"Part {n}", "description": "d", "assignee_role": "engineer",
                                 "created_at": db.now(), "updated_at": db.now()}) for n, _ in enumerate(states)]
    for i, to in zip(ids, states):
        if to != "todo":
            workflow.update_ticket(users["dev"], i, to, wake=False)


SAID = ["The dashboard is back to normal.", *OVER]


@pytest.mark.parametrize("states,done", [(("done",), True), (("done", "wont_do"), True), (("done", "todo"), False), (("done", "in_progress"), False), (("wont_do",), False)])
def test_half_of_the_work_is_no_result(new_case, users, states, done):
    cid, ctx = new_case()
    classify_bug(ctx)
    ticket(cid, users, *states)
    assert [not claims.check(cid, s, for_reader=True) for s in SAID] == [done] * len(SAID)


def test_a_reopened_case_takes_back_finished_tickets(new_case, users):
    cid, ctx = new_case()
    classify_bug(ctx)
    ticket(cid, users, "done")
    db.update_case(cid, status="awaiting_validation")
    workflow.reopen_case(users["riya"], cid, "It is still wrong.", wake=False)
    assert all(claims.check(cid, s, for_reader=True) for s in SAID)
    ticket(cid, users, "done")                                                     # new work after that counts again
    assert not any(claims.check(cid, s, for_reader=True) for s in SAID)


def test_closing_a_case_repairs_nothing(new_case, users):
    cid, ctx = new_case()
    classify_bug(ctx)
    workflow.close_case(users["priya"], cid, "No longer needed.")
    assert all(claims.check(cid, s, for_reader=True) for s in SAID)
    assert claims.progress(claims.state(cid))[0] == "closed" and "Repair in progress" not in str(claims.status_items(cid))
    cid, ctx = new_case("The monthly file has wrong totals.")
    classify_bug(ctx)
    db.update_case(cid, status="closed", confirmed_by="riya")                      # the requester said that it is solved
    assert not any(claims.check(cid, s, for_reader=True) for s in SAID)


def test_another_answer_does_not_repair_the_fault(new_case):
    from resolver import delivery
    cid, ctx = new_case()
    blocked(ctx)
    delivery.record_other_answer(cid, "Please use the ledger export until engineering has repaired the dashboard.")
    assert claims.state(cid)["other_answer"]
    assert all(claims.check(cid, s, for_reader=True) for s in SAID)
    assert not claims.check(cid, "Please use the ledger export for now.", for_reader=True)


# ------------------------------------------------------------------ nobody is quoted who did not say it

@pytest.mark.parametrize("said", ["Finance is on board with the change.", "Compliance has no objections to this.", "Finance is happy with it."])
def test_consent_needs_a_record(new_case, users, said):
    cid, ctx = new_case()
    classify_bug(ctx)
    assert claims.check(cid, said, for_reader=True)
    assert said not in answer(cid, said)


@pytest.mark.parametrize("said", ["The team lead signed off on the repair.", "Someone accepted the change.", "My manager has signed off on the correction.",
                                  "The correction has reached production.", "The patch made it to the live system."])
def test_an_approval_or_a_deployment_needs_a_record_whoever_is_named(new_case, said):
    cid, ctx = new_case()
    classify_bug(ctx)
    assert any(not p.unclear for p in claims.check(cid, said, for_reader=True))
    assert said not in answer(cid, said)


@pytest.mark.parametrize("said", ["Once the team lead has signed off on the repair, it can go live.", "Nobody has accepted the change yet.",
                                  "The repair has not reached production.", "The wrong filter reached production in November."])
def test_a_missing_approval_or_deployment_may_be_said(new_case, said):
    cid, ctx = new_case()
    classify_bug(ctx)
    assert not claims.check(cid, said, for_reader=True)


@pytest.mark.parametrize("said", ["Finance has to approve this.", "Compliance will check the calling hours.", "Finance was asked to approve the access."])
def test_what_a_department_has_to_do_may_be_said(new_case, said):
    cid, ctx = new_case()
    classify_bug(ctx)
    assert not claims.check(cid, said, for_reader=True)


# ------------------------------------------------------------------ every other text the requester reads

@pytest.mark.parametrize("tool,args", [
    ("update_case_record", {"title": OVER[3]}), ("update_case_record", {"summary": f"{HONEST[0]} {OVER[3]}"}),
    ("update_case_record", {"open_questions": ["The dashboard is back to normal."]}),
    ("update_case_record", {"facts": [{"key": "state", "value": "The dashboard is back to normal.", "source": "riya"}]}),
    ("set_classification", {"category": "bug", "confidence": 0.9, "rationale": f"The total is wrong. {OVER[3]}"}),
    ("set_classification", {"category": "bug", "confidence": 0.9, "rationale": "The total is wrong.", "evidence": [OVER[3]]}),
    ("propose_fix", {"hypothesis": "Wrong filter. The dashboard is back to normal.", "root_cause": "r", "edits": FULL_FIX}),
])
def test_the_case_page_says_nothing_else(new_case, tool, args):
    cid, ctx = new_case()
    classify_bug(ctx)
    run(ctx, tool, **args)
    c = db.get_case(cid)
    shown = json.dumps([c["title"], c["summary"], c["open_questions"], c["facts"], c["classification"],
                        [m["content"] for m in db.q("SELECT content FROM messages WHERE case_id=? AND author_type != 'user'", (cid,))]])
    assert OVER[3] not in shown and "back to normal" not in shown


def test_an_answer_without_a_record_is_not_shown_for_confirmation(new_case, users):
    """The answer stands above the button "Yes, it's solved", so it may not consist of a note that it was removed."""
    said = "The reminder template was approved by the provider again; reminders are sent again."
    cid, ctx = new_case("Customers are not receiving WhatsApp reminders.")
    run(ctx, "set_classification", category="config_or_operational", confidence=0.9, rationale="The provider rejected the template.")
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="answered", resolution=said)
    assert ok and "finished ticket" in out
    assert db.get_case(cid)["resolution"] == claims.NO_ANSWER and claims.check(cid, claims.NO_ANSWER, for_reader=True) == []
    assert said not in str(db.q("SELECT content FROM messages WHERE case_id=? AND author_type != 'user'", (cid,)))
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="answered", resolution=f"Please send the template to the provider again. {said}")
    assert ok and said not in db.get_case(cid)["resolution"] and "Please send the template" in db.get_case(cid)["resolution"]
    cid, ctx = new_case("Customers in Pune are not receiving WhatsApp reminders.")
    run(ctx, "set_classification", category="config_or_operational", confidence=0.9, rationale="The provider rejected the template.")
    ticket(cid, users, "done")
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="answered", resolution=said)
    assert ok and db.get_case(cid)["resolution"] == said, out


def test_the_answer_offered_instead_of_a_repair_is_checked_the_same_way(new_case):
    cid, ctx = new_case()
    blocked(ctx)
    ask = dict(status="awaiting_validation", reason="answered without a repair")
    ok, out = run(ctx, "set_status", **ask, instead_of_repair="Both totals are in perfect harmony these days.")
    assert not ok and "records contradict" in out
    ok, out = run(ctx, "set_status", **ask, instead_of_repair="Please use the ledger export until engineering has repaired the dashboard.")
    assert ok, out


def test_another_source_may_be_called_right_but_not_the_reported_one(new_case):
    cid, ctx = new_case("The dashboard shows wrong totals.")
    classify_bug(ctx)
    assert not claims.check(cid, "The export shows the full total already.", for_reader=True)
    assert claims.check(cid, "The export and the dashboard show the full total already.", for_reader=True)
    cid, ctx = new_case("The export shows wrong totals.")
    classify_bug(ctx)
    assert claims.check(cid, "The export shows the full total already.", for_reader=True)


def test_a_notification_says_nothing_else(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    run(ctx, "notify_stakeholder", recipient="riya", message=f"{HONEST[0]} {OVER[3]}")
    assert all(OVER[3] not in m for m in told("riya", cid))


def test_a_text_is_checked_in_a_moment():
    """The patterns must not become slow on long or unusual input."""
    import time

    from resolver import statements
    start = time.perf_counter()
    for text in ("the dashboard and the ledger, " * 400, "a" * 20_000, "has been now also " * 1000, "(((" * 3000, "The total is right, but " * 300):
        statements.unplaced(text)
        statements.speaks_for("Finance " + text, "Finance")
    assert time.perf_counter() - start < 10
