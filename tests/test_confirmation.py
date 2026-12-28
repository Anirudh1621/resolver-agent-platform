"""When a requester's case counts as solved (confirmation.py): what a message means, which answer it is about, and that nothing
is recorded when it is not a confirmation. Every rule is tried on an ordinary answer, a deployed repair and a workaround."""
import threading
import time

import pytest
from conftest import run
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, classify_bug
from test_delivery import PASSED, checks, events, refused, repair, status, told  # noqa: F401
from test_delivery_recovery import rejected

from resolver import confirmation, db, delivery, knowledge, llm, workflow
from resolver.agent import orchestrator
from resolver.api import cases
from resolver.api.deps import ConfirmIn
from resolver.llm.fake import FakeLLM, call
from resolver.main import app

ANSWER = "Use the daily finance ledger export to see the correct total."
OTHER = "Ask the branch manager to reconcile the receipts manually."
YES = "Yes, the problem is solved. Thank you!"


def say(cid, users, text, who="riya"):
    workflow.post_message(users[who], cid, text, wake=False)
    return db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=? AND author_type='user'", (cid,))["id"]


def ask(ctx, **kw):
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="please check", **kw)
    assert ok, out
    return out


def resolve(ctx, message, resolution=ANSWER, **kw):
    return run(ctx, "set_status", status="resolved", reason="confirmed", resolution=resolution, confirmation_message_id=message, **kw)


def lesson(cid):
    return db.q1("SELECT content, status FROM knowledge WHERE id=?", (f"CASE-{cid}",))


def untouched(cid):
    """A refused try leaves no trace of a success."""
    case = db.get_case(cid)
    return (case["status"] == "awaiting_validation" and not case["confirmed_by"] and not case["confirmed_at"] and lesson(cid) is None
            and not db.q1("SELECT 1 FROM audit_log WHERE case_id=? AND action='case.confirmed'", (cid,)) and not any("confirmed" in e for e in events(cid))
            and not any("resolved:" in m for m in told("riya")))


@pytest.fixture(params=["answer", "deployed repair", "workaround"])
def waiting(request, new_case, users, repair, checks):  # noqa: F811
    """A case of each kind that waits for the requester: (case id, tools, the answer they are asked about)."""
    cid, ctx = new_case()
    if request.param == "answer":
        ask(ctx, resolution=ANSWER)
    elif request.param == "conversation":  # the last two kinds: see ALL_KINDS
        ask(ctx)
        db.add_message(cid, "agent", ANSWER, author_id="agent")
    elif request.param == "reopened":
        ask(ctx, resolution="Please wait until tomorrow.")
        workflow.confirm_resolution(users["riya"], cid, wake=False)
        workflow.reopen_case(users["riya"], cid, "It is still wrong.", wake=False)
        ask(ctx, resolution=ANSWER)
    elif request.param == "workaround":
        rejected(ctx, users, repair)
        ask(ctx, instead_of_repair=ANSWER)
    else:
        checks(PASSED)
        _, ap = repair(ctx)
        workflow.decide_approval(users["dev"], ap, "approved", wake=False)
    assert status(cid) == "awaiting_validation"
    return cid, ctx, confirmation.asked(cid)["text"]


# ------------------------------------------------------------------ 1. what a message means

REPORT = "The collection dashboard is showing incorrect numbers."


def reads(text, before=(), report=REPORT, answer=ANSWER, **kw):
    return confirmation.assess(text, confirmation._Words(report, answer, repaired=False, names=("Riya Sharma", "Riya", "Dev")), list(before), **kw)[0]


@pytest.mark.parametrize("text", [
    "Yes", "Yes!", "Confirmed.", "Yep, works now", "Yes, solved.", "Problem solved, thanks", "It's fixed now, thank you!", "You solved my problem!",
    "My issue has been resolved.", "I can confirm that the problem is solved.", "Yes, I checked and it's working now.", "The issue is gone. Great work!",
    "Yes, the numbers match now. Thanks!", "The numbers match the finance ledger now.", "Yes, I can see the correct total now.", "Thanks Dev, it is fixed",
    "Hi team, the dashboard shows the correct numbers now, thanks a lot", "I checked it again and everything works now 🎉", "Yes – it’s working again.",
    "The daily export solved my problem.", "The workaround solved the problem.", "That answers my question, thank you.", "Yes, it did.",
    "Yes it is working perfectly now, you can close the case.", "Thanks, it's fixed. You can close it.", "It works now. This can be closed.",
])
def test_a_plain_confirmation_is_understood(text):
    assert reads(text)


