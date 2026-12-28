"""Defects D-1 to D-6, found in a live run: each test fails on the code of that run."""
import json

import pytest
from conftest import run
from test_bug_resolution import FULL_FIX, REGRESSION_TEST, classify_bug, reproduce, verify

from resolver import claims, config, db, llm, workflow
from resolver.agent import context, orchestrator, tools_case, tools_fix
from resolver.llm import LLMError
from resolver.llm.fake import FakeLLM, call

EARLIER = "The collections total on the dashboard is lower than the finance ledger this week."
LATER = "Dashboard collections total is lower than the finance ledger."


def replies(cid):
    return [m["content"] for m in db.q("SELECT content FROM messages WHERE case_id=? AND author_type='agent' ORDER BY id", (cid,))]


def told(recipient, cid):
    return [n["message"] for n in db.q("SELECT message FROM notifications WHERE recipient=? AND case_id=? ORDER BY id", (recipient, cid))]


def pair(new_case, first="neha", second="riya"):
    a, _ = new_case(EARLIER, first)
    db.update_case(a, status="investigating")
    b, ctx = new_case(LATER, second)
    assert [m["case_id"] for m in tools_case.strong_matches(b)] == [a]
    return a, b, ctx


def repair(ctx, new_files=(REGRESSION_TEST,), edits=FULL_FIX, **kw):
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=list(edits), new_files=list(new_files), **kw)
    assert ok, out
    return json.loads(out)["attempt_id"]


def verified(ctx):
    classify_bug(ctx)
    a = repair(ctx)
    ok, out = run(ctx, "run_tests", attempt_id=a)
    assert json.loads(out)["regression_test"]["status"] == "proven", out
    reproduce(ctx)
    assert verify(ctx, a)["status"] == "passed"
    return a


def blocked(ctx):
    """A right repair, stopped by a test that has nothing to do with it."""
    db.execute("INSERT OR REPLACE INTO faults (name, enabled) VALUES ('tests_fail', 1)")
    classify_bug(ctx)
    reproduce(ctx)
    a = repair(ctx)
    ok, out = run(ctx, "run_tests", attempt_id=a)
    assert ok, out
    return a, json.loads(out)


# ------------------------------------------------------------------ D-1: a right reference with the case's own number

@pytest.mark.parametrize("tool", ["mark_duplicate", "dismiss_duplicate"])
def test_the_own_number_next_to_a_valid_reference_is_ignored(new_case, tool):
    a, b, ctx = pair(new_case)
    ref = tools_case.match_ref(b, db.get_case(a))
    text = {"mark_duplicate": {"rationale": "the same total and the same ledger"},
            "dismiss_duplicate": {"reason": "This one is about the export file, not the screen"}}[tool]
    ok, out = run(ctx, tool, original_case_id=b, match_ref=f" {ref} ", **text)
    assert ok, out
    if tool == "mark_duplicate":
        assert db.get_case(b)["duplicate_of"] == a and db.get_case(b)["status"] == "duplicate"
    else:
        assert db.q1("SELECT other_case_id FROM duplicate_checks WHERE case_id=?", (b,))["other_case_id"] == a


def test_a_reference_and_another_number_are_never_guessed_between(new_case):
    a, b, ctx = pair(new_case)
    third, _ = new_case("Please add a dark theme.", "riya")
    ref = tools_case.match_ref(b, db.get_case(a))
    answers = {run(ctx, "mark_duplicate", original_case_id=n, match_ref=ref, rationale="the same total")[1] for n in (a, third)}
    assert len(answers) == 1 and "only match_ref" in answers.pop()        # the answer never says which number the reference hides
    assert db.get_case(b)["duplicate_of"] is None
    ok, _ = run(ctx, "mark_duplicate", match_ref=ref, rationale="the same total")
    assert ok


def test_a_wrong_link_says_what_would_be_right(new_case):
    a, b, ctx = pair(new_case)
    ref = tools_case.match_ref(b, db.get_case(a))
    for args in ({"original_case_id": b}, {"match_ref": "match-00000000"}, {}, {"original_case_id": 999}):
        ok, out = run(ctx, "mark_duplicate", rationale="the same total", **args)
        assert not ok and ref in out, (args, out)                           # the open match, ready to copy
        assert f"#{a}" not in out
    assert "own number" in run(ctx, "mark_duplicate", rationale="the same total", original_case_id=b)[1]


