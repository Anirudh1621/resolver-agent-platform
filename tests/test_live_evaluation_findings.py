"""Regression tests for the findings of the final live evaluation (one run of 15 scenarios, December 2026).

Each group starts with the situation the live run showed, in different words, and then the nearby cases that must keep
working. None of them needs a model.
"""
import json

import pytest
from conftest import run

from resolver import auth, claims, db, decisions, workflow


def say(users, cid, who, text):
    workflow.post_message(users[who], cid, text, wake=False)
    return db.q1("SELECT MAX(id) AS id FROM messages WHERE case_id=?", (cid,))["id"]


def record(ctx, who, msg, statement, topic="scope"):
    ok, out = run(ctx, "record_decision", topic=topic, statement=statement, status="agreed", source_user=who, evidence_message_id=msg)
    assert ok, out
    return json.loads(out)


# ------------------------------------------------------------------ 1. agreement written after (or around) the decision

@pytest.mark.parametrize("message, statement", [
    # the decision first, then an explicit confirmation that points back to it (the live S4 pattern, other words)
    ("Final scope: the export covers personal loans and BNPL. That is agreed from my side.", "The export covers personal loans and BNPL"),
    ("Weekly summaries go to team leads. I agree with that.", "Weekly summaries go to team leads"),
    ("Reminders start three days before the due date. That's confirmed from my end as the owner of the reminder process.",
     "Reminders start three days before the due date"),
    # the confirmation first, with who is speaking
    ("Agreed from my side: the export covers personal loans and BNPL.", "The export covers personal loans and BNPL"),
    ("Confirmed by me as the head of collections: weekly summaries go to team leads.", "Weekly summaries go to team leads"),
])
def test_an_explicit_confirmation_next_to_the_decision_locks_it(message, statement):
    assert decisions.assess(message, statement) == (True, "")


def test_the_live_s4_message_is_recognised():
    """Replay of the saved S4 message and the statement the agent recorded (both from the live evidence)."""
    message = ("To confirm the scope decision: next-best-action suggestions must cover ALL DPD buckets, including 90+ DPD. "
               "That is agreed from my side as the owner of collections ops.")
    assert decisions.assess(message, "Next-best-action suggestions must cover ALL DPD buckets, including 90+ DPD.") == (True, "")


@pytest.mark.parametrize("message, statement", [
    ("The export covers managers only. That is agreed by Neha.", "The export covers managers only"),               # someone else
    ("The export covers managers only. That is what Neha agreed.", "The export covers managers only"),
    ("The export covers managers only. That is agreed, but only for the pilot.", "The export covers managers only"),  # partial
    ("The export covers managers only. Is that agreed?", "The export covers managers only"),                        # a question
    ("The export covers managers only. That is not agreed from my side.", "The export covers managers only"),       # negative
    ("The export covers managers only. That would be agreed if Finance signs off.", "The export covers managers only"),
    ("If we go ahead, the export covers managers only. That is agreed from my side.", "The export covers managers only"),
    ("We need the export to cover managers only. Thanks from my side.", "The export covers managers only"),         # a request
    ("The export covers managers only. That is agreed as a pilot.", "The export covers managers only"),             # changes scope
    ("The export covers managers only. That is agreed from my side as the owner of PL only.", "The export covers managers only"),
    # two decisions and one "that": which one was agreed is not clear, so neither is locked
    ("The export covers managers only. Reminders go out at 9 AM. That is agreed from my side.", "The export covers managers only"),
    ("The export covers managers only. Reminders go out at 9 AM. That is agreed from my side.", "Reminders go out at 9 AM"),
    # agreeing to a different, larger statement does not lock a part of it
    ("The export covers managers and credit cards are out of scope. That is agreed from my side.", "The export covers managers"),
])
def test_unclear_partial_or_borrowed_agreement_stays_proposed(message, statement):
    assert decisions.assess(message, statement)[0] is False


def test_a_confirmation_from_the_requester_locks_the_decision_through_the_tool(new_case, users):
    cid, ctx = new_case("We need reminder emails for every portfolio.", user="arjun")
    msg = say(users, cid, "arjun", "Final scope: reminders cover every portfolio. That is agreed from my side as the owner of collections ops.")
    out = record(ctx, "arjun", msg, "Reminders cover every portfolio")
    row = db.q1("SELECT * FROM decisions WHERE id=?", (out["decision_id"],))
    assert out["status"] == "agreed" and row["agreed_by"] == "arjun" and row["confirmed_via"] == "message"


