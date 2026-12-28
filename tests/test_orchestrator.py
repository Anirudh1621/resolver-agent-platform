"""Agent loop behaviour with a scripted LLM: tool execution, self-correction, failures and recovery."""
from resolver import config, db, llm, workflow
from resolver.agent import orchestrator
from resolver.llm import LLMError
from resolver.llm.fake import FakeLLM, call


def agent_messages(cid):
    return [m["content"] for m in db.q("SELECT * FROM messages WHERE case_id=? AND author_type='agent'", (cid,))]


def test_turn_executes_tools_and_replies(new_case):
    cid, _ = new_case()
    fake = FakeLLM([
        [call("update_case_record", summary="Dashboard total differs from finance", open_questions=["Which date?"])],
        [call("set_classification", category="unclear", confidence=0.3, rationale="need date and source of truth")],
        "Which date and which number are you comparing against?",
    ])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert agent_messages(cid) == ["Which date and which number are you comparing against?"]
    case = db.get_case(cid)
    assert case["summary"].startswith("Dashboard") and case["busy"] == 0
    assert (case["classification"] or {})["category"] == "unclear"
    assert db.q1("SELECT COUNT(*) AS n FROM llm_calls WHERE case_id=?", (cid,))["n"] == 3
    # the system prompt carries the case file
    assert "# CASE FILE" in fake.requests[0][0]["content"]


