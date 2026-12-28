"""Promises become scheduled checks, nobody is told the same thing twice, input is never dropped silently, and what a
case has measured is remembered while it is still true."""
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from conftest import run
from test_bug_resolution import classify_bug

from resolver import claims, config, db, findings, llm, sandbox, workflow
from resolver.agent import orchestrator, registry
from resolver.agent.context import render_case_file
from resolver.llm.fake import FakeLLM, call


def turn(cid, *script, trigger="user_message"):
    fake = FakeLLM(list(script))
    llm.set_llm(fake)
    orchestrator.run_turn(cid, trigger)
    return fake


def pending(cid):
    return db.q("SELECT * FROM followups WHERE case_id=? AND status='pending'", (cid,))


def make_due(cid):
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.execute("UPDATE followups SET due_at=? WHERE case_id=? AND status='pending'", (past, cid))


def ask_compliance(ctx):
    ok, out = run(ctx, "request_approval", kind="compliance_review", summary="later calls",
                  changes=[{"setting": "dialer.calling_window.end", "proposed_value": "21:00"}])
    assert ok, out
    return json.loads(out)["approval_id"]


# ------------------------------------------------------------------ follow-ups

def test_a_promised_update_is_scheduled(new_case):
    cid, _ = new_case()
    turn(cid, "I will keep you updated on this.")
    (f,) = pending(cid)
    assert f["auto"] == 1 and "promised" in f["reason"]
    assert claims.now_plus(23) < f["due_at"] < claims.now_plus(25)


def test_a_simple_answer_schedules_nothing(new_case):
    cid, _ = new_case()
    turn(cid, "Which date do you mean?")
    assert pending(cid) == []


def test_waiting_for_a_person_is_followed_up_and_stops_when_they_decide(new_case, users):
    cid, ctx = new_case("Please let calls run until 21:00.", user="arjun")
    ap = ask_compliance(ctx)
    turn(cid, "Compliance now has to decide.")
    (f,) = pending(cid)
    assert f"AP-{ap}" in f["reason"]
    workflow.decide_approval(users["kavita"], ap, "rejected", "policy", wake=False)
    make_due(cid)
    llm.set_llm(FakeLLM([]))
    workflow.run_followups()
    assert db.q1("SELECT status FROM followups WHERE id=?", (f["id"],))["status"] == "cancelled"   # nothing left to check


def test_the_agents_own_followup_is_not_doubled(new_case):
    cid, _ = new_case()
    turn(cid, [call("schedule_followup", in_hours=4, reason="check the logs")], "I will get back to you today.")
    assert [f["auto"] for f in pending(cid)] == [0]


def test_silent_cases_stop_waking_the_model_and_reach_a_human(new_case):
    cid, ctx = new_case("Please let calls run until 21:00.", user="arjun")
    ask_compliance(ctx)
    db.execute("UPDATE messages SET created_at=? WHERE case_id=?", (claims.now_plus(-100), cid))
    for _ in range(3):
        turn(cid, "Still waiting for Compliance.")
        assert len(pending(cid)) == 1
        db.execute("UPDATE followups SET status='done' WHERE case_id=?", (cid,))
    turn(cid, "Still waiting for Compliance.")
    assert pending(cid) == [] and db.get_case(cid)["needs_human"] == 1
    assert db.q1("SELECT 1 FROM notifications WHERE recipient='role:pm' AND message LIKE '%automatic checks have stopped%'")


def test_finished_cases_get_no_followups(new_case, users):
    cid, ctx = new_case()
    turn(cid, "I will keep you updated.")
    run(ctx, "set_classification", category="config_or_operational", confidence=0.9, rationale="r")
    ok, out = run(ctx, "set_status", status="awaiting_validation", reason="answered", resolution="explained")
    assert ok, out
    workflow.confirm_resolution(users["riya"], cid, "thanks", wake=False)
    assert pending(cid) == []
    ok, out = run(ctx, "schedule_followup", in_hours=3, reason="x")
    assert not ok and "nothing left to follow up" in out


# ------------------------------------------------------------------ notifications

