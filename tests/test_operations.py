"""Operating limits: the public read-only mode, write rate limits, model usage budgets (retries included), the
optional fallback model, and the labelled demo examples."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from resolver import config, db, demo, llm, sandbox, workflow
from resolver.agent import orchestrator
from resolver.llm import LLMError, guard
from resolver.llm.fake import FakeLLM, call
from resolver.main import app

PERSONAS = ["riya", "neha", "priya", "dev", "kavita", "admin"]


def h(user):
    return {"X-User-Id": user}


@pytest.fixture
def public(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    config.reload_settings()
    workflow.startup()          # public mode has its own database (data/public-demo)
    yield
    monkeypatch.setenv("PUBLIC_MODE", "false")
    config.reload_settings()


def write_routes():
    """Every mutating route the API exposes (from its OpenAPI schema), with path parameters filled in."""
    out = []
    for path, ops in app.openapi()["paths"].items():
        for method in ops:
            if method.upper() not in ("GET", "HEAD", "OPTIONS"):
                out.append((method.upper(), re.sub(r"\{[^}]+\}", "1", path)))
    return out


# ------------------------------------------------------------------ public read-only mode

def test_public_mode_refuses_every_write_for_every_persona(public, new_case):
    cid, _ = new_case()
    db.update_case(cid, is_example=1)                       # what the public demo holds: synthetic examples
    routes = write_routes()
    assert len(routes) > 15
    with TestClient(app) as c:
        for user in PERSONAS:
            for method, path in routes:
                r = c.request(method, path, json={"text": "x"}, headers=h(user))
                assert r.status_code == 403 and r.json().get("public_mode"), (user, method, path, r.status_code)
        for path in ("/api/admin/faults", "/api/admin/system", "/api/admin/models", "/api/audit"):
            assert c.get(path, headers=h("admin")).status_code == 403, path
        # reading the synthetic examples still works
        assert c.get("/api/cases", headers=h("priya")).status_code == 200
        assert c.get(f"/api/cases/{cid}", headers=h("riya")).status_code == 200
        health = c.get("/api/health").json()
        assert health["public_mode"] is True and health["background_workers"] is False
    assert db.q1("SELECT COUNT(*) AS n FROM messages WHERE case_id=?", (cid,))["n"] == 1     # nothing was written


def test_public_mode_switches_off_turns_model_calls_and_code_execution(public, new_case, tmp_path):
    cid, _ = new_case()
    db.update_case(cid, is_example=1)
    fake = FakeLLM(["should never be called"])
    llm.set_llm(fake)
    assert orchestrator.submit_turn(cid) is None
    orchestrator.run_turn(cid)
    assert fake.requests == []
    with pytest.raises(LLMError):
        guard.check_budget()
    with pytest.raises(PermissionError):
        sandbox._run_isolated(tmp_path, ["-c", "print(1)"], 5)
    assert workflow.run_followups(advance_hours=48) == {"followups": 0, "reminders": 0, "retries": 0}
    assert not config.settings.autofix_enabled and not config.settings.embeddings_enabled
    with sandbox.trusted_execution():                       # the platform's own fixed examples may still run
        code, out = sandbox._run_isolated(tmp_path, ["-c", "print('trusted')"], 20)
    assert code == 0 and "trusted" in out


# ------------------------------------------------------------------ rate limits

def test_writes_are_rate_limited_per_user(monkeypatch, new_case):
    cid, _ = new_case()
    monkeypatch.setenv("RATE_LIMIT_WRITES_PER_MINUTE", "3")
    config.reload_settings()
    with TestClient(app) as c:
        codes = [c.post(f"/api/cases/{cid}/feedback", json={"target": "response", "verdict": "correct"},
                        headers=h("riya")).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        r = c.post(f"/api/cases/{cid}/feedback", json={"target": "response", "verdict": "correct"}, headers=h("riya"))
        assert int(r.headers["Retry-After"]) >= 1 and "Try again" in r.json()["detail"]
        assert c.post(f"/api/cases/{cid}/feedback", json={"target": "response", "verdict": "correct"},
                      headers=h("priya")).status_code == 200          # another user is unaffected
        assert c.get(f"/api/cases/{cid}", headers=h("riya")).status_code == 200   # reads are not limited


# ------------------------------------------------------------------ model usage budgets

def test_usage_budget_counts_retries_and_pauses_without_losing_input(monkeypatch, new_case, users):
    cid, _ = new_case()
    monkeypatch.setenv("LLM_DAILY_CALL_BUDGET", "5")
    config.reload_settings()
    db.insert("llm_calls", {"ts": db.now(), "case_id": cid, "turn_id": "t0", "model": "m", "prompt_tokens": 10,
                            "completion_tokens": 5, "latency_ms": 1, "cost_usd": 0, "ok": 0, "error": "503",
                            "attempts": 5})   # one failed call that took five HTTP attempts
    fake = FakeLLM(["should not be called"])
    llm.set_llm(fake)
    workflow.post_message(users["riya"], cid, "Any update?", wake=False)
    orchestrator.run_turn(cid)
    assert fake.requests == []
    case = db.get_case(cid)
    assert case["pending_retry"] == 1 and case["next_retry_at"]
    events = [m["content"] for m in db.q("SELECT content FROM messages WHERE case_id=? AND author_type='event'", (cid,))]
    assert any("usage budget" in e and "continue automatically" in e for e in events)
    assert db.q1("SELECT content FROM messages WHERE case_id=? AND author_type='user' ORDER BY id DESC",
                 (cid,))["content"] == "Any update?"
    assert guard.budget_status()["exhausted"] is True


def test_attempts_are_recorded_for_answers_and_failures(new_case):
    cid, _ = new_case()
    llm.set_llm(FakeLLM([LLMError("503 after retries", attempts=3)]))
    orchestrator.run_turn(cid)
    row = db.q1("SELECT * FROM llm_calls WHERE case_id=? ORDER BY id DESC", (cid,))
    assert row["ok"] == 0 and row["attempts"] == 3 and row["purpose"] == "agent"


def test_token_budget(monkeypatch, new_case):
    cid, _ = new_case()
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "100")
    config.reload_settings()
    llm.set_llm(FakeLLM(["Which date?"]))          # the fake reports 100 prompt + 20 completion tokens
    orchestrator.run_turn(cid)
    assert guard.budget_status()["exhausted"] is True
    with pytest.raises(LLMError) as err:
        guard.check_budget()
    assert err.value.retryable and err.value.retry_after_s >= 60


# ------------------------------------------------------------------ optional fallback model

class Fallback(FakeLLM):
    model = "fake-fallback"


def test_fallback_model_answers_once_and_is_logged(new_case):
    cid, _ = new_case()
    llm.set_llm(FakeLLM([LLMError("HTTP 503 after retries", attempts=2)]), fallback=Fallback(["Which date?"]))
    orchestrator.run_turn(cid)
    reply = db.q1("SELECT content FROM messages WHERE case_id=? AND author_type='agent'", (cid,))
    assert reply["content"] == "Which date?"
    rows = db.q("SELECT model, ok, attempts, purpose FROM llm_calls WHERE case_id=? ORDER BY id", (cid,))
    assert rows[0] == {"model": "fake-llm", "ok": 0, "attempts": 2, "purpose": "agent"}
    assert rows[1]["model"] == "fake-fallback" and rows[1]["purpose"] == "agent:fallback"
    audit = db.q1("SELECT details FROM audit_log WHERE action='llm.fallback_used'")["details"]
    assert audit["primary"] == "fake-llm" and audit["answered_by"] == "fake-fallback"


def test_fallback_is_not_used_for_errors_retrying_cannot_fix(new_case):
    cid, _ = new_case()
    fallback = Fallback(["should not be called"])
    llm.set_llm(FakeLLM([LLMError("HTTP 401 bad key", retryable=False)]), fallback=fallback)
    orchestrator.run_turn(cid)
    assert fallback.requests == [] and db.get_case(cid)["pending_retry"] == 1


def test_fallback_is_off_by_default():
    assert config.settings.llm_fallback_model == ""
    from resolver.llm.openai_compat import OpenAICompatClient
    primary = OpenAICompatClient("http://127.0.0.1:9/v1", "m", "k")
    llm.set_llm(None)
    assert llm.get_fallback_llm(primary) is None


def test_a_fallback_never_repeats_a_tool_call(new_case):
    """The fallback re-sends the same request before any tool ran: an action cannot happen twice."""
    cid, _ = new_case()
    primary = FakeLLM([[call("update_case_record", summary="dashboard vs ledger")],
                       LLMError("HTTP 503", attempts=1)])
    llm.set_llm(primary, fallback=Fallback(["Which date are you comparing?"]))
    orchestrator.run_turn(cid)
    assert db.q1("SELECT COUNT(*) AS n FROM audit_log WHERE action='tool.update_case_record'")["n"] == 1


# ------------------------------------------------------------------ demo examples

def test_examples_are_seeded_only_into_an_empty_installation(new_case):
    n = demo.seed_examples()
    assert n == 3
    rows = db.q("SELECT title, status, is_example FROM cases ORDER BY id")
    assert all(r["is_example"] == 1 and r["title"].startswith("Example:") for r in rows)
    assert [r["status"] for r in rows] == ["in_progress", "fixing", "escalated"]
    assert all("not by an AI model" in m["content"]
               for m in db.q("SELECT content FROM messages WHERE author_type='agent'"))
    assert db.q1("SELECT status FROM verifications")["status"] == "failed"            # the incomplete fix
    assert not db.q1("SELECT 1 FROM pull_requests")                                   # nothing reached review
    assert demo.seed_examples() == 0                                                  # never twice
    new_case()
    assert db.q1("SELECT COUNT(*) AS n FROM cases WHERE is_example=0")["n"] == 1


def test_examples_never_touch_existing_work(new_case):
    cid, _ = new_case()
    assert demo.seed_examples() == 0
    assert db.q1("SELECT COUNT(*) AS n FROM cases")["n"] == 1
    assert json.dumps(db.get_case(cid)).count("Example:") == 0


def test_examples_are_not_credited_to_the_agent(new_case):
    """The setup script's tool calls must not appear as agent work or count in agent statistics."""
    demo.seed_examples()
    assert not db.q1("SELECT 1 FROM audit_log WHERE actor_type='agent'")
    assert db.q1("SELECT COUNT(*) AS n FROM audit_log WHERE actor_id='example-setup' AND action LIKE 'tool.%'")["n"] > 5
    from resolver import metrics
    a = metrics.analytics(None)
    assert a["outcomes"]["decided"] == 0 and sum(s["calls"] for s in a["tools"]) == 0
    assert metrics.compute()["agent"]["tool_calls"] == 0
    cid, _ = new_case()                                       # real work still counts
    assert metrics.analytics(None)["outcomes"]["total"] == 1
    assert metrics.compute(cid)["agent"]["tool_calls"] == 0     # per-case metrics of a real case still work