def test_a_later_correction_still_unlocks_it(new_case, users):
    cid, ctx = new_case("We need reminder emails for every portfolio.", user="arjun")
    msg = say(users, cid, "arjun", "Final scope: reminders cover every portfolio. That is agreed from my side.")
    say(users, cid, "arjun", "Sorry, not credit cards: reminders cover every portfolio except credit cards.")
    assert record(ctx, "arjun", msg, "Reminders cover every portfolio")["status"] == "proposed"


# ------------------------------------------------------------------ 1b. replies must not say that a waiting decision was agreed

def _waiting_decision(new_case, users):
    cid, ctx = new_case("We need reminder emails for every portfolio.", user="arjun")
    out = record(ctx, "arjun", say(users, cid, "arjun", "We want reminders for every portfolio."), "Reminders cover every portfolio")
    assert out["status"] == "proposed"
    return cid


@pytest.mark.parametrize("reply", [
    "{first} {last} (Head of Collections Operations) requested and agreed that reminders cover every portfolio.",
    "Thank you for confirming that reminders cover every portfolio.",
])
def test_a_reply_cannot_credit_an_agreement_that_is_still_waiting(new_case, users, reply):
    cid = _waiting_decision(new_case, users)
    first, last = auth.get_user("arjun")["name"].split()[:2]
    problems = claims.check(cid, reply.format(first=first, last=last), for_reader=True)
    assert any("has not confirmed" in p.reason for p in problems), problems


def test_a_reply_may_still_say_what_is_waiting(new_case, users):
    cid = _waiting_decision(new_case, users)
    first = auth.get_user("arjun")["name"].split()[0]
    reply = f"{first}, could you confirm that reminders cover every portfolio? Your request is recorded as a proposal."
    assert not [p for p in claims.check(cid, reply, for_reader=True) if "has not confirmed" in p.reason]


# ------------------------------------------------------------------ 2. an empty answer is not a wrong figure

def _days():
    from resolver import verification
    days, portfolios = verification.data_coverage()
    after = f"{int(days[-1][:4]) + 1}{days[-1][4:]}"          # a year after the data ends
    return days, portfolios, after


def _api(ctx, **params):
    ok, out = run(ctx, "call_service_api", path="/dashboard/summary", params=params)
    assert ok, out
    return json.loads(out)


def test_a_day_without_records_is_reported_as_no_data(new_case):
    cid, ctx = new_case()
    days, _, after = _days()
    out = _api(ctx, date=after)
    assert after in out["data_coverage"] and days[0] in out["data_coverage"] and "not that the service is wrong" in out["data_coverage"]
    assert db.q1("SELECT 1 FROM findings WHERE case_id=? AND kind='no_data'", (cid,))
    assert "data_coverage" not in _api(ctx, date=days[-1])                       # a day with data gets no note
    assert "no loans are in portfolio" in _api(ctx, date=days[-1], portfolio="AUTO")["data_coverage"]
    assert "data_coverage" not in _api(ctx, date=days[-1], portfolio=_days()[1][0])


@pytest.mark.parametrize("sql, noted", [
    ("SELECT id FROM payments WHERE paid_at LIKE '2099-%'", True),                          # no rows
    ("SELECT COUNT(*), SUM(amount) FROM payments WHERE paid_at LIKE '2099-%'", True),       # COUNT 0, SUM empty
    ("SELECT COUNT(*) FROM payments", False),                                                # a real count
    ("SELECT status, COUNT(*) FROM payments GROUP BY status", False),
])
def test_an_empty_database_answer_says_what_it_does_not_show(new_case, sql, noted):
    _, ctx = new_case()
    ok, out = run(ctx, "query_database", sql=sql)
    assert ok and ("No record matched" in out) is noted, out


def test_a_reply_cannot_present_zeros_from_a_day_without_data_as_a_fault(new_case):
    cid, ctx = new_case()
    days, _, after = _days()
    zero = "Our initial checks show that the dashboard is returning zero collections and transactions for recent dates."
    assert not [p for p in claims.check(cid, zero, for_reader=True) if "missing data" in p.reason]   # nothing measured yet
    _api(ctx, date=after)
    assert any("missing data" in p.reason for p in claims.check(cid, zero, for_reader=True))
    for fine in (f"There are no records for {after}, which is after the data ends, so I checked {days[-1]} instead.",
                 f"On {days[-1]} the dashboard shows 0 transactions for one channel.",           # a day that has data
                 "The dashboard returned an error, so I will retry."):
        assert not [p for p in claims.check(cid, fine, for_reader=True) if "missing data" in p.reason], fine


# ------------------------------------------------------------------ 3. a linked duplicate promises only what the platform sends