def test_an_approver_is_not_told_twice(new_case):
    cid, ctx = new_case("Please let calls run until 21:00.", user="arjun")
    ask_compliance(ctx)
    n = db.q1("SELECT COUNT(*) AS n FROM notifications WHERE recipient='role:compliance'")["n"]
    ok, out = run(ctx, "notify_stakeholder", recipient="role:compliance", message="Please look at the approval.")
    assert ok and "not sent again" in out
    assert db.q1("SELECT COUNT(*) AS n FROM notifications WHERE recipient='role:compliance'")["n"] == n


def test_a_message_for_one_person_cannot_go_to_another_department(new_case):
    _, ctx = new_case()
    ok, out = run(ctx, "notify_stakeholder", recipient="role:compliance", message="Hi Neha, can you approve this?")
    assert not ok and "not sent" in out
    ok, out = run(ctx, "notify_stakeholder", recipient="role:finance", message="Please approve")
    assert not ok and "data_access" in out
    ok, out = run(ctx, "notify_stakeholder", recipient="role:compliance", message="Hi Kavita, a question about COMP-7.")
    assert ok and "Kavita" in json.loads(out)["to"]


# ------------------------------------------------------------------ nothing is dropped silently

def test_write_tools_refuse_unknown_arguments_and_name_them(new_case):
    cid, ctx = new_case()
    ok, out = run(ctx, "update_case_record", summary="s", open_question=["which day?"])
    assert not ok and "open_question" in out and "open_questions" in out and "nothing was saved" in out
    assert not db.get_case(cid)["summary"]


def test_nested_unknown_arguments_are_found(new_case):
    _, ctx = new_case()
    ok, out = run(ctx, "create_tickets", kind="config_change", tickets=[
        {"title": "t", "description": "d", "acceptance_criteria": ["a"], "assignee": "dev"}])
    assert not ok and "tickets[0].assignee" in out


def test_read_tools_answer_and_say_what_they_ignored(new_case):
    _, ctx = new_case()
    ok, out = run(ctx, "search_knowledge", query="calling hours", filters="x")
    assert ok and "ignored unknown argument 'filters'" in out


def test_a_misspelt_tool_gets_a_suggestion(new_case):
    _, ctx = new_case()
    ok, out = run(ctx, "query_databse", sql="SELECT 1")
    assert not ok and "Did you mean query_database" in out


def test_errors_teach_the_real_schema_and_the_log_range(new_case):
    _, ctx = new_case()
    ok, out = run(ctx, "query_database", sql="SELECT amt FROM payments")
    assert not ok and "paid_at" in out and "Real columns" in out
    ok, out = run(ctx, "read_logs", since="2031-01-01")
    assert ok and "The log covers" in out and "not evidence that nothing happened" in out


def test_an_edit_that_does_not_match_shows_the_real_text(new_case):
    cid, ctx = new_case()
    classify_bug(ctx)
    ok, out = run(ctx, "propose_fix", hypothesis="h", root_cause="r", edits=[
        {"path": "collections_app/dashboard.py", "find": "WHERE date(p.paid_at)=? AND p.status!='REVERSED'", "replace": "x"}])
    assert not ok and "closest text is at line" in out and "WHERE date(p.paid_at) = ? AND p.status != 'REVERSED'" in out
    assert not db.q1("SELECT 1 FROM fix_attempts WHERE case_id=?", (cid,))


# ------------------------------------------------------------------ case memory

def test_results_are_remembered_between_rounds_and_expire_with_the_data(new_case):
    cid, ctx = new_case()
    run(ctx, "query_database", sql="SELECT COUNT(*) AS n FROM payments")
    assert "Already measured" in render_case_file(cid) and "COUNT(*)" in render_case_file(cid)
    with (config.settings.prod_sandbox / "collections_app" / "dashboard.py").open("a", encoding="utf-8") as f:
        f.write("\n# changed\n")
    assert "Already measured" not in render_case_file(cid)                 # true for the old code, not for this one