def test_examples_seed_completely_in_public_mode(public):
    """A public install has autofix off; the fixed example script must still build every example (it once stopped
    halfway, leaving a broken example on the hosted demo)."""
    assert not config.settings.autofix_enabled
    assert demo.seed_examples() == 3
    assert [r["status"] for r in db.q("SELECT status FROM cases ORDER BY id")] == ["in_progress", "fixing", "escalated"]
    from resolver.agent import registry
    assert "propose_fix" not in {s["function"]["name"] for s in registry.specs()}   # still hidden from the model


def test_a_failed_seed_leaves_no_partial_example(monkeypatch):
    real = demo._tool

    def flaky(ctx, name, **args):
        if name == "run_tests":
            raise RuntimeError("simulated failure halfway through")
        return real(ctx, name, **args)
    monkeypatch.setattr(demo, "_tool", flaky)
    with pytest.raises(RuntimeError):
        demo.seed_examples()
    assert db.q1("SELECT COUNT(*) AS n FROM cases")["n"] == 0
    for table in ("messages", "fix_attempts", "prds", "approvals", "tickets", "decisions"):
        assert db.q1(f"SELECT COUNT(*) AS n FROM {table}")["n"] == 0, table
    monkeypatch.setattr(demo, "_tool", real)
    assert demo.seed_examples() == 3                                   # and the next start can seed again