def test_an_open_case_number_and_its_reference_agree(new_case):
    a, _ = new_case(EARLIER, "riya")
    b, ctx = new_case(LATER, "riya")
    ok, out = run(ctx, "mark_duplicate", original_case_id=a, match_ref=tools_case.match_ref(b, db.get_case(a)), rationale="the same total")
    assert ok and db.get_case(b)["duplicate_of"] == a, out


def test_everyone_in_a_chain_of_duplicates_hears_the_result(new_case):
    a, b, ctx_b = pair(new_case)
    c, ctx_c = new_case(LATER, "arjun")
    assert run(ctx_c, "mark_duplicate", match_ref=tools_case.match_ref(c, db.get_case(b)), rationale="the same total")[0]
    assert run(ctx_b, "mark_duplicate", match_ref=tools_case.match_ref(b, db.get_case(a)), rationale="the same total")[0]
    tools_case.notify_linked_duplicates(a, "resolved")
    assert len(told("riya", b)) == 1 and len(told("arjun", c)) == 1


def test_a_linked_case_gets_no_repair_of_its_own(new_case):
    a, b, ctx = pair(new_case)
    classify_bug(ctx)
    assert run(ctx, "mark_duplicate", match_ref=tools_case.match_ref(b, db.get_case(a)), rationale="the same total")[0]
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX)
    assert not ok and "linked as a duplicate" in out
    ok, out = run(ctx, "escalate_to_engineering", summary="s", severity="low", evidence=["e"], hypotheses=["OPEN: h"])
    assert not ok and db.get_case(b)["status"] == "duplicate" and not db.q("SELECT 1 FROM tickets")
    assert run(ctx, "set_status", status="reopened", reason="The requester means the export file.")[0]
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX)
    assert "linked as a duplicate" not in out


# ------------------------------------------------------------------ D-2: an empty closing answer

SEARCH = [call("list_source_files")]


@pytest.mark.parametrize("closing", ["", "   ", [call("open_pull_request", attempt_id=1, title="t", description="d")]])
def test_an_empty_wrap_up_does_not_stop_the_work(new_case, monkeypatch, closing):
    cid, ctx = new_case()
    a = verified(ctx)
    monkeypatch.setattr(config.settings, "max_agent_steps", 2)
    fake = FakeLLM([SEARCH, [call("describe_database")], closing,
                    [call("open_pull_request", attempt_id=a, title="Correct the totals", description="d")],
                    "A repair is waiting for an engineer's review.", "A repair is waiting for an engineer's review."])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert db.get_case(cid)["status"] == "awaiting_review" and db.get_case(cid)["needs_human"] == 0
    assert len(db.q("SELECT 1 FROM pull_requests WHERE case_id=?", (cid,))) == 1
    first = replies(cid)[0]
    assert "without reaching a conclusion" not in first and "passed all checks" in first
    assert "not verified" not in first and claims.check(cid, first) == []
    assert "open_pull_request(attempt_id=" in fake.requests[3][0]["content"]       # the next step stands in the case file