def test_memory_is_bounded_and_keeps_no_personal_data(new_case):
    cid, ctx = new_case()
    for n in range(findings.MAX_PER_CASE + 6):
        run(ctx, "query_database", sql=f"SELECT COUNT(*) + {n} AS n FROM payments")
    rows = db.q("SELECT * FROM findings WHERE case_id=?", (cid,))
    assert len(rows) == findings.MAX_PER_CASE and all(len(r["text"]) <= findings.MAX_CHARS for r in rows)
    prod = sandbox.ensure_prod() / "data" / "collections.db"
    import sqlite3
    c = sqlite3.connect(prod)
    tables = {t: [r[1] for r in c.execute(f"PRAGMA table_info({t})")] for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    c.close()
    table, column = next((t, col) for t, cols in tables.items() for col in cols if col in ("name", "phone", "borrower_name"))
    ok, out = run(ctx, "query_database", sql=f"SELECT {column} FROM {table} LIMIT 2")
    secret = out.splitlines()[1]
    assert ok and secret not in render_case_file(cid) and "personal data not kept" in render_case_file(cid)


def test_the_whole_period_comparison_is_attached_once(new_case):
    cid, ctx = new_case()
    first = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})[1]
    second = run(ctx, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-10"})[1]
    assert "whole_period_comparison" in first and "whole_period_comparison" not in second
    assert db.q1("SELECT COUNT(*) AS n FROM findings WHERE case_id=? AND kind='comparison'", (cid,))["n"] == 1


# ------------------------------------------------------------------ tools offered by stage

def test_tools_are_offered_by_stage_and_hidden_ones_still_work(new_case):
    start = registry.offered(None)
    assert "propose_fix" not in start and "update_prd" not in start and "query_database" in start
    assert "propose_fix" in registry.offered("bug") and "update_prd" not in registry.offered("bug")
    assert "update_prd" in registry.offered("new_feature") and "propose_fix" not in registry.offered("new_feature")
    assert "propose_fix" in registry.offered("config_or_operational", has_attempts=True)
    cid, ctx = new_case("We need AI to improve agent productivity.", user="arjun")
    ok, out = run(ctx, "record_decision", topic="t", statement="s", status="proposed", source_user="arjun")
    assert ok, out                                                          # not offered yet, still executed
    assert "update_prd" in registry.offered_for_case(cid)


def test_the_repair_tools_appear_within_the_same_turn(new_case):
    cid, _ = new_case()
    seen = []

    class Watching(FakeLLM):
        def chat(self, messages, tools=None):
            seen.append({t["function"]["name"] for t in tools or []})
            return super().chat(messages, tools)
    llm.set_llm(Watching([[call("set_classification", category="bug", confidence=0.9, rationale="r", evidence=["e"])],
                          "I am looking at the numbers."]))
    orchestrator.run_turn(cid)
    assert "propose_fix" not in seen[0] and "propose_fix" in seen[1]


@pytest.mark.parametrize("path", ["/dashboard/summary"])
def test_the_comparison_is_fast_after_the_first_time(new_case, path):
    from resolver import verification
    verification.profile(path)
    started = time.monotonic()
    assert verification.profile(path)
    assert time.monotonic() - started < 1
    assert classify_bug


def test_the_prompt_teaches_the_tools_that_exist():
    from resolver.agent.prompts import SYSTEM_PROMPT
    for name in ("correct_test", "dismiss_duplicate", "mark_duplicate", "verify_fix", "schedule_followup", "record_decision"):
        assert name in SYSTEM_PROMPT and name in registry.TOOLS
    assert "data_access" in SYSTEM_PROMPT


def test_open_questions_are_visible_to_the_people_on_the_case(new_case):
    cid, ctx = new_case()
    ok, out = run(ctx, "update_case_record", summary="s", open_questions=["Which date did you compare?"])
    assert ok, out
    assert any("Which date did you compare?" in i["text"] for i in claims.status_items(cid))


def test_a_fact_whose_source_was_never_opened_is_marked(new_case):
    cid, ctx = new_case()
    fact = {"key": "cause", "value": "the nightly job failed", "source": "logs"}
    ok, out = run(ctx, "update_case_record", facts=[fact])
    assert ok and "not checked" in out and "not checked in this case" in db.get_case(cid)["facts"]["cause"]["source"]
    assert run(ctx, "read_logs")[0]
    ok, out = run(ctx, "update_case_record", facts=[fact])
    assert ok and "not checked" not in db.get_case(cid)["facts"]["cause"]["source"]