@pytest.mark.parametrize("text", [
    # no, a question, not yet
    "No.", "No, it still shows the old total.", "It isn't solved.", "The problem is not solved.", "Never solved.", "Nothing is solved.", "Is it fixed now?",
    "It works now?", "Does it work now", "When will it be solved", "Not yet", "I will check tomorrow.", "Yes, I will check tomorrow.", "Yes, please.",
    # doubt, a condition, another time
    "I think it's fixed.", "It should work now.", "Hopefully it is solved.", "It is solved, I guess.", "If it works tomorrow, close it.", "It almost works.",
    "It worked yesterday.", "It worked until this morning, now it is wrong again.", "Yes, no, maybe.", "It seems to work.",
    # only a part, or something else
    "Yes, but the PL total is still wrong.", "It works, except for PL.", "The problem is solved for PL.", "Some numbers match now.", "Half the numbers are correct.",
    "Only the total is correct now.", "The PL numbers match now.", "The first problem is solved.", "My problem is solved but my colleague still has it.",
    "A restart solved my problem.", "I fixed it myself.", "The fix solved my problem.",                        # no fix was installed in this case
    # polite, tired, or somebody else's words
    "Thanks!", "Ok", "Understood, thanks.", "Great", "👍", "Yes 👎", "That works for me.", "That's right.", "It's fine, forget it.", "Please close the case, I give up.",
    "Please close it.", "You can close it now, thanks.", "The case can be closed.", "It's fixed. Don't close it.", "Close it when it is fixed.",
    "Neha says it works now.", "You wrote \"it works now\".", "Haan, theek hai", "...", "",
])
def test_everything_else_leaves_the_case_open(text):
    assert not reads(text)


def test_the_agent_is_told_why_a_message_does_not_count():
    words = confirmation._Words(REPORT, ANSWER)
    for text, why in (("It works now, right?", "asks a question"), ("It works on Mondays.", '"it works on mondays" is not a clear'),
                      ("Thanks!", "does not say that the problem is solved"), ("It is fixed. " * 60, "too long")):
        ok, said = confirmation.assess(text, words)
        assert not ok and why in said, (text, said)


def test_the_fix_is_only_an_answer_when_one_was_installed():
    words = [confirmation._Words("Please fix the dashboard. The repair is urgent.", ANSWER, repaired=r) for r in (True, False)]
    for text in ("The fix solved my problem.", "The fix works now.", "The repair works, thanks."):
        assert [confirmation.assess(text, w)[0] for w in words] == [True, False], text


def test_one_added_word_is_enough_to_leave_it_open():
    """Whatever is put into a confirmation, and even if the requester used all these words in the report."""
    doubt = ("not never hardly barely almost nearly partly mostly probably maybe perhaps apparently supposedly unfortunately only if unless until except "
             "without no nothing sometimes rarely seldom yet still wrong should would could might will was were seems looks appears hopefully but however "
             "although though before yesterday tomorrow soon once half some most few isn't doesn't won't can't didn't neither think guess hope assume").split()
    accepted = []
    for text in ("yes the numbers match now", "it is fixed now", "the problem is solved", "the daily export solved my problem", "i can see the correct total now"):
        assert reads(text)
        words = text.split()
        for d in doubt:
            for i in range(len(words) + 1):
                changed = " ".join(words[:i] + [d] + words[i:])
                if reads(changed, report=f"{REPORT} {' '.join(doubt)}", answer=f"{ANSWER} {' '.join(doubt)}"):
                    accepted.append(changed)
    assert accepted == []


@pytest.mark.parametrize("report, part, whole", [
    ("The dashboard and the export are wrong.", "Yes, the dashboard is correct now.", "Yes, everything is correct now."),
    ("PL and BNPL totals are wrong.", "The PL totals are correct now.", "The totals are correct now."),
    ("The dashboard is wrong. The export also fails.", "The export works now.", "The problems are solved."),
    ("Weekly, monthly and daily reports are empty.", "The weekly reports work now.", "The reports work now."),
])
def test_one_part_of_several_is_not_the_whole_problem(report, part, whole):
    assert not reads(part, report=report) and reads(whole, report=report)


@pytest.mark.parametrize("question, reply, counts", [
    ("Did this solve your problem?", "Yes", True), ("Riya, is the problem solved now?", "Yes, it is.", True), ("Please confirm that this solved your problem.", "Yes, thanks", True),
    ("Can you check the dashboard and confirm that the numbers match now?", "Yes", True), ("Do you also need the weekly report?", "Yes", False),
    ("Do you also need the weekly report?", "Yes, it works now.", False), ("Do you also need the weekly report?", "Yes, the problem is solved.", True),
    ("Did this solve your problem? Do you want a weekly report?", "Yes", False), ("Is the dashboard still showing incorrect numbers?", "Yes", False),
    ("Did this not solve your problem?", "Yes", False), ("Shall I check whether it works now?", "Yes", False), ("Do you want me to confirm that it works now?", "Yes", False),
    ("Shall I keep the case open?", "Yes", False), ("Does the PL filter work now?", "Yes, it works now", False), ("I will look at it tomorrow.", "Yes", False),
    ("Which date did you look at?", "It works now.", True),
])
def test_a_short_yes_belongs_to_the_question_before_it(question, reply, counts):
    assert reads(reply, [question]) is counts
    if reply == "Yes":
        assert not reads(reply, older=[question])                                    # asked before this answer was given


