"""One budget for a whole evaluation, a pause that keeps finished results, and separate settings for the other roles."""
import json

import pytest
from evals import run_evals, usage

from resolver import config, llm
from resolver.llm.base import LLMError
from resolver.llm.fake import FakeLLM, call

VAGUE = next(c for c in run_evals.load_cases() if c["id"].startswith("E9"))
VAGUE = {**VAGUE, "steps": [{"simulate": 1}]}
TWO = [VAGUE, {**VAGUE, "id": "E9-again"}]
GOOD = [[call("search_knowledge", query="dialer slow")], "Is it slow for every agent, and since when?", "DONE"]


def test_the_budget_covers_the_batch_and_a_pause_keeps_finished_results(tmp_path):
    llm.set_llm(FakeLLM(GOOD * 4))
    folder = tmp_path / "batch"
    first = run_evals.run_batch(TWO, folder, turns=1, max_requests=4)
    assert first["status"] == "paused" and [r["id"] for r in first["results"]] == [VAGUE["id"]]
    assert first["interrupted"][0]["id"] == "E9-again" and "4 of 4 requests" in first["stopped"]
    assert first["usage"]["total"]["requests"] == 4                                   # agent and simulator together
    assert set(first["usage"]["by_role"]) == {"agent", "simulator"}
    kept = first["results"][0]

    still = run_evals.run_batch(TWO, folder, resume=True, max_requests=4)             # a restart does not reset the budget
    assert still["status"] == "paused" and len(still["results"]) == 1

    llm.set_llm(FakeLLM(GOOD * 4))
    done = run_evals.run_batch(TWO, folder, resume=True, max_requests=20)
    assert done["status"] == "finished" and [r["id"] for r in done["results"]] == [VAGUE["id"], "E9-again"]
    assert done["results"][0] == json.loads(json.dumps(kept))
    assert done["results"][1]["v3"]["outcome"] and done["usage"]["total"]["requests"] == 7  # 3 + 1 wasted + 3


@pytest.mark.parametrize("error, why", [(LLMError("Daily free-tier quota exhausted for model 'x'", retry_after_s=3600), "quota"),
                                        (LLMError("HTTP 403", retryable=False), "rejected")])
def test_a_provider_that_says_no_pauses_and_is_not_a_failed_scenario(tmp_path, error, why):
    llm.set_llm(FakeLLM([error]))
    state = run_evals.run_batch([VAGUE], tmp_path / "b", turns=1)
    assert state["status"] == "paused" and state["results"] == [] and why in state["stopped"]


def test_retries_and_failures_count(tmp_path):
    led = usage.Ledger(tmp_path / "r.jsonl", max_requests=6)
    ok = FakeLLM(["hello"])
    m = usage.Metered(ok, "judge", led)
    m.chat([{"role": "user", "content": "x"}])
    ok.script = [LLMError("LLM call failed after 5 attempts: HTTP 503 secret-text", attempts=5)]
    with pytest.raises(LLMError):
        m.chat([{"role": "user", "content": "x"}])
    t = led.totals()
    assert (t["requests"], t["failed_calls"], t["retried_requests"]) == (6, 1, 4)
    with pytest.raises(LLMError) as e:
        m.chat([{"role": "user", "content": "x"}])
    assert e.value.kind == "budget"
    assert "secret-text" not in (tmp_path / "r.jsonl").read_text()                     # provider text is not kept
    assert usage.Ledger(tmp_path / "r.jsonl").totals() == t                           # and the count survives a restart


def test_one_configuration_is_the_default_and_a_key_never_goes_to_another_address(monkeypatch):
    for role in ("SIMULATOR", "JUDGE"):
        for k in ("PROVIDER", "MODEL", "BASE_URL", "API_KEY"):
            monkeypatch.delenv(f"EVAL_{role}_{k}", raising=False)
    config.settings.llm_api_key = "fake-agent-key"
    assert usage.role_settings("judge") is None
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "other-model")
    s = usage.role_settings("judge")
    assert s.llm_model == "other-model" and s.llm_api_key == "fake-agent-key"          # same address, same key
    monkeypatch.setenv("EVAL_JUDGE_BASE_URL", "http://localhost:9999/v1")
    assert usage.role_settings("judge").llm_api_key == ""                              # another address: not without its own
    monkeypatch.setenv("EVAL_SIMULATOR_PROVIDER", "ollama")
    assert usage.role_settings("simulator").llm_base_url.startswith("http://localhost") and config.settings.llm_model != "other-model"
    assert "fake-agent-key" not in repr(config.settings)


def test_results_of_different_versions_are_not_mixed(tmp_path):
    llm.set_llm(FakeLLM(GOOD))
    folder = tmp_path / "b"
    run_evals.run_batch([VAGUE], folder, turns=1)
    with pytest.raises(SystemExit):
        run_evals.run_batch([VAGUE], folder, turns=1)                                  # would overwrite
    state = json.loads((folder / "batch.json").read_text(encoding="utf-8"))
    state["commit"] = "0000000"
    (folder / "batch.json").write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(SystemExit):
        run_evals.run_batch([VAGUE], folder, resume=True)
    assert "key" not in " ".join(state) and "fake" in json.dumps(state["models"])