def test_a_linked_case_does_not_go_on_after_an_empty_wrap_up(new_case, monkeypatch):
    first, _ = new_case(EARLIER, "riya")
    cid, _ = new_case(LATER, "riya")
    monkeypatch.setattr(config.settings, "max_agent_steps", 1)
    fake = FakeLLM([[call("mark_duplicate", original_case_id=first, rationale="the same dashboard and the same days")], "", "unused"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert db.get_case(cid)["status"] == "duplicate" and len(fake.requests) == 2 and not db.get_case(cid)["needs_human"]
    assert "Linked to an earlier report" in replies(cid)[-1] and "still looking" not in replies(cid)[-1]


def test_empty_answers_for_ever_end_in_bounded_time_and_with_a_person(new_case, monkeypatch):
    cid, ctx = new_case()
    a = verified(ctx)
    monkeypatch.setattr(config.settings, "max_agent_steps", 2)
    monkeypatch.setattr(config.settings, "max_continuations", 1)

    class Silent(FakeLLM):
        def chat(self, messages, tools=None):
            self.script = [SEARCH if tools and len(self.requests) % 3 == 0 else [call("describe_database")] if tools else ""]
            return super().chat(messages, tools)
    fake = Silent([])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert len(fake.requests) <= 8                                                  # 2 rounds of 2 steps and their closing calls
    assert db.get_case(cid)["needs_human"] == 1 and db.get_case(cid)["busy"] == 0
    assert not db.q("SELECT 1 FROM pull_requests")                                  # the platform never submits by itself
    engineers = [m for m in told("role:engineer", cid) if "not submitted" in m]
    assert len(engineers) == 1 and f"attempt_id {a}" not in engineers[0]
    assert all("without reaching a conclusion" not in r for r in replies(cid))
    assert len(set(replies(cid))) == len(replies(cid))                              # the same facts are not posted twice
    assert db.q1("SELECT 1 FROM followups WHERE case_id=? AND status='pending'", (cid,))
    orchestrator.run_turn(cid, "followup")
    assert len([m for m in told("role:engineer", cid) if "not submitted" in m]) == 1


def test_an_empty_answer_in_the_middle_gets_another_step_with_tools(new_case):
    cid, ctx = new_case()
    a = verified(ctx)
    fake = FakeLLM(["", [call("open_pull_request", attempt_id=a, title="Correct the totals", description="d")],
                    "A repair is waiting for an engineer's review.", "A repair is waiting for an engineer's review."])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert db.q1("SELECT status FROM pull_requests WHERE case_id=?", (cid,))["status"] == "open"
    assert all(m.get("content") or m.get("tool_calls") for m in fake.requests[1])   # no empty message is sent back to the provider


def test_a_verified_repair_is_not_forgotten_when_the_agent_says_goodbye(new_case):
    cid, ctx = new_case()
    a = verified(ctx)
    fake = FakeLLM(["I found the cause and will keep you posted.",
                    [call("open_pull_request", attempt_id=a, title="Correct the totals", description="d")],
                    "A repair is waiting for an engineer's review.", "A repair is waiting for an engineer's review."])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert db.q1("SELECT status FROM pull_requests WHERE case_id=?", (cid,)) and len(replies(cid)) == 1
    assert "not submitted" in fake.requests[1][-1]["content"]


def test_the_agent_may_decline_and_is_asked_only_once(new_case):
    cid, ctx = new_case()
    verified(ctx)
    fake = FakeLLM(["Which day do you mean?", "Before I hand it in: which day do you mean?"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert replies(cid) == ["Before I hand it in: which day do you mean?"] and not db.q("SELECT 1 FROM pull_requests")


def test_a_rejected_or_submitted_repair_is_not_offered_again(new_case, users):
    from resolver import workflow
    cid, ctx = new_case()
    a = verified(ctx)
    assert tools_fix.unsubmitted(cid)["id"] == a
    assert run(ctx, "open_pull_request", attempt_id=a, title="t", description="d")[0]
    assert tools_fix.unsubmitted(cid) is None
    workflow.decide_approval(users["dev"], db.q1("SELECT id FROM approvals WHERE kind='pr_merge'")["id"], "rejected", "Too broad.", wake=False)
    assert tools_fix.unsubmitted(cid) is None


def test_an_outage_during_the_wrap_up_reports_facts_and_asks_a_person(new_case, monkeypatch):
    cid, ctx = new_case()
    verified(ctx)
    monkeypatch.setattr(config.settings, "max_agent_steps", 1)
    llm.set_llm(FakeLLM([SEARCH, LLMError("down")]))
    orchestrator.run_turn(cid)
    (reply,) = replies(cid)
    assert "passed all checks" in reply and "without reaching" not in reply and db.get_case(cid)["needs_human"] == 1


def test_the_recorded_status_tells_verified_from_unverified(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    repair(ctx)
    assert "not verified yet" in str(claims.status_items(cid))
    cid, ctx = new_case("The totals in the monthly file look odd.")
    verified(ctx)
    shown = str(claims.status_items(cid))
    assert "not verified yet" not in shown and "not been sent for review" in shown


# ------------------------------------------------------------------ D-3: a dismissal has to name a difference

@pytest.mark.parametrize("reason", [
    "Although similar in topic, this case is handled directly by our engineering fix and regression testing.",
    "This is a different problem and it is not the same as the other case.",
    f"The dashboard collections total here is being repaired separately under case #2.",
    "I have already started the repair for this requester, so I will finish it.",
    "The wrong numbers in this report are a separate issue that I am working on.",
])
def test_a_reason_without_a_difference_is_refused(new_case, reason):
    _, b, ctx = pair(new_case)
    ok, out = run(ctx, "dismiss_duplicate", match_ref=tools_case.redact_matches(b, tools_case.strong_matches(b))[0]["ref"], reason=reason)
    assert not ok and "mark_duplicate" in out, out
    assert tools_case.strong_matches(b) and not db.q("SELECT 1 FROM duplicate_checks")
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX)
    assert not ok and "Decide first" in out


@pytest.mark.parametrize("reason", [
    "This one is about the downloaded export file, the other about the screen.",
    "The other report covers this week, here the requester means 3 November.",
    "Here only the BNPL portfolio is affected, not every loan.",
    "This requester cannot open the page at all: a missing permission.",
    "Here the calls start too early, it is not about amounts.",
])
def test_a_named_difference_is_kept_but_waits_for_confirmation(new_case, users, reason):
    """This test used to expect that the match is settled (test_a_named_difference_is_accepted). That was the defect of the third review:
    neither report says any of this, so the agent's word alone may not let a second repair start."""
    a, b, ctx = pair(new_case)
    classify_bug(ctx)
    ok, out = run(ctx, "dismiss_duplicate", match_ref=tools_case.match_ref(b, db.get_case(a)), reason=reason)
    assert ok and "not confirmed" in out, out
    assert [m["case_id"] for m in tools_case.strong_matches(b)] == [a]
    fix = dict(hypothesis="h", root_cause="r", edits=FULL_FIX)
    assert not run(ctx, "propose_fix", **fix)[0]
    workflow.decide_duplicate(users["dev"], b, a, True, "Compared both reports.", wake=False)
    assert tools_case.strong_matches(b) == [] and run(ctx, "propose_fix", **fix)[0]


def test_staff_are_told_when_the_other_case_could_not_be_read(new_case):
    a, b, ctx = pair(new_case)
    assert run(ctx, "dismiss_duplicate", match_ref=tools_case.match_ref(b, db.get_case(a)), reason="Here it is the export file, not the screen.")[0]
    assert any("could not read" in m for m in told("role:pm", b))
    c, _ = new_case(EARLIER, "riya")
    d, ctx = new_case(LATER, "riya")
    for m in tools_case.strong_matches(d):
        run(ctx, "dismiss_duplicate", original_case_id=m["case_id"], reason="Here it is the export file, not the screen.")
    assert db.q1("SELECT 1 FROM duplicate_checks WHERE case_id=? AND other_case_id=?", (d, c))
    assert not any(f"#{c}" in m for m in told("role:pm", d))                          # that one it could read


def test_the_open_match_stands_at_the_top_and_is_repeated(new_case, monkeypatch):
    a, b, ctx = pair(new_case)
    text = context.render_case_file(b)
    ref = tools_case.match_ref(b, db.get_case(a))
    assert text.index("DECIDE FIRST") < text.index("## Classification") and ref in text.split("## Classification")[0]
    steps = [[call("search_knowledge", query=w)] for w in ("ledger", "total", "finance", "policy", "dashboard")]
    fake = FakeLLM([*steps, "Which day do you mean?"])
    llm.set_llm(fake)
    orchestrator.run_turn(b)
    noted = [i for i, r in enumerate(fake.requests) if "not decided" in str(r[-1]["content"])]
    assert len(noted) == 1 and noted[0] <= 4
    assert run(ctx, "mark_duplicate", match_ref=ref, rationale="the same total")[0]
    assert "DECIDE FIRST" not in context.render_case_file(b)


def test_a_refused_action_is_brought_up_again_once(new_case):
    cid, _ = new_case()
    fake = FakeLLM([[call("set_status", status="resolved", reason="r", resolution="x")],
                    *[[call("search_knowledge", query=w)] for w in ("ledger", "total", "finance", "policy", "dashboard", "calls")], "Which day?"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    noted = [i for i, r in enumerate(fake.requests) if "set_status was refused" in str(r[-1]["content"])]
    assert len(noted) == 1 and noted[0] > 1


# ------------------------------------------------------------------ D-4: claims about a repair that nothing proves

@pytest.mark.parametrize("text", [
    "Dashboard mismatch bug identified and fixed in the query logic.",
    "Root cause found and corrected.",
    "Issue resolved in the calculation.",
    "The problem was diagnosed and repaired by the change.",
    "Correcting this query successfully resolves the discrepancy across all portfolios.",
    "This change completely eliminates the mismatch.",
    "I am coordinating with engineering on this.",
    "We are in close contact with the Finance team.",
])
def test_more_ways_of_claiming_a_result_are_found(new_case, text):
    cid, ctx = new_case()
    blocked(ctx)
    assert claims.check(cid, text), text


@pytest.mark.parametrize("text", [
    "Attempt #1 changes the date filter and the status filter.",
    "The bug is identified, but it is not fixed.",
    "The issue can be resolved in the calculation once an engineer has looked at it.",
    "The mismatch still has to be corrected.",
    "I will work with engineering once the case is escalated.",
    "A similar defect was found and fixed in BUG-101.",
    "The problem lies in the corrected total of the ledger.",
    "An error in the date filter shifts late payments to the wrong day.",
    "I have not been in contact with Finance.",
])
def test_ordinary_sentences_still_pass(new_case, text):
    cid, ctx = new_case()
    blocked(ctx)
    assert claims.check(cid, text) == [], (text, claims.check(cid, text))


def test_ticket_and_notification_start_with_the_recorded_facts(new_case):
    cid, ctx = new_case()
    blocked(ctx)
    ok, out = run(ctx, "escalate_to_engineering", summary="Mismatch bug identified and fixed in the query. The totals are off on many days.",
                  severity="medium", evidence=["Attempt 1 changes the date filter."], hypotheses=["CONFIRMED: the day is taken in UTC"],
                  suggested_next_steps=["Update the assertions of the month-end test to the new figures."])
    assert ok, out
    ticket = db.q1("SELECT description FROM tickets WHERE case_id=?", (cid,))["description"]
    assert "identified and fixed" not in ticket and "The totals are off on many days." in ticket
    assert "only be changed after an engineer has established" in ticket
    note = told("role:engineer", cid)[-1]
    assert "identified and fixed" not in note and note.index("No repair was verified") < note.index("The totals are off")


def test_the_reply_after_a_handover_says_that_no_repair_is_proven(new_case):
    cid, ctx = new_case()
    blocked(ctx)
    evasive = "I have escalated the fix to engineering. I will keep you posted as soon as the review is complete."
    fake = FakeLLM([[call("escalate_to_engineering", summary="s", severity="high", evidence=["e"], hypotheses=["OPEN: h"])], evasive, evasive])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    (reply,) = replies(cid)
    assert reply.startswith("I have escalated the fix") and "no repair has passed all checks" in reply
    assert "no repair has passed all checks" in fake.requests[2][-1]["content"].lower() and len(fake.requests) == 3
    llm.set_llm(FakeLLM(["You are welcome."]))
    orchestrator.run_turn(cid)
    assert replies(cid)[-1] == "You are welcome."                                   # small talk stays small talk
    honest = "The repair did not pass all checks, so engineering has it now (TKT-1). Nothing was changed."
    llm.set_llm(FakeLLM([honest]))
    orchestrator.run_turn(cid)
    assert replies(cid)[-1] == honest


def test_case_notes_do_not_keep_a_false_claim(new_case):
    cid, ctx = new_case()
    blocked(ctx)
    ok, out = run(ctx, "update_case_record", summary="The day is taken in UTC. The bug was found and fixed.")
    assert ok and "warning" in out
    kept = db.get_case(cid)["summary"]
    assert "The day is taken in UTC." in kept and "found and fixed" not in kept


# -- an existing test fails: measured, not guessed

def test_an_unrelated_failing_test_is_measured_on_the_unchanged_code(new_case):
    cid, ctx = new_case()
    a, res = blocked(ctx)
    failure = db.q1("SELECT failure FROM fix_attempts WHERE id=?", (a,))["failure"]
    assert failure["kind"] == "existing_test" and failure["unrelated"] is True and not failure["correctable"]
    assert "without the repair" in failure["detail"] and "no code of the service" in failure["detail"]
    assert "escalate_to_engineering" in res["guidance"]
    for text in ("The month-end test fails because it asserts against old, uncorrected figures.",
                 "An existing baseline check still compares with the previous values.",
                 "The existing tests need updating to reflect the correct calculation."):
        assert claims.check(cid, text), text
    for text in ("The month-end test fails, and it also fails without the repair.", "I do not know why the month-end test fails.",
                 "The old figures on the dashboard were too low."):
        assert claims.check(cid, text) == [], text


def test_a_test_broken_by_the_repair_is_called_that(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    a = repair(ctx, new_files=(), edits=FULL_FIX[:1])                                # total and channels no longer agree
    run(ctx, "run_tests", attempt_id=a)
    failure = db.q1("SELECT failure FROM fix_attempts WHERE id=?", (a,))["failure"]
    assert failure["kind"] == "existing_test" and failure["unrelated"] is False and "passes without the repair" in failure["detail"]


def test_a_repair_that_cannot_pass_is_not_left_lying(new_case):
    """The agent is told once to hand the case over. If it still stops, engineers hear about it, once."""
    cid, ctx = new_case()
    blocked(ctx)
    model = FakeLLM(["I found the cause."] * 4)
    llm.set_llm(model)
    orchestrator.run_turn(cid)
    assert "escalate_to_engineering now" in model.requests[1][-1]["content"] and len(model.requests) == 2
    assert db.get_case(cid)["needs_human"]
    orchestrator.run_turn(cid)
    told = [n["message"] for n in db.q("SELECT message FROM notifications WHERE recipient='role:engineer'")]
    assert len(told) == 1 and "fails in the same way without the repair" in told[0] and "Nothing was deployed" in told[0]


def test_the_reminder_compares_the_reply_with_the_records_in_the_same_call(new_case):
    cid, ctx = new_case()
    blocked(ctx)
    fake = FakeLLM(["The fix passed all tests and is live.", "Attempt #1 is blocked by a test that also fails without it. Nothing was changed."])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    check = fake.requests[1][-1]["content"]
    assert len(fake.requests) == 2 and "Fix attempt #1: tests failed" in check and "These sentences are wrong" in check
    assert replies(cid) == ["Attempt #1 is blocked by a test that also fails without it. Nothing was changed."]


def test_a_blocked_repair_is_handed_over_on_the_reminder(new_case):
    cid, ctx = new_case()
    blocked(ctx)
    llm.set_llm(FakeLLM(["I found the cause.", [call("escalate_to_engineering", summary="An unrelated test blocks the repair.", severity="high",
                                                     evidence=["the test also fails without the repair"], hypotheses=["OPEN: who owns the test"])],
                         "I handed this over to engineering. No repair has passed all checks, and nothing was changed."]))
    orchestrator.run_turn(cid)
    assert db.get_case(cid)["status"] == "escalated"
    assert len(db.q("SELECT 1 FROM tickets WHERE case_id=? AND kind='bug_escalation'", (cid,))) == 1
    assert not db.q("SELECT 1 FROM audit_log WHERE action='fix.blocked'")


# ------------------------------------------------------------------ D-5: searching the own repair

def test_code_search_reads_the_cases_own_attempt(new_case):
    cid, ctx = new_case()
    a, _ = blocked(ctx)
    ok, out = run(ctx, "search_code", pattern="month_end")
    assert ok and out.startswith("no matches") and f"attempt_id={a}" in out                # and says where it would find something
    ok, out = run(ctx, "search_code", pattern="month_end", attempt_id=a)
    assert ok and "tests/test_month_end_export.py:1" in out
    ok, out = run(ctx, "search_code", pattern="nowhere_to_be_found")
    assert out == "no matches"
    ok, out = run(ctx, "read_source_file", path="tests/test_month_end_export.py")
    assert not ok and f"attempt_id={a}" in out


def test_code_search_never_reaches_another_cases_attempt(new_case):
    _, ctx = new_case()
    a, _ = blocked(ctx)
    _, other = new_case("The export file is empty.", "arjun")
    ok, out = run(other, "search_code", pattern="month_end", attempt_id=a)
    assert not ok and "not found for this case" in out
    ok, out = run(other, "search_code", pattern="month_end")
    assert out == "no matches"
    assert "attempt" not in run(other, "read_source_file", path="tests/test_month_end_export.py")[1]


def test_an_edit_that_is_already_done_says_so(new_case):
    _, ctx = new_case()
    a, _ = blocked(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=FULL_FIX, base_attempt_id=a)
    assert not ok and "already contains" in out and "no attempt was consumed" in out


# ------------------------------------------------------------------ D-6: a repair request describes a repair

@pytest.mark.parametrize("text", [
    "Fixed two issues in the summary of the dashboard:\n1. The day was taken in UTC.\n2. Bounced payments were counted.",
    "Corrected the date filter. The mismatch is resolved by counting successful payments only.",
    "This change has fixed the channel split; the totals are now corrected.",
])
def test_a_repair_request_keeps_its_description(new_case, text):
    cid, ctx = new_case()
    a = verified(ctx)
    ok, out = run(ctx, "open_pull_request", attempt_id=a, title="Fixed the dashboard totals", description=text)
    assert ok, out
    pr = db.q1("SELECT title, description FROM pull_requests WHERE case_id=?", (cid,))
    assert pr["description"].startswith(text) and pr["title"] == "Fixed the dashboard totals" and "Removed by the platform" not in pr["description"]


@pytest.mark.parametrize("text", [
    "The fix has been deployed to production.",
    "The problem is fixed in production.",
    "Finance has approved this change.",
    "The live dashboard is now working correctly.",
    "It is already fixed for all users.",
])
def test_a_repair_request_still_loses_a_false_claim(new_case, text):
    cid, ctx = new_case()
    a = verified(ctx)
    ok, out = run(ctx, "open_pull_request", attempt_id=a, title="t", description=f"The day was taken in UTC. {text}")
    assert ok, out
    body = db.q1("SELECT description FROM pull_requests WHERE case_id=?", (cid,))["description"]
    assert text not in body and body.startswith("The day was taken in UTC.")


def test_the_same_words_to_the_requester_are_still_a_false_claim(new_case):
    cid, ctx = new_case()
    a = verified(ctx)
    assert run(ctx, "open_pull_request", attempt_id=a, title="t", description="d")[0]
    assert claims.check(cid, "Fixed two issues in the dashboard summary.")


# ------------------------------------------------------------------ an assumption the requester never made

def test_a_day_the_agent_chose_is_said_and_asked_about_once(new_case):
    cid, ctx = new_case("The dashboard numbers for one portfolio do not add up.")
    a = verified(ctx)
    run(ctx, "open_pull_request", attempt_id=a, title="t", description="d")
    same = "A repair is waiting for an engineer's review (PR-1)."
    llm.set_llm(FakeLLM([same, same]))
    orchestrator.run_turn(cid)
    assert replies(cid)[0].startswith(same) and "9 December 2026" in replies(cid)[0] and replies(cid)[0].endswith("?")
    llm.set_llm(FakeLLM([same, same]))
    orchestrator.run_turn(cid)
    assert replies(cid)[-1] == same


@pytest.mark.parametrize("words", ["The dashboard total for 2026-12-09 is wrong.", "The dashboard total of 9 Dec is wrong.",
                                   "Since yesterday the dashboard total is wrong.", "The dashboard total is wrong every day."])
def test_a_day_the_requester_named_is_not_asked_again(new_case, words):
    cid, ctx = new_case(words)
    a = verified(ctx)
    run(ctx, "open_pull_request", attempt_id=a, title="t", description="d")
    same = "A repair is waiting for an engineer's review (PR-1)."
    llm.set_llm(FakeLLM([same, same]))
    orchestrator.run_turn(cid)
    assert replies(cid) == [same]