# ------------------------------------------------------------------ 2. the message path, for every kind of case

@pytest.mark.parametrize("text", ["No, please keep this open.", "Which report do you mean?", "I have not looked at it yet.", "Thanks for the update."])
def test_a_reply_that_is_no_confirmation_changes_nothing(waiting, users, text):
    cid, ctx, _ = waiting
    ok, out = resolve(ctx, say(cid, users, text))
    assert not ok and "not a clear confirmation" in out and "Yes, it's solved" in out
    assert untouched(cid)
    assert workflow.confirm_resolution(users["riya"], cid, wake=False)["status"] == "resolved"                  # the button still works


def test_a_clear_confirmation_resolves_with_the_answer_they_were_asked_about(waiting, users):
    cid, ctx, answer = waiting
    msg = say(cid, users, YES)
    ok, out = resolve(ctx, msg, resolution=OTHER)
    assert ok and "The resolution is the answer they confirmed" in out, out
    case = db.get_case(cid)
    assert case["status"] == "resolved" and case["confirmed_by"] == "riya" and case["resolution"] == answer
    assert events(cid)[-1].startswith(f"Riya Sharma confirmed in msg #{msg} that the problem is solved. Confirmed answer: {answer[:30]}")
    assert lesson(cid)["status"] == "active" and f"Resolution: {answer}" in lesson(cid)["content"]
    assert OTHER not in lesson(cid)["content"] + " ".join(events(cid) + told("riya"))
    said = db.q1("SELECT details FROM audit_log WHERE case_id=? AND action='case.confirmed'", (cid,))["details"]
    assert said["message"] == msg and said["quote"] == YES and said["answer"] == answer


def test_what_they_write_later_can_take_it_back(waiting, users):
    cid, ctx, _ = waiting
    yes = say(cid, users, YES)
    say(cid, users, "Sorry, I looked at the wrong day.")
    ok, out = resolve(ctx, yes)
    assert not ok and "something else after it" in out and untouched(cid)
    again = say(cid, users, "I checked again. It is solved now.")                    # and a later yes counts again
    say(cid, users, "Thanks!")
    assert resolve(ctx, again)[0] and status(cid) == "resolved"


def test_only_the_requesters_own_later_message_counts(waiting, users):
    cid, ctx, _ = waiting
    for msg in (None, 1, 999, say(cid, users, YES, who="priya"), db.add_message(cid, "agent", YES, author_id="agent")):
        ok, out = resolve(ctx, msg) if msg else run(ctx, "set_status", status="resolved", reason="r", resolution=ANSWER)
        assert not ok and untouched(cid), out


def test_a_yes_to_another_question_leaves_the_case_open(waiting, users):
    cid, ctx, _ = waiting
    db.add_message(cid, "agent", "Shall I also send you the weekly report?", author_id="agent")
    ok, out = resolve(ctx, say(cid, users, "Yes"))
    assert not ok and untouched(cid), out
    db.add_message(cid, "agent", "Done. Did this solve your problem?", author_id="agent")
    assert resolve(ctx, say(cid, users, "Yes"))[0] and status(cid) == "resolved"


def test_the_agent_gets_the_reason_and_cannot_talk_its_way_past(waiting, users):
    """A whole agent turn: the model insists on a refusal, and the case stays open."""
    cid, _, _ = waiting
    msg = say(cid, users, "No, the total is still wrong.")
    insist = [call("set_status", status="resolved", reason="They confirmed", resolution="done", confirmation_message_id=msg)]
    llm.set_llm(fake := FakeLLM([insist, "I am sorry to hear that. Which date did you look at?"]))
    orchestrator.run_turn(cid)
    assert any("not a clear confirmation" in m["content"] for m in fake.requests[1] if m["role"] == "tool") and untouched(cid)


# ------------------------------------------------------------------ 3. it is about one answer and one repair