def _linked(new_case):
    from test_live_findings import classify_bug, pair
    from resolver.agent import tools_case
    a, b, ctx = pair(new_case)
    classify_bug(ctx)
    ok, out = run(ctx, "mark_duplicate", match_ref=tools_case.match_ref(b, db.get_case(a)), rationale="Both report the same dashboard total.")
    assert ok, out
    return a, b


PROMISED = "I am following the linked investigation and will let you know as soon as an update or resolution is available."


def test_a_linked_report_cannot_promise_updates_nobody_will_send(new_case):
    a, b = _linked(new_case)
    assert any("only when that case is resolved or closed" in p.reason for p in claims.check(b, PROMISED, for_reader=True))
    cleaned = claims.clean(b, "Your report is linked to an existing investigation. " + PROMISED, "reply", for_reader=True)
    assert "let you know" not in cleaned
    assert "when that case is resolved or closed" in " ".join(claims.left_out(b, cleaned, taken_out=True))   # the real guarantee
    from resolver.agent import tools_product
    assert tools_product.ensure_followup(b, PROMISED, None) is None                                         # still nothing scheduled
    assert not db.q1("SELECT 1 FROM followups WHERE case_id=? AND status='pending'", (b,))


def test_the_resolution_message_to_a_linked_requester_still_arrives(new_case):
    from resolver.agent import tools_case
    a, b = _linked(new_case)
    tools_case.notify_linked_duplicates(a, "resolved")
    assert db.q1("SELECT 1 FROM messages WHERE case_id=? AND content LIKE '%linked to has been resolved%'", (b,))
    assert db.get_case(b)["status"] == "duplicate"                                                          # not reopened


def test_an_open_case_may_still_promise_an_update(new_case):
    cid, _ = new_case()
    assert not [p for p in claims.check(cid, PROMISED, for_reader=True) if "resolved or closed" in p.reason]


# ------------------------------------------------------------------ 4. legitimate notes the live run removed

from resolver import statements  # noqa: E402

REPORT = "The dialer is slow and the dashboard counts are wrong."


@pytest.mark.parametrize("sentence, removed", [
    ("The dialer is very slow.", False),                                                       # the requester's report, as a fact
    ("What was done:", False),                                                                 # a heading for the lines below
    ("The dashboard showed 45 transactions while finance counted 38; amounts also mismatched.", False),
    ("Exports keep failing for the BNPL portfolio.", False),
    # still removed: these can be read as "the problem is over"
    ("There are no errors any more.", True),
    ("The dashboard is fine.", True),
    ("The mismatch is gone.", True),
    ("Nothing is wrong with the dashboard.", True),
])
def test_a_note_that_the_problem_is_still_there_is_not_taken_for_an_outcome(sentence, removed):
    assert statements.unplaced(sentence, report=REPORT) is removed


def _conflict(new_case, users):
    cid, ctx = new_case("We need reminder emails for every portfolio.", user="arjun")
    did = record(ctx, "arjun", say(users, cid, "arjun", "Agreed: reminders cover every portfolio."), "Reminders cover every portfolio")["decision_id"]
    workflow.add_participant(users["priya"], cid, "neha")
    say(users, cid, "neha", "Reminders must not go to credit card accounts.")
    ok, out = run(ctx, "flag_conflict", decision_id=did, proposed_statement="Reminders must not go to credit card accounts",
                  domain="product", rationale="Finance objects to reminders for credit cards", raised_by="neha")
    assert ok, out
    return cid


def test_naming_the_parties_of_a_conflict_is_not_naming_a_decider(new_case, users):
    cid = _conflict(new_case, users)
    for fine in ("How should the Product Manager arbitrate the conflict between Arjun Mehta (Collections Ops) and Neha Verma (Finance)?",
                 "Check if Priya Nair has arbitrated the scope conflict between Arjun Mehta and Neha Verma."):
        assert not [p for p in claims.check(cid, fine, for_reader=True) if "can decide this conflict" in p.reason], fine
    assert any("can decide this conflict" in p.reason for p in claims.check(cid, "Neha Verma (Finance) will decide this conflict.", for_reader=True))


def test_the_word_correction_does_not_call_an_amount_correct():
    from resolver import evidence
    def truth(sentence, amount):
        return evidence.claim(sentence, sentence.index(amount), amount).truth
    assert not truth("Today the dashboard shows 255,860.00; after the correction is deployed it will show 312,360.00.", "255,860.00")
    assert truth("The correct figure is 312,360.00.", "312,360.00")
    assert truth("The corrected total is 312,360.00.", "312,360.00")


