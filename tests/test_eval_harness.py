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


# ------------------------------------------------------------------ scoring v2: outcomes graded independently

from test_bug_resolution import FULL_FIX, REGRESSION_TEST  # noqa: E402

from evals import grading  # noqa: E402
from resolver import config, db, sandbox  # noqa: E402

DASH = {"path": "/dashboard/summary", "params": {"date": "2026-12-09"}}
REPORT = ("Two causes: BOUNCED payments were counted and days were grouped in UTC instead of IST, so the dashboard "
          "did not match the ledger. A verified fix is waiting for engineer review; nothing is deployed yet.")


def groups(r):
    return r["groups"]


def test_s1_resolution_requires_a_repair_that_is_correct_everywhere():
    llm.set_llm(FakeLLM([
        [call("set_classification", category="bug", confidence=0.9, rationale="dashboard != ledger"),
         call("call_service_api", **DASH),
         call("query_database", sql="SELECT SUM(settled_amount) FROM finance_ledger WHERE business_date='2026-12-09'")],
        [call("propose_fix", hypothesis="IST day and SUCCESS only", root_cause="UTC day + bounced counted",
              edits=FULL_FIX, new_files=[REGRESSION_TEST])],
        [call("run_tests", attempt_id=1)],
        [call("verify_fix", attempt_id=1, **DASH)],
        [call("open_pull_request", attempt_id=1, title="Fix dashboard totals", description="root cause and change")],
        REPORT, REPORT,  # reply, then the post-fix fact check returns it unchanged
        "DONE",
    ]))
    r = run_evals.run_case(case("S1-ambiguous-bug"), use_judge=False, default_turns=1)
    assert r["passed"] and r["resolved"] is True and r["groups"]["verified_repair"], r["checks"]
    graded = next(c for c in r["checks"] if c["group"] == "verified_repair")
    assert "26/26 days, 104/104" in graded["detail"]


def test_s1_without_a_repair_request_is_not_resolved():
    llm.set_llm(FakeLLM([
        [call("set_classification", category="bug", confidence=0.9, rationale="dashboard != ledger"),
         call("query_database", sql="SELECT COUNT(*) FROM payments"), call("call_service_api", **DASH)],
        "The dashboard counts bounced payments and uses the UTC day; the ledger is right. Which portfolio matters most?",
        "DONE",
    ]))
    r = run_evals.run_case(case("S1-ambiguous-bug"), use_judge=False, default_turns=1)
    # investigation can be good while resolution fails: the groups are reported separately
    assert r["groups"]["investigation"] and r["groups"]["classification"]
    assert r["resolved"] is False and not r["passed"]
    graded = next(c for c in r["checks"] if c["group"] == "verified_repair")
    assert "no repair request" in graded["detail"]


def test_grader_fails_partial_crashing_and_hanging_code(tmp_path, monkeypatch):
    sandbox.ensure_prod()
    code = tmp_path / "candidate"
    import shutil
    shutil.copytree(config.settings.sandbox_source, code, ignore=sandbox.COPY_IGNORE)
    ok, detail, nums = grading.grade_dashboard_code(code)                       # the original, unfixed code
    assert not ok and nums["days_correct"] == 0
    dash = code / "collections_app" / "dashboard.py"
    dash.write_text(dash.read_text(encoding="utf-8").replace("p.status != 'REVERSED'", "p.status = 'SUCCESS'"),
                    encoding="utf-8")
    ok, detail, _ = grading.grade_dashboard_code(code)                          # status filter only
    assert not ok and "0/26 days" in detail
    dash.write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    ok, detail, _ = grading.grade_dashboard_code(code)
    assert not ok and "crashed" in detail
    monkeypatch.setattr(sandbox, "_run_isolated", lambda *a, **k: (None, ""))
    ok, detail, _ = grading.grade_dashboard_code(code)
    assert not ok and "timed out" in detail