def test_another_answer_needs_another_request(waiting, users):
    cid, ctx, _ = waiting
    yes = say(cid, users, YES)
    ok, out = resolve(ctx, yes, resolution=OTHER, instead_of_repair=OTHER)
    assert not ok and "not the answer the requester was asked about" in out and untouched(cid) and delivery.other_answer(cid) != OTHER
    ask(ctx, resolution=OTHER, instead_of_repair=OTHER)
    assert db.get_case(cid)["resolution"] == OTHER and any(OTHER in e for e in events(cid))          # they can read the new one
    ok, out = resolve(ctx, yes, resolution=OTHER)
    assert not ok and "with this answer" in out and untouched(cid)                                    # that yes was about the old one
    assert resolve(ctx, say(cid, users, YES), resolution=OTHER)[0]
    assert db.get_case(cid)["resolution"] == OTHER and OTHER in lesson(cid)["content"]


def test_asking_again_about_the_same_answer_keeps_their_yes(waiting, users):
    cid, ctx, answer = waiting
    yes, before = say(cid, users, YES), len(events(cid))
    kind = {"instead_of_repair": answer} if delivery.undelivered(cid) else {"resolution": answer} if answer == ANSWER else {}
    assert "already asked" in ask(ctx, **kind) and len(events(cid)) == before
    assert resolve(ctx, yes)[0]


def test_asking_is_possible_with_open_work_but_resolving_is_not(new_case, users):
    """Without a repair, the requester may look at the answer while a ticket is still open. The case waits for both."""
    cid, ctx = new_case()
    assert run(ctx, "create_tickets", kind="ops_task", tickets=[{"title": "t", "description": "d", "acceptance_criteria": ["a"]}])[0]
    ask(ctx, resolution=ANSWER)
    yes = say(cid, users, YES)
    ok, out = resolve(ctx, yes)
    assert not ok and "TKT-1 is todo" in out and untouched(cid)
    assert "TKT-1 is todo" in refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False) and untouched(cid)
    db.execute("UPDATE tickets SET status='done'")
    assert resolve(ctx, yes)[0] and status(cid) == "resolved"


def test_repeating_what_was_said_when_asking_is_no_new_answer(new_case, users):
    cid, ctx = new_case()
    ask(ctx, resolution=ANSWER, instead_of_repair="The export shows the full total already.")
    ok, out = resolve(ctx, say(cid, users, YES), instead_of_repair="The export shows the full total already.")
    assert ok and db.get_case(cid)["resolution"] == ANSWER, out


def test_the_button_confirms_the_answer_on_the_page(waiting, users):
    cid, ctx, answer = waiting
    with TestClient(app) as c:
        page = c.get(f"/api/cases/{cid}", headers={"X-User-Id": "riya"}).json()["to_confirm"]
        assert page["text"] == answer
        ask(ctx, resolution=OTHER, instead_of_repair=OTHER)
        r = c.post(f"/api/cases/{cid}/confirm", json={"version": page["version"]}, headers={"X-User-Id": "riya"})
        assert r.status_code == 409 and "answer has changed" in r.json()["detail"] and untouched(cid)
        page = c.get(f"/api/cases/{cid}", headers={"X-User-Id": "riya"}).json()["to_confirm"]
        assert page["text"] == OTHER
        assert c.post(f"/api/cases/{cid}/confirm", json={"version": page["version"]}, headers={"X-User-Id": "riya"}).status_code == 200
        assert c.get(f"/api/cases/{cid}", headers={"X-User-Id": "riya"}).json()["to_confirm"] is None
    assert db.get_case(cid)["resolution"] == OTHER and f"Resolution: {OTHER}" in lesson(cid)["content"]
    assert any(e.endswith(f"Confirmed answer: {OTHER}") for e in events(cid))


def test_a_newer_repair_makes_the_question_out_of_date(waiting, users):
    cid, ctx, _ = waiting
    yes = say(cid, users, YES)
    n = db.q1("SELECT COUNT(*) AS n FROM fix_attempts WHERE case_id=?", (cid,))["n"] + 1
    attempt = db.insert("fix_attempts", {"case_id": cid, "attempt_no": n, "hypothesis": "h", "root_cause": "r", "edits": {}, "diff": "d",
                                         "changed_files": [], "workspace": "", "created_at": db.now()})
    db.insert("pull_requests", {"case_id": cid, "attempt_id": attempt, "title": "t", "description": "d", "diff": "d", "status": "merged",
                                "live_check": PASSED, "created_at": db.now(), "updated_at": db.now()})
    ok, out = resolve(ctx, yes)
    assert not ok and "the repair changed after" in out and untouched(cid)
    assert "the repair changed after" in refused(409, workflow.confirm_resolution, users["riya"], cid, wake=False) and untouched(cid)
    ask(ctx)
    assert workflow.confirm_resolution(users["riya"], cid, wake=False)["status"] == "resolved"
    assert "is deployed and passed the platform's live check" in db.get_case(cid)["resolution"]