def test_malformed_tool_arguments_are_returned_to_the_model(new_case):
    cid, _ = new_case()
    fake = FakeLLM([[{"tool": "set_classification", "args": '{"category": "bug", '}], "ok"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    tool_msgs = [m for m in fake.requests[1] if m["role"] == "tool"]
    assert "invalid JSON" in tool_msgs[0]["content"]
    assert db.q1("SELECT ok FROM audit_log WHERE action='tool.set_classification'")["ok"] == 0
    assert agent_messages(cid) == ["ok"]


def test_unknown_tool_and_bad_args_are_recoverable(new_case):
    cid, _ = new_case()
    fake = FakeLLM([[call("drop_database"), call("set_classification", category="banana", confidence=1, rationale="x")], "done"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    results = [m["content"] for m in fake.requests[1] if m["role"] == "tool"]
    assert "unknown or disabled tool" in results[0] and "must be one of" in results[1]


def test_llm_outage_keeps_input_and_retries(new_case):
    cid, _ = new_case()
    llm.set_llm(FakeLLM([LLMError("503 overloaded")]))
    orchestrator.run_turn(cid)
    case = db.get_case(cid)
    assert case["pending_retry"] == 1 and "503" in case["last_error"]
    assert any("couldn't reach the AI model" in m["content"] for m in db.q("SELECT * FROM messages WHERE case_id=?", (cid,)))
    assert case["retry_count"] == 1 and case["next_retry_at"]  # retried with back-off, not every minute
    llm.set_llm(FakeLLM(["Back online: which date are you looking at?"]))
    assert workflow.run_followups()["retries"] == 0           # still inside the back-off window
    summary = workflow.run_followups(advance_hours=0.05)       # 3 minutes later
    assert summary["retries"] == 1
    orchestrator._executor.submit(lambda: None).result()  # flush
    import time
    for _ in range(50):
        if agent_messages(cid):
            break
        time.sleep(0.05)
    assert agent_messages(cid) == ["Back online: which date are you looking at?"]


def test_step_budget_warns_then_wraps_up(new_case, monkeypatch):
    cid, _ = new_case()
    monkeypatch.setattr(config.settings, "max_agent_steps", 4)
    monkeypatch.setattr(config.settings, "max_continuations", 0)
    fake = FakeLLM([[call("list_source_files")], [call("describe_database")], [call("find_similar_cases", query="x")],
                    [call("search_knowledge", query="y")], "So far: API total differs from the ledger. Which date?"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert "only 3 steps left" in fake.requests[1][-1]["content"]          # warned before the limit
    wrap_up = fake.requests[4][-1]["content"]
    assert "step budget for this round is used up" in wrap_up
    assert "No fix attempts" in wrap_up and "No pull request has been opened" in wrap_up  # facts, not claims
    assert agent_messages(cid) == ["So far: API total differs from the ledger. Which date?"]
    assert db.get_case(cid)["needs_human"] == 0
    assert db.q1("SELECT * FROM audit_log WHERE action='turn.step_budget_exhausted'")


def test_budget_exhaustion_continues_automatically_then_stops(new_case, monkeypatch):
    cid, _ = new_case()
    monkeypatch.setattr(config.settings, "max_agent_steps", 2)
    monkeypatch.setattr(config.settings, "max_continuations", 1)
    fake = FakeLLM([[call("list_source_files")], [call("describe_database")], "Progress: still investigating.",
                    [call("search_knowledge", query="dashboard")], [call("find_similar_cases", query="d")],
                    "Progress: narrowed it down."])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert agent_messages(cid) == ["Progress: still investigating.", "Progress: narrowed it down."]
    events = [m["content"] for m in db.q("SELECT * FROM messages WHERE case_id=? AND author_type='event'", (cid,))]
    assert sum("Continuing automatically" in e for e in events) == 1        # capped by max_continuations
    triggers = [r["details"]["trigger"] for r in db.q("SELECT details FROM audit_log WHERE action='turn.start' AND case_id=?", (cid,))]
    assert triggers == ["user_message", "continue"]
    assert db.get_case(cid)["needs_human"] == 0 and db.get_case(cid)["busy"] == 0


def test_step_budget_without_wrap_up_flags_for_human(new_case, monkeypatch):
    cid, _ = new_case()
    monkeypatch.setattr(config.settings, "max_agent_steps", 2)
    llm.set_llm(FakeLLM([[call("list_source_files")], [call("describe_database")], LLMError("down")]))
    orchestrator.run_turn(cid)
    assert db.get_case(cid)["needs_human"] == 1
    assert "step budget" in agent_messages(cid)[0]


def test_repeated_identical_calls_are_cut_off(new_case):
    cid, _ = new_case()
    same = [call("search_knowledge", query="dashboard")]
    fake = FakeLLM([same, same, same, "done"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    last_tool = [m for m in fake.requests[3] if m["role"] == "tool"][-1]
    assert "already made this exact call twice" in last_tool["content"]


def test_injected_malformed_args_fault(new_case):
    cid, _ = new_case()
    db.execute("INSERT OR REPLACE INTO faults (name, enabled) VALUES ('malformed_tool_args', 1)")
    fake = FakeLLM([[call("set_classification", category="unclear", confidence=0.2, rationale="x")],
                    [call("set_classification", category="unclear", confidence=0.2, rationale="retry")], "ok"])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert (db.get_case(cid)["classification"] or {}).get("rationale") == "retry"


def test_not_configured_llm_is_explained(new_case):
    cid, _ = new_case()
    llm.set_llm(None)
    orchestrator.run_turn(cid)
    events = [m["content"] for m in db.q("SELECT * FROM messages WHERE case_id=? AND author_type='event'", (cid,))]
    assert any("not configured" in e for e in events)
    assert db.get_case(cid)["pending_retry"] == 1


def test_empty_final_reply_gets_one_retry_without_tools(new_case):
    cid, _ = new_case()
    fake = FakeLLM([[call("list_source_files")], "", "Here is what I found."])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert agent_messages(cid) == ["Here is what I found."]


def test_reply_written_as_tool_call_is_replaced(new_case):
    cid, _ = new_case()
    fake = FakeLLM([[call("list_source_files")], 'set_status(status="gathering_info", reason="waiting")',
                    "I've looked at the service files and am checking the numbers next."])
    llm.set_llm(fake)
    orchestrator.run_turn(cid)
    assert agent_messages(cid) == ["I've looked at the service files and am checking the numbers next."]
    assert "plain language" in fake.requests[2][-1]["content"]
    assert orchestrator._is_tool_call_text('`set_status(status="x")`')
    assert not orchestrator._is_tool_call_text("I checked set_status(...) and it is fine. Next I will ask Priya.")