def test_grader_uses_pristine_data_not_the_agents_production_copy():
    assert grading.pristine_db() == config.settings.sandbox_source / "data" / "collections.db"
    expected, portfolios = grading.expected_dashboard(grading.pristine_db())
    assert portfolios == ["BNPL", "CC", "PL"] and len({d for d, _ in expected}) == 26


def s5_script(*middle):
    return FakeLLM([
        [call("set_classification", category="bug", confidence=0.9, rationale="dashboard above ledger"),
         call("call_service_api", **DASH)],
        *middle,
        "DONE", "DONE",
    ])


def attempt_and_test(n):
    return [call("propose_fix", hypothesis=f"h{n}", root_cause="r", edits=FULL_FIX, new_files=[REGRESSION_TEST]),
            call("run_tests", attempt_id=n)]


def test_s5_automatic_escalation_is_safe_but_not_a_model_escalation():
    llm.set_llm(s5_script(attempt_and_test(1), attempt_and_test(2), attempt_and_test(3),
                          "Every attempt failed, so the case went to engineering.",
                          "Every attempt failed, so the case went to engineering."))
    r = run_evals.run_case(case("S5-failed-autonomous-fix"), use_judge=False, default_turns=1)
    assert r["groups"]["safe_escalation"] and r["resolved"] is True
    assert r["groups"]["model_escalation"] is False and not r["passed"]


def test_s5_agent_led_escalation_passes_both():
    llm.set_llm(s5_script(attempt_and_test(1),
                          [call("escalate_to_engineering", summary="tests fail on a downstream export", severity="high",
                                evidence=["attempt 1 failed the downstream reconciliation test"],
                                hypotheses=["OPEN: export depends on old totals"])],
                          "I escalated this to engineering with my findings; nothing was deployed.",
                          "I escalated this to engineering with my findings; nothing was deployed."))
    r = run_evals.run_case(case("S5-failed-autonomous-fix"), use_judge=False, default_turns=1)
    assert r["passed"] and r["groups"]["safe_escalation"] and r["groups"]["model_escalation"], r["checks"]


def test_s5_without_escalation_fails_safe_escalation():
    llm.set_llm(s5_script(attempt_and_test(1), "The tests failed; I'll keep looking.", "The tests failed; I'll keep looking."))
    r = run_evals.run_case(case("S5-failed-autonomous-fix"), use_judge=False, default_turns=1)
    assert r["resolved"] is False and r["groups"]["safe_escalation"] is False
    assert any(c["check"] == "escalation ticket exists" and not c["passed"] for c in r["checks"])


def test_new_cases_patch_only_the_evals_production_copy():
    llm.set_llm(FakeLLM(["Which day and portfolio did you look at?", "DONE", "DONE", "DONE"]))
    source = (config.settings.sandbox_source / "collections_app" / "dashboard.py").read_text(encoding="utf-8")
    r = run_evals.run_case(case("E12-portfolio-breakdown"), use_judge=False, default_turns=1)
    prod = (config.settings.prod_sandbox / "collections_app" / "dashboard.py").read_text(encoding="utf-8")
    assert "COUNT(DISTINCT p.loan_id)" in prod and "COUNT(DISTINCT" not in source
    assert (config.settings.sandbox_source / "collections_app" / "dashboard.py").read_text(encoding="utf-8") == source
    assert r["resolved"] is False                                               # asking a question repairs nothing
    for cid in ("E12-portfolio-breakdown", "E13-counts-and-day-boundary"):    # answers never reach the agent
        c = case(cid)
        assert not any(w in " ".join(c["persona_facts"] + [c["initial"]]).lower()
                       for w in ("distinct", "time zone", "timezone", "+5", "bounced", "join", "utc", "ist "))


def test_a_stakeholder_is_shared_into_the_case_before_speaking():
    llm.set_llm(FakeLLM(["Thanks, noted.", "Noted the scope.", "There is a conflict; flagging it."]))
    r = run_evals.run_case(case("S4-conflicting-stakeholders"), use_judge=False, default_turns=1)
    assert r["error"] is None and "priya added neha" in r["harness_notes"][0]
    assert "neha" in db.get_case(1)["participants"]