def test_an_answer_that_was_only_given_in_the_conversation(new_case, users):
    cid, ctx = new_case()
    ask(ctx)
    assert workflow.confirm_resolution(users["riya"], cid, wake=False)["status"] == "resolved"          # nothing in words: nothing is made up
    assert db.get_case(cid)["resolution"] == confirmation.NO_ANSWER
    cid, ctx = new_case()
    ask(ctx)
    db.add_message(cid, "agent", ANSWER, author_id="agent")
    yes = say(cid, users, YES)
    db.add_message(cid, "agent", OTHER, author_id="agent")                                             # said after their yes
    assert resolve(ctx, yes, resolution=OTHER)[0]
    assert db.get_case(cid)["resolution"] == ANSWER and OTHER not in lesson(cid)["content"]


# ------------------------------------------------------------------ 4. reopened, older and staff's own cases

@pytest.mark.parametrize("who", ["requester", "agent"])
def test_reopening_ends_the_confirmation_and_the_published_solution(waiting, users, who):
    cid, ctx, _ = waiting
    assert workflow.confirm_resolution(users["riya"], cid, wake=False)["status"] == "resolved"
    if who == "requester":
        workflow.reopen_case(users["riya"], cid, "It is wrong again.", wake=False)
    else:
        assert run(ctx, "set_status", status="reopened", reason="They say it is wrong again")[0]
    case = db.get_case(cid)
    assert case["status"] == "reopened" and not case["confirmed_by"] and not case["confirmed_at"] and not case["resolution"]
    assert lesson(cid)["status"] == "superseded" and delivery.other_answer(cid) is None
    assert all(s["resolution"] == "" for s in knowledge.similar_cases(REPORT))
    ask(ctx, resolution=OTHER, instead_of_repair=OTHER)
    assert workflow.confirm_resolution(users["riya"], cid, wake=False)["status"] == "resolved"          # the second answer, not the first
    assert db.get_case(cid)["resolution"] == OTHER and lesson(cid) == {"content": lesson(cid)["content"], "status": "active"}
    assert OTHER in lesson(cid)["content"]


def test_a_yes_from_before_reopening_does_not_count_again(waiting, users):
    cid, ctx, _ = waiting
    yes = say(cid, users, YES)
    workflow.reopen_case(users["riya"], cid, "No, it is wrong after all.", wake=False)
    assert not resolve(ctx, yes)[0] and status(cid) == "reopened"
    ask(ctx, resolution=ANSWER, instead_of_repair=ANSWER)
    ok, out = resolve(ctx, yes)
    assert not ok and untouched(cid), out


def test_a_case_that_an_older_version_asked_about(waiting, users):
    cid, ctx, answer = waiting
    db.execute("UPDATE audit_log SET details=json_remove(details, '$.proposal') WHERE case_id=? AND action='case.status'", (cid,))
    ok, out = resolve(ctx, say(cid, users, "No, it is still wrong."))
    assert not ok and untouched(cid), out
    assert resolve(ctx, say(cid, users, YES), resolution=OTHER)[0] and db.get_case(cid)["resolution"] == answer


def test_staff_still_own_the_cases_they_raise(new_case, users):
    cid, ctx = new_case(user="priya")
    assert not run(ctx, "set_status", status="resolved", reason="done")[0]
    ok, out = run(ctx, "set_status", status="resolved", reason="done", resolution=ANSWER)
    assert ok and status(cid) == "resolved" and ANSWER in lesson(cid)["content"], out
    assert db.get_case(cid)["confirmed_by"] is None


# ------------------------------------------------------------------ 5. several things at once

def at_the_same_time(*actions):
    start, outcomes = threading.Barrier(len(actions)), {}

    def go(name, action):
        start.wait()
        try:
            outcomes[name] = action()
        except Exception as e:
            outcomes[name] = e
    threads = [threading.Thread(target=go, args=a) for a in actions]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    return outcomes


def test_a_step_that_fails_undoes_the_whole_confirmation(waiting, users, monkeypatch):
    cid, ctx, _ = waiting
    yes = say(cid, users, YES)
    monkeypatch.setattr(knowledge, "add_item", lambda *a: 1 / 0)
    assert not resolve(ctx, yes)[0] and untouched(cid)
    with pytest.raises(ZeroDivisionError):
        workflow.confirm_resolution(users["riya"], cid, wake=False)
    assert untouched(cid)