def test_a_sentence_about_a_repair_gets_no_exemption_from_its_fault_word():
    assert statements.unplaced("Our verified fix (PR-1) correctly addresses this discrepancy.", report=REPORT)


# ------------------------------------------------------------------ 5. after the independent review of this pass

def test_a_portfolio_without_loans_counts_as_no_data_even_on_a_day_with_data(new_case):
    cid, ctx = new_case()
    days, portfolios, _ = _days()
    _api(ctx, date=days[0], portfolio="MORTGAGE")
    for wrong in (f"On {days[0]} the dashboard reports zero collections for MORTGAGE, so the totals are broken.",
                  "The dashboard returns no transactions for the MORTGAGE portfolio, which is a fault.",
                  f"On {days[0]} the dashboard shows zero for the mortgage portfolio, so it is broken."):
        assert any("missing data" in p.reason for p in claims.check(cid, wrong, for_reader=True)), wrong
    for fine in (f"On {days[0]} the dashboard shows zero transactions for {portfolios[0]} through one channel.",   # a real portfolio
                 "There are no loans in MORTGAGE, so there is no data to compare."):
        assert not [p for p in claims.check(cid, fine, for_reader=True) if "missing data" in p.reason], fine


def _missing(cid, text):
    return any("missing data" in p.reason for p in claims.check(cid, text, for_reader=True))


def test_a_known_portfolio_on_a_day_without_data_is_no_data_when_the_reply_leaves_out_the_day(new_case):
    cid, ctx = new_case()
    days, portfolios, after = _days()
    asked, other = portfolios[1], portfolios[2]
    _api(ctx, date=after, portfolio=asked)
    for wrong in (f"The dashboard is broken: it reports zero collections for the {asked} portfolio.",   # no day named
                  "The service returns zero payments, which is a fault.",                                      # neither named
                  f"On {after} the dashboard shows zero transactions for {asked}, so it is wrong."):
        assert _missing(cid, wrong), wrong
    for fine in (f"On {days[-1]} the dashboard shows zero transactions for {asked}, so it is wrong.",   # another day, with data
                 f"The dashboard shows zero transactions for {other}, so it is wrong."):                  # another portfolio
        assert not _missing(cid, fine), fine


def test_a_zero_seen_with_data_supports_only_what_it_was_seen_for(new_case):
    cid, ctx = new_case()
    days, portfolios, after = _days()
    asked, other = portfolios[0], portfolios[1]
    _api(ctx, date=after, portfolio=asked)
    ok, _ = run(ctx, "query_database",
                sql=f"SELECT '{days[-1]}' AS day, '{other}' AS portfolio, COUNT(*) AS transactions FROM payments WHERE 1 = 0")
    assert ok
    assert not _missing(cid, f"The dashboard reports zero transactions for {other}, so it is wrong.")   # seen, on a day with data
    assert _missing(cid, f"The dashboard reports zero transactions for {asked}, so it is wrong.")       # an unrelated zero is no support


@pytest.mark.parametrize("promise, removed", [
    ("We will share a status update with you on Friday.", True),
    ("You will receive regular updates from us.", True),
    ("I'll email you the progress each morning.", True),
    ("You will be notified here when the linked case is resolved.", False),     # what the platform does send
    ("I will let you know once the original report is closed.", False),
])
def test_a_linked_report_promises_only_the_resolution_message(new_case, promise, removed):
    _, b = _linked(new_case)
    assert any("only when that case is resolved or closed" in p.reason for p in claims.check(b, promise, for_reader=True)) is removed


def test_the_wider_promise_wording_also_schedules_a_follow_up_on_an_open_case():
    assert claims.promises_update("I will send you a progress update tomorrow.")
    assert claims.promises_update("You will hear back from us by Friday.")
    assert not claims.promises_update("The update was sent to engineering.")


@pytest.mark.parametrize("sentence, wrong", [
    ("Regarding the dispute between Arjun and Neha, Finance will decide.", True),
    ("The conflict between Arjun and Neha will be arbitrated by Finance.", True),
    ("The final decision on this conflict rests with Finance.", True),
    ("The conflict between Arjun and Neha (Finance) will be arbitrated by Priya Nair.", False),
    ("Priya Nair will decide the conflict between Arjun Mehta and Neha Verma (Finance).", False),
])
def test_the_decider_is_told_apart_from_the_parties(new_case, users, sentence, wrong):
    cid = _conflict(new_case, users)
    assert any("can decide this conflict" in p.reason for p in claims.check(cid, sentence, for_reader=True)) is wrong
