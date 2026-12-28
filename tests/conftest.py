import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Each test gets a fresh database, prod sandbox copy and workspaces; no background threads; no real LLM."""
    monkeypatch.setenv("RESOLVER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BACKGROUND_WORKERS", "false")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("DEMO_EXAMPLES", "false")              # tests start from an empty installation
    monkeypatch.setenv("PUBLIC_MODE", "false")
    monkeypatch.setenv("RATE_LIMIT_WRITES_PER_MINUTE", "0")   # tests make many writes quickly
    monkeypatch.delenv("LLM_FALLBACK_MODEL", raising=False)
    monkeypatch.delenv("LLM_DAILY_CALL_BUDGET", raising=False)
    monkeypatch.delenv("LLM_DAILY_TOKEN_BUDGET", raising=False)
    from resolver import config, llm, workflow
    config.reload_settings()
    workflow.startup()
    from resolver.api import limits
    limits.reset()
    yield
    # Agent turns started in the background (e.g. by an API call) must not outlive the test: case ids restart at 1
    # in every fresh database, so a leftover turn would hold the next test's case lock or write into its database.
    from resolver.agent import orchestrator
    finished = orchestrator.wait_for_background_turns(30)
    orchestrator._locks.clear()
    llm.set_llm(None)
    assert finished, "a background agent turn was still running 30 s after the test ended"


@pytest.fixture
def users():
    from resolver import auth
    return {u: auth.get_user(u) for u in ("riya", "arjun", "neha", "priya", "dev", "kavita", "admin")}


@pytest.fixture
def new_case(users):
    from resolver import workflow
    from resolver.agent.registry import ToolContext

    def make(text="The collection dashboard is showing incorrect numbers.", user="riya"):
        cid = workflow.create_case(users[user], text, wake=False)
        return cid, ToolContext(case_id=cid, turn_id="test")
    return make


def run(ctx, name, **args):
    """Execute a tool through the registry (validation + audit), returning (ok, result)."""
    from resolver.agent import orchestrator  # noqa: F401  (registers tools)
    from resolver.agent.registry import execute
    return execute(ctx, name, args)