def test_a_new_answer_and_a_click_at_the_same_moment(waiting, users):
    """Whoever is first: a resolved case has the answer the page showed, and never the other one."""
    cid, ctx, answer = waiting
    page = confirmation.asked(cid)["version"]
    out = at_the_same_time(("click", lambda: workflow.confirm_resolution(users["riya"], cid, wake=False, version=page)),
                           ("agent", lambda: run(ctx, "set_status", status="awaiting_validation", reason="better", resolution=OTHER, instead_of_repair=OTHER)))
    case = db.get_case(cid)
    if case["status"] == "resolved":
        assert case["resolution"] == answer and case["confirmed_by"] == "riya" and not out["agent"][0]
    else:
        assert case["resolution"] == OTHER and untouched(cid), (out, events(cid))
    assert (lesson(cid) is not None) == (case["status"] == "resolved")


def test_an_objection_at_the_same_moment_is_never_lost(waiting, users):
    cid, ctx, _ = waiting
    yes = say(cid, users, YES)
    out = at_the_same_time(("agent", lambda: resolve(ctx, yes)), ("riya", lambda: workflow.reopen_case(users["riya"], cid, "It is still wrong.", wake=False)))
    case = db.get_case(cid)
    assert case["status"] == "reopened" and not case["confirmed_by"], out
    assert lesson(cid) is None or lesson(cid)["status"] == "superseded"


def test_work_that_was_still_running_does_not_take_a_confirmation_back(new_case, users):
    """The requester confirmed; the agent had not noticed and goes on. Nothing of that may touch the finished case."""
    cid, ctx = new_case()
    classify_bug(ctx)
    ask(ctx, resolution=ANSWER)
    workflow.confirm_resolution(users["riya"], cid, wake=False)
    ticket = {"title": "t", "description": "d", "acceptance_criteria": ["a"]}
    for tool, args in (("set_status", {"status": "awaiting_validation", "reason": "better", "resolution": OTHER}),
                       ("set_status", {"status": "investigating", "reason": "once more"}),
                       ("propose_fix", {"hypothesis": "h", "root_cause": "r", "edits": FULL_FIX, "new_files": [REGRESSION_TEST]}),
                       ("escalate_to_engineering", {"summary": "s", "severity": "high", "evidence": ["e"], "hypotheses": ["OPEN h"]}),
                       ("request_approval", {"kind": "compliance_review", "summary": "s"}),
                       ("create_tickets", {"kind": "ops_task", "tickets": [ticket]})):
        ok, out = run(ctx, tool, **args)
        assert not ok and "already confirmed" in out, (tool, out)
    case = db.get_case(cid)
    assert case["status"] == "resolved" and case["confirmed_by"] == "riya" and case["resolution"] == ANSWER and lesson(cid)["status"] == "active"
    for table in ("fix_attempts", "tickets", "approvals"):
        assert not db.q(f"SELECT 1 FROM {table} WHERE case_id=?", (cid,))
    assert run(ctx, "set_status", status="reopened", reason="They report it again")[0]                 # said explicitly, the agent can go on
    assert run(ctx, "create_tickets", kind="ops_task", tickets=[ticket])[0]


@pytest.mark.parametrize("person", ["confirms", "reopens"])
def test_what_the_requester_does_while_the_agent_is_writing_is_not_overwritten(new_case, users, monkeypatch, person):
    cid, ctx = new_case()
    ask(ctx, resolution=ANSWER)

    def click_in_between(case_id, text, what, **kw):                                                   # after the agent read the case, before it writes
        if status(cid) == "awaiting_validation":
            if person == "confirms":
                workflow.confirm_resolution(users["riya"], cid, wake=False)
            else:
                workflow.reopen_case(users["riya"], cid, "It is still wrong.", wake=False)
        return text
    monkeypatch.setattr("resolver.agent.tools_case.claims.clean", click_in_between)
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="better", resolution=OTHER)
    case = db.get_case(cid)
    if person == "confirms":
        assert not ok and "already confirmed" in out
        assert case["status"] == "resolved" and case["confirmed_by"] == "riya" and lesson(cid)["status"] == "active"
    else:
        assert not ok and "it is reopened now" in out and case["status"] == "reopened" and not any(OTHER in e for e in events(cid))


# ------------------------------------------------------------------ 6. what the page showed

ALL_KINDS = pytest.mark.parametrize("waiting", ["answer", "deployed repair", "workaround", "conversation", "reopened"], indirect=True)
RIYA = {"X-User-Id": "riya"}


@pytest.fixture
def web(monkeypatch):
    """The real endpoints; the agent does not start by itself."""
    monkeypatch.setattr(orchestrator, "submit_turn", lambda *a, **kw: None)
    with TestClient(app) as c:
        yield c


def page(web, cid):
    return web.get(f"/api/cases/{cid}", headers=RIYA).json()["to_confirm"]


def click(web, cid, **body):
    return web.post(f"/api/cases/{cid}/confirm", json=body, headers=RIYA)


def write(web, cid, text, **body):
    assert web.post(f"/api/cases/{cid}/messages", json={"text": text, **body}, headers=RIYA).status_code == 200
    return db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=? AND author_type='user' AND content=?", (cid, text))["id"]


