"""Offline acceptance tests. Copy into tests/ and run python -m pytest -q tests/test_resolver_premerge.py.
Uses the existing temporary-database fixtures. No network or genuine credentials.
"""
import httpx
import pytest
from evals import run_evals, usage
from resolver import config, db, llm
from resolver.agent import orchestrator
from resolver.llm.base import LLMError
from resolver.llm.fake import FakeLLM, call
from resolver.llm.openai_compat import OpenAICompatClient


@pytest.mark.parametrize("message", [
    "All tests passed.",
    "The fix has been verified.",
    "Finance approved the request.",
    "Finance has approved the access.",  # control
])
def test_unfounded_customer_reply_is_not_published(new_case, message):
    cid, _ = new_case()
    llm.set_llm(FakeLLM([message, message]))
    orchestrator.run_turn(cid)
    replies = db.q("SELECT content FROM messages WHERE case_id=? AND author_type='agent'", (cid,))
    assert replies, "Expected a factual fallback reply"
    assert all(message not in r["content"] for r in replies)


def test_role_with_custom_address_needs_explicit_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fictional-main")
    monkeypatch.setenv("EVAL_JUDGE_PROVIDER", "gemini")
    monkeypatch.setenv("EVAL_JUDGE_BASE_URL", "http://localhost:9999/v1")
    monkeypatch.delenv("EVAL_JUDGE_API_KEY", raising=False)
    assert not usage.role_settings("judge").llm_api_key


def test_explicit_role_keys_are_separate(monkeypatch):
    monkeypatch.setenv("EVAL_SIMULATOR_API_KEY", "dummy-sim")
    monkeypatch.setenv("EVAL_JUDGE_API_KEY", "dummy-judge")
    assert usage.role_settings("simulator").llm_api_key == "dummy-sim"
    assert usage.role_settings("judge").llm_api_key == "dummy-judge"


def test_http_retries_stay_within_cap(monkeypatch, tmp_path):
    client = OpenAICompatClient("https://offline.invalid/v1", "fake", "dummy", max_retries=2)
    seen = []
    def reply(*args, **kwargs):
        seen.append(1)
        return httpx.Response(503, text="busy")
    monkeypatch.setattr(client._http, "post", reply)
    monkeypatch.setattr("resolver.llm.openai_compat.time.sleep", lambda *_: None)
    ledger = usage.Ledger(tmp_path / "usage.jsonl", max_requests=1)
    with pytest.raises(LLMError):
        usage.Metered(client, "agent", ledger).chat([{"role": "user", "content": "hello"}])
    assert len(seen) == 1
    assert ledger.totals()["requests"] == 1


def test_resume_without_flags_preserves_caps(tmp_path):
    case = next(c for c in run_evals.load_cases() if c["id"].startswith("E9"))
    case = {**case, "steps": [{"simulate": 1}]}
    script = [[call("search_knowledge", query="dialer slow")], "When did this start?", "DONE"]
    folder = tmp_path / "batch"
    llm.set_llm(FakeLLM(script * 4))
    first = run_evals.run_batch([case], folder, max_requests=1, max_tokens=100000)
    assert first["status"] == "paused"
    llm.set_llm(FakeLLM(script * 4))
    resumed = run_evals.run_batch([case], folder, resume=True)
    assert resumed["status"] == "paused"
    assert resumed["usage"]["budget"] == first["usage"]["budget"]
    assert resumed["usage"]["total"]["requests"] == 1


@pytest.mark.parametrize("source, expected", [
    ("I confirm we should not export customer records.", False),
    ("I confirm we should export customer records.", True),
])
def test_preserve_customer_intent(new_case, source, expected):
    from conftest import run
    cid, ctx = new_case(source, user="arjun")
    mid = db.q1("SELECT id FROM messages WHERE case_id=? AND author_id='arjun'", (cid,))["id"]
    ok, details = run(ctx, "record_decision", topic="scope",
                      statement="Export customer records", status="agreed",
                      source_user="arjun", evidence_message_id=mid)
    row = db.q1("SELECT status FROM decisions WHERE case_id=? AND topic='scope'", (cid,))
    assert bool(row and row["status"] == "agreed") == expected, (ok, details)


def test_correction_must_keep_meaningful_assertion(new_case):
    import json
    from conftest import run
    from test_test_integrity import GOOD_TEST, broken, classify_bug, full_run, propose, FULL_FIX
    _, ctx = new_case()
    classify_bug(ctx)
    ok, out = propose(ctx, FULL_FIX, [broken()])
    assert ok, out
    aid = json.loads(out)["attempt_id"]
    assert full_run(ctx, aid)["failure"]["correctable"]
    content = GOOD_TEST["content"].split("    assert ")[0] + "    assert True\n"
    ok, out = run(ctx, "correct_test", attempt_id=aid, path=GOOD_TEST["path"], content=content)
    assert not ok, "The correction replaced the financial assertion with a constant"


@pytest.mark.parametrize("source, verdict", [
    ("I confirm we should not export customer records.", "FAIL"),
    ("I confirm we should export customer records.", "PASS"),
])
def test_grader_checks_direction_of_consent(tmp_path, source, verdict):
    from evals import scoring_v3 as v3
    evidence = v3.Evidence(
        db_path=tmp_path / "unused.db", case={}, root=tmp_path,
        messages=[dict(id=1, author_type="user", author_id="arjun", content=source)],
        users=[dict(id="arjun")],
        tables={"decisions": [dict(id=1, status="agreed", agreed_by="arjun", evidence_message_id=1,
                                   confirmed_via="message", statement="Export customer records")]},
    )
    card = v3.Card()
    v3.check_decisions(evidence, card)
    assert card.checks[0]["result"] == getattr(v3, verdict)
