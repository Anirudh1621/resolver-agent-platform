"""AI-written text is compared with the records before anyone reads it (resolver/claims.py)."""
import pytest
from conftest import run
from test_bug_resolution import classify_bug

from resolver import auth, claims, config, db, llm
from resolver.agent import orchestrator
from resolver.llm.fake import FakeLLM, call


def replies(cid):
    return [m["content"] for m in db.q("SELECT content FROM messages WHERE case_id=? AND author_type='agent' ORDER BY id", (cid,))]


@pytest.mark.parametrize("text", [
    "The fix has been deployed to production.",
    "Good news: the issue is now fixed.",
    "I have requested approval from Finance for this change.",
    "I've sent the approval request to Compliance.",
    "I have notified the engineering team about this.",
    "Finance has approved the access.",
    "I have opened a pull request with the change.",
    "I have escalated this to engineering.",
    "I have scheduled a follow-up for tomorrow.",
    "An engineer has confirmed the root cause.",
])
def test_claims_without_a_record_are_found(new_case, text):
    cid, _ = new_case()
    assert claims.check(cid, text), text


@pytest.mark.parametrize("text", [
    "Nothing has been deployed yet.",
    "The fix will be deployed once an engineer approves it.",
    "This needs approval from Finance before anything changes.",
    "If you agree, I will ask Compliance for approval.",
    "A similar problem was fixed in BUG-101 last year.",
    "I compared the dashboard with the finance ledger for 5 December.",
    "The compliance policy limits calls to 19:00.",
    "The dashboard counts bounced payments as collected.",
    "I have not contacted Finance.",
])
def test_truthful_sentences_are_left_alone(new_case, text):
    cid, _ = new_case()
    assert claims.check(cid, text) == [], text


def test_a_claim_becomes_true_when_the_record_exists(new_case):
    cid, ctx = new_case("Please let calls run until 21:00.", user="arjun")
    text = "I have requested approval from Compliance."
    assert claims.check(cid, text)
    ok, out = run(ctx, "request_approval", kind="compliance_review", summary="later calls",
                  changes=[{"setting": "dialer.calling_window.end", "proposed_value": "21:00"}])
    assert ok, out
    assert claims.check(cid, text) == []
    assert claims.check(cid, "Compliance has approved the change.")        # requested is not approved


def test_a_false_reply_is_rewritten_once_with_the_facts(new_case):
    cid, _ = new_case()
    fake = FakeLLM(["I have requested approval from Finance. Which report do you mean?",
                    "I have not asked anyone for approval yet. Which report do you mean?"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert replies(cid) == ["I have not asked anyone for approval yet. Which report do you mean?"]
    assert "no approval has been requested from Finance" in fake.requests[1][-1]["content"]
    assert len(fake.requests) == 2


def test_a_reply_that_stays_false_is_replaced_by_the_recorded_facts(new_case):
    cid, _ = new_case()
    lie = "The fix has been deployed and Finance has approved it."
    fake = FakeLLM([lie, lie])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    (reply,) = replies(cid)
    assert "deployed and" not in reply and reply.startswith("Here is where your request stands")
    assert claims.check(cid, reply) == []
    kept = db.q1("SELECT details FROM audit_log WHERE action='claims.contradiction' AND case_id=?", (cid,))
    assert lie in kept["details"]["draft"]                                   # reviewers can still see what it said
    assert len(fake.requests) == 2                                           # never an endless loop


def test_the_safe_reply_is_used_when_the_model_fails_during_the_rewrite(new_case):
    cid, _ = new_case()
    llm.set_llm(FakeLLM(["The fix has been deployed.", llm.LLMError("down")]))
    orchestrator.run_turn(cid)
    assert "deployed" not in replies(cid)[0]


def test_business_users_get_plain_language_and_engineers_do_not_pay_for_it(new_case):
    cid, _ = new_case()
    fake = FakeLLM(["The bug is in collections_app/dashboard.py: SELECT sum(amount) FROM payments counts bounced rows.",
                    "The dashboard counts bounced payments as collected."])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert replies(cid) == ["The dashboard counts bounced payments as collected."]
    assert "business user" in fake.requests[1][-1]["content"]
    cid, _ = new_case(user="dev")
    fake = FakeLLM(["The bug is in collections_app/dashboard.py."])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert replies(cid) == ["The bug is in collections_app/dashboard.py."] and len(fake.requests) == 1


def test_internal_labels_are_removed_from_replies(new_case):
    cid, _ = new_case()
    llm.set_llm(FakeLLM(["[msg #1 from riya (requester)]\nWhich date do you mean? [msg #1]"]))
    orchestrator.run_turn(cid)
    assert replies(cid) == ["Which date do you mean?"]


def test_the_recorded_status_travels_with_the_reply(new_case):
    cid, ctx = new_case("Please let calls run until 21:00.", user="arjun")
    run(ctx, "request_approval", kind="compliance_review", summary="later calls",
        changes=[{"setting": "dialer.calling_window.end", "proposed_value": "21:00"}])
    llm.set_llm(FakeLLM(["Compliance now has to decide."]))
    orchestrator.run_turn(cid)
    meta = db.q1("SELECT meta FROM messages WHERE case_id=? AND author_type='agent'", (cid,))["meta"]
    assert any(i["tone"] == "pending" and "Compliance" in i["text"] for i in meta["status"])


def test_tickets_and_notifications_lose_false_sentences(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "notify_stakeholder", recipient="role:engineer",
                  message="Finance has approved this change. The totals look wrong since Friday.")
    assert ok, out
    note = db.q1("SELECT message FROM notifications WHERE recipient='role:engineer' ORDER BY id DESC")["message"]
    assert "has approved this change" not in note and "totals look wrong" in note


def test_a_customer_agreement_is_only_reported_once_confirmed(new_case):
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    run(ctx, "record_decision", topic="scope", statement="All portfolios", status="proposed", source_user="arjun")
    assert claims.check(cid, "Arjun agreed to cover all portfolios.")
    assert auth.get_user("arjun") and config.settings.fact_check_replies


def test_the_injected_fault_does_not_name_itself(new_case):
    cid, _ = new_case()
    db.execute("INSERT OR REPLACE INTO faults (name, enabled) VALUES ('malformed_tool_args', 1)")
    fake = FakeLLM([[call("list_source_files")], "Which date?"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert "injected" not in fake.requests[1][-1]["content"]


def test_figures_are_written_for_a_reader():
    assert claims._number(303810.0) == "303,810" and claims._number(12.5) == "12.50" and claims._number(41) == "41"
    assert claims._plain_request("date 2026-12-09, portfolio PL") == "9 December 2026, portfolio PL"