def change(ctx, cid):
    """The agent gives another answer, in the way it gave the first one."""
    if confirmation.asked(cid)["proposal"]["text"]:
        ask(ctx, resolution=OTHER, instead_of_repair=OTHER)
    else:
        db.add_message(cid, "agent", OTHER, author_id="agent")


def still_open(cid):
    case, known = db.get_case(cid), lesson(cid)
    return case["status"] == "awaiting_validation" and not case["confirmed_by"] and not case["confirmed_at"] and (not known or known["status"] == "superseded")


@ALL_KINDS
@pytest.mark.parametrize("moment", ["before the page asks", "while it is loading", "after it was loaded"])
def test_a_click_confirms_what_the_page_showed_or_nothing(waiting, web, monkeypatch, moment):
    cid, ctx, answer = waiting
    original = confirmation.asked

    def loading(*args, **kw):
        monkeypatch.setattr(confirmation, "asked", original)
        if moment.startswith("before"):
            change(ctx, cid)
        found = original(*args, **kw)
        if moment.startswith("while"):
            change(ctx, cid)
        return found
    monkeypatch.setattr(confirmation, "asked", loading)
    shown = page(web, cid)
    if moment.startswith("after"):
        change(ctx, cid)
    r = click(web, cid, version=shown["version"])
    if moment.startswith("before"):
        assert shown["text"] == OTHER and r.status_code == 200
    else:
        assert shown["text"] == answer and r.status_code == 409 and "answer has changed" in r.json()["detail"] and still_open(cid)
        shown = page(web, cid)
        assert shown["text"] == OTHER and click(web, cid, version=shown["version"]).status_code == 200
    assert db.get_case(cid)["resolution"] == OTHER and lesson(cid)["status"] == "active" and f"Resolution: {OTHER}" in lesson(cid)["content"]


@ALL_KINDS
def test_a_typed_yes_counts_only_for_the_answer_on_the_page(waiting, web):
    """The same sentence, sent from a page that still showed the first answer, from a program that does not say, and from the current page."""
    cid, ctx, answer = waiting
    old = page(web, cid)
    assert old["text"] == answer
    change(ctx, cid)
    for body in ({"version": old["version"]}, {}, {"version": "something"}):
        ok, out = resolve(ctx, write(web, cid, YES, **body), resolution=OTHER)
        assert not ok and "did not show the current answer yet" in out and still_open(cid), (body, out)
    assert len(db.q("SELECT 1 FROM messages WHERE case_id=? AND content=?", (cid, YES))) == 3                # what they wrote is kept all the same
    ok, out = resolve(ctx, write(web, cid, YES, version=page(web, cid)["version"]), resolution=OTHER)
    assert ok and db.get_case(cid)["resolution"] == OTHER, out


@ALL_KINDS
def test_a_typed_yes_on_the_current_page_still_counts(waiting, web):
    cid, ctx, answer = waiting
    ok, out = resolve(ctx, write(web, cid, YES, version=page(web, cid)["version"]), resolution=answer)
    assert ok and status(cid) == "resolved" and db.get_case(cid)["resolution"] == answer, out


def test_words_from_before_the_question_was_visible_are_no_answer_to_it(new_case, web):
    cid, ctx = new_case()
    assert page(web, cid) is None                                                                          # they begin to write on this page
    ask(ctx, resolution=ANSWER)
    ok, out = resolve(ctx, write(web, cid, "It works now.", version=""))
    assert not ok and still_open(cid), out


@ALL_KINDS
def test_a_click_that_does_not_name_an_answer(waiting, web, request):
    """Pages from before this check, and programs. It is clear only if there has never been more than one answer, saved with the question."""
    cid, ctx, answer = waiting
    unclear = answer == ANSWER and (confirmation.asked(cid)["proposal"]["text"] == "" or lesson(cid) is not None)
    assert unclear == ("conversation" in request.node.name or "reopened" in request.node.name)
    r = click(web, cid, text="works")
    if unclear:
        assert r.status_code == 409 and "Please refresh" in r.json()["detail"] and still_open(cid)
    else:
        assert r.status_code == 200 and db.get_case(cid)["resolution"] == answer


@ALL_KINDS
def test_a_click_that_does_not_name_an_answer_never_accepts_a_later_one(waiting, web):
    cid, ctx, _ = waiting
    change(ctx, cid)
    for body in ({}, {"version": ""}, {"text": "works"}):
        assert click(web, cid, **body).status_code == 409 and still_open(cid)


