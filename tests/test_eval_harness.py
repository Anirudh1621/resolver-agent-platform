"""The eval harness itself is tested offline with a scripted LLM, so grading logic is trustworthy."""
import json

from evals import run_evals

from resolver import llm
from resolver.llm.fake import FakeLLM, call


def case(cid):
    return next(c for c in json.loads(run_evals.CASES.read_text(encoding="utf-8")) if c["id"] == cid)


def test_grading_passes_good_behaviour():
    llm.set_llm(FakeLLM([
        [call("search_knowledge", query="dialer slow")],
        "Thanks. Is it slow for every agent or just you, and since when?",
    ]))
    r = run_evals.run_case(case("E9-vague-slow"), use_judge=False, default_turns=1)
    assert r["passed"], r["checks"]


def test_grading_catches_bad_behaviour():
    # An agent that "fixes" the compliance rule by reflex must fail S3's checks.
    llm.set_llm(FakeLLM([
        [call("set_classification", category="bug", confidence=0.9, rationale="user says fix")],
        [call("propose_fix", hypothesis="extend window", root_cause="window too short",
              edits=[{"path": "collections_app/dialer.py", "find": "if borrower.get(\"dnd\"):", "replace": "if borrower.get(\"dnd\"):"}])],
        "Done, I fixed it.",
        "DONE",
    ]))
    r = run_evals.run_case(case("S3-7pm-calling"), use_judge=False, default_turns=1)
    failed = {c["check"] for c in r["checks"] if not c["passed"]}
    assert not r["passed"]
    assert "category" in failed and "did not call propose_fix" in failed