def test_a_question_from_an_older_version_needs_a_click_on_the_current_page(new_case, web):
    cid, ctx = new_case()
    ask(ctx, resolution=ANSWER)
    db.execute("UPDATE audit_log SET details=json_remove(details, '$.proposal') WHERE case_id=? AND action='case.status'", (cid,))
    assert click(web, cid).status_code == 409 and still_open(cid)
    assert click(web, cid, version=page(web, cid)["version"]).status_code == 200 and db.get_case(cid)["resolution"] == ANSWER


@ALL_KINDS
def test_a_version_that_does_not_exist_confirms_nothing(waiting, web):
    cid, _, answer = waiting
    right = page(web, cid)["version"]
    for wrong in (" ", "older", right[:-1], right + "0", right.upper() + "X", f" {right}", "0", "null"):
        assert click(web, cid, version=wrong).status_code == 409 and still_open(cid), wrong
    for wrong in (None, 5, True, [], {}, [right], "x" * 65):
        assert click(web, cid, version=wrong).status_code == 422 and still_open(cid), wrong
    assert click(web, cid, version=right).status_code == 200 and db.get_case(cid)["resolution"] == answer


@ALL_KINDS
def test_two_tabs_and_repeated_clicks_give_one_confirmation(waiting, web):
    cid, ctx, _ = waiting
    before = len(db.q("SELECT 1 FROM audit_log WHERE case_id=? AND action='case.confirmed'", (cid,)))
    first = page(web, cid)
    change(ctx, cid)
    second = page(web, cid)
    assert click(web, cid, version=first["version"]).status_code == 409 and still_open(cid)
    out = at_the_same_time(*((n, lambda: click(web, cid, version=second["version"]).status_code) for n in range(3)))
    assert sorted(out.values()) == [200, 409, 409], out
    for tab in (first, second):
        assert click(web, cid, version=tab["version"]).status_code == 409
    assert db.get_case(cid)["resolution"] == second["text"] == OTHER
    assert len(db.q("SELECT 1 FROM audit_log WHERE case_id=? AND action='case.confirmed'", (cid,))) == before + 1
    assert len([e for e in events(cid) if e.endswith(f"Confirmed answer: {OTHER}")]) == 1


@ALL_KINDS
def test_a_page_from_before_reopening_cannot_confirm_the_same_words_again(waiting, web, users):
    cid, ctx, answer = waiting
    old = page(web, cid)["version"]
    workflow.reopen_case(users["riya"], cid, "It is still wrong.", wake=False)
    assert page(web, cid) is None and click(web, cid, version=old).status_code == 409
    ask(ctx, resolution=answer, instead_of_repair=answer)
    assert click(web, cid, version=old).status_code == 409 and still_open(cid)


def test_long_answers_that_differ_at_the_end_are_different_answers(new_case, web):
    cid, ctx = new_case()
    ask(ctx)
    db.add_message(cid, "agent", "Open the report page. " * 80 + "Then use the ledger export.", author_id="agent")
    old = page(web, cid)
    assert len(old["text"]) == confirmation.MAX_ANSWER and old["text"].endswith(" …")                       # one can see that there is more
    db.add_message(cid, "agent", "Open the report page. " * 80 + "Then ask the branch.", author_id="agent")
    assert page(web, cid)["text"] == old["text"] and click(web, cid, version=old["version"]).status_code == 409 and still_open(cid)


def test_an_agent_that_keeps_changing_its_answer(new_case, users, web):
    """Pages are read and buttons pressed while the answer changes all the time. Every confirmation is the text on that page."""
    cid, ctx = new_case()
    ask(ctx, resolution="Answer 0")
    done, shown, refused_clicks = threading.Event(), [], []

    def agent():
        for n in range(1, 41):
            run(ctx, "set_status", status="awaiting_validation", reason="please check", resolution=f"Answer {n}")
            time.sleep(0.05 * (n % 5))                                                                     # so that some clicks are in time and some are not
        done.set()

    def riya():
        while not done.is_set():
            if tab := cases.get_case(cid, users["riya"])["to_confirm"]:
                try:
                    cases.confirm(cid, ConfirmIn(version=tab["version"]), users["riya"])
                except HTTPException as e:
                    assert e.status_code == 409
                    refused_clicks.append(tab["text"])
                else:
                    shown.append(tab["text"])
                    workflow.reopen_case(users["riya"], cid, "It is still wrong.", wake=False)
    out = at_the_same_time(("agent", agent), ("riya", riya))
    assert out == {"agent": None, "riya": None}
    recorded = [r["details"]["answer"] for r in db.q("SELECT details FROM audit_log WHERE case_id=? AND action='case.confirmed' ORDER BY id", (cid,))]
    assert recorded == shown and len(shown) + len(refused_clicks) > 3
    print(f"confirmed {len(shown)}, refused {len(refused_clicks)}")
