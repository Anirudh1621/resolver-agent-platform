"""Autonomous bug-fix tools: isolated fix attempts, tests, outcome verification, repair requests and escalation.

A repair request (the sample service's internal "pull request" for human review) can only be opened from an attempt
that passes three independent checks, all recorded by the platform rather than asserted by the model:
  1. the full test suite passes, baseline tests included (run_tests);
  2. a new regression test fails on the original code and passes on the candidate (run_tests, regression check);
  3. the outcome is verified against an independent reference, tied to the original problem, this exact candidate
     and this exact data (verify_fix; see resolver/verification.py).
When attempts run out without such a candidate, the case is escalated to engineering automatically, with the
evidence, and nothing is deployed. Merging is always a human decision.
"""
import json
import shutil
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from resolver import config, db, sandbox, verification
from resolver.agent.registry import ToolError, tool
from resolver.agent.tools_case import _case, event
from resolver.agent.tools_investigation import evidence_coverage

PROTECTED_PREFIXES = ("config/", "data/", "logs/")


def _attempt(ctx, attempt_id) -> dict:
    a = db.q1("SELECT * FROM fix_attempts WHERE id=? AND case_id=?", (attempt_id, ctx.case_id))
    if not a:
        raise ToolError(f"fix attempt {attempt_id} not found for this case")
    return a


def _failure_summary(output: str) -> str:
    keep = [ln for ln in output.splitlines()
            if ln.startswith(("FAILED", "ERROR", "E ")) or " passed" in ln or " failed" in ln or "timed out" in ln]
    return "\n".join(keep[-25:]) or output[-1500:]


def _new_tests(attempt: dict) -> list[str]:
    baseline = set(sandbox.baseline_tests())
    return sorted(f for f in attempt["changed_files"]
                  if f.startswith("tests/") and f.endswith(".py") and f not in baseline
                  and f.rsplit("/", 1)[-1].startswith("test_"))


def _used(case_id: int) -> int:
    return db.q1("SELECT COUNT(*) AS n FROM fix_attempts WHERE case_id=?", (case_id,))["n"]


@tool("propose_fix", """
Create a candidate code fix in an ISOLATED workspace copy of the service (production is never touched).
Edits are exact find/replace: 'find' must match exactly `count` times (default 1) and every occurrence is replaced
(copy the text from read_source_file without line numbers; use count when the same code appears several times).
Add a NEW regression test file under tests/ (new_files) that fails on the current code and passes with your fix:
baseline tests and test configuration (conftest.py, pytest.ini) cannot be changed. To build on a previous attempt
pass base_attempt_id; otherwise the attempt starts from production code. Only for cases classified as 'bug'.
Configuration files are protected: config changes need a config_change ticket + human approval instead.
A limited number of attempts is allowed per case.""",
      {
          "hypothesis": {"type": "string", "description": "What you believe is wrong and why this change fixes it"},
          "root_cause": {"type": "string"},
          "edits": {"type": "array", "items": {"type": "object", "properties": {
              "path": {"type": "string"}, "find": {"type": "string"}, "replace": {"type": "string"},
              "count": {"type": "integer", "description": "how many times 'find' occurs (all are replaced); default 1"}},
              "required": ["path", "find", "replace"]}},
          "new_files": {"type": "array", "items": {"type": "object", "properties": {
              "path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}},
          "base_attempt_id": {"type": "integer"},
      }, ["hypothesis", "root_cause"], risk="sandbox_write")
def propose_fix(ctx, hypothesis, root_cause, edits=None, new_files=None, base_attempt_id=None):
    case = _case(ctx)
    category = (case["classification"] or {}).get("category")
    if category != "bug":
        raise ToolError(f"autonomous fixes are only allowed for cases classified as 'bug' (current: {category}). "
                        f"If the evidence shows a code defect, reclassify first with set_classification.")
    confidence = float((case["classification"] or {}).get("confidence") or 0)
    if confidence < config.settings.min_fix_confidence:
        raise ToolError(f"the 'bug' classification has confidence {confidence:.0%}, below the "
                        f"{config.settings.min_fix_confidence:.0%} required before changing code. Reproduce the defect "
                        f"(API vs database, logs, code) and call set_classification again with that evidence first.")
    if not edits and not new_files:
        raise ToolError("provide at least one edit or new file")
    for e in (edits or []) + (new_files or []):
        try:  # compare canonical paths: 'collections_app/../config/x' must not slip past the prefix check
            rel = sandbox.normalize_rel(e["path"])
        except ValueError as err:
            raise ToolError(str(err))
        if f"{rel}/".startswith(PROTECTED_PREFIXES):
            raise ToolError(f"'{e['path']}' is protected production configuration/data. Configuration changes are "
                            f"operational changes: use create_tickets(kind='config_change') and request_approval.")
    used = _used(ctx.case_id)
    if used >= config.settings.max_fix_attempts:
        raise ToolError(f"maximum of {config.settings.max_fix_attempts} fix attempts reached. Stop trying: escalate "
                        f"with escalate_to_engineering including everything you learned from the failed attempts.")
    base = None
    if base_attempt_id:
        base = Path(_attempt(ctx, base_attempt_id)["workspace"])
    attempt_no = used + 1
    ws = sandbox.create_workspace(ctx.case_id, attempt_no, base)
    try:
        changed = sandbox.apply_edits(ws, edits or [], new_files or [])
    except (ValueError, KeyError) as e:
        shutil.rmtree(ws, ignore_errors=True)
        raise ToolError(f"could not apply edits (no attempt was consumed): {e}")
    if base_attempt_id:
        changed = sorted(set(changed) | set(_attempt(ctx, base_attempt_id)["changed_files"]))
    diff = sandbox.diff_against_prod(ws, changed)
    aid = db.insert("fix_attempts", {
        "case_id": ctx.case_id, "attempt_no": attempt_no, "hypothesis": hypothesis, "root_cause": root_cause,
        "edits": {"edits": edits or [], "new_files": [f["path"] for f in new_files or []]},
        "changed_files": changed, "diff": diff, "workspace": str(ws), "base_attempt_id": base_attempt_id,
        "created_at": db.now(),
    })
    db.update_case(ctx.case_id, status="fixing")
    event(ctx, f"Fix attempt #{attempt_no} prepared in an isolated workspace ({', '.join(changed)}). Hypothesis: {hypothesis}")
    out = {"attempt_id": aid, "attempt_no": attempt_no, "changed_files": changed, "diff": diff[:3500],
           "next": "call run_tests with this attempt_id"}
    if not _new_tests({"changed_files": changed}):
        out["warning"] = ("this attempt adds no new test file under tests/: a repair request needs a regression test "
                          "that fails on the original code")
    return out


@tool("run_tests", """Run the service's FULL test suite (baseline tests plus yours) inside a fix attempt's workspace, then
check that your new test fails on the original code (a regression test must prove the bug). Pass `tests` (paths under
tests/) for a quick focused run while debugging: a focused run is reported but never counts as the full run.""",
      {"attempt_id": {"type": "integer"},
       "tests": {"type": "array", "items": {"type": "string"}, "description": "optional: only these test files"}},
      ["attempt_id"], risk="sandbox_write")
def run_tests(ctx, attempt_id, tests=None):
    a = _attempt(ctx, attempt_id)
    ws = Path(a["workspace"])
    if tests:
        try:
            rels = [sandbox.normalize_rel(t) for t in tests]
        except ValueError as e:
            raise ToolError(str(e))
        if any(not r.startswith("tests/") or not sandbox.safe_path(ws, r).is_file() for r in rels):
            raise ToolError("focused runs take existing test files under tests/ (see read_source_file with attempt_id)")
        status, output, _ = sandbox.run_tests(ws, tests=rels)
        db.audit("fix.tests_focused", {"attempt_id": attempt_id, "status": status, "tests": rels},
                 case_id=ctx.case_id, turn_id=ctx.turn_id, actor_type="agent", actor_id="agent", ok=status == "passed")
        return {"status": status, "focused_on": rels, "summary": _failure_summary(output),
                "note": "focused run only: the full suite (run_tests without `tests`) is still required"}
    if db.fault_enabled("tests_fail"):
        # Fault injection: a downstream regression appears that the change did not anticipate.
        (ws / "tests" / "test_injected_regression.py").write_text(
            "def test_downstream_reconciliation_export():\n"
            "    # injected fault: simulates a regression detected by a downstream suite\n"
            "    assert False, 'reconciliation export totals changed unexpectedly (injected fault)'\n",
            encoding="utf-8", newline="\n")
    status, output, results = sandbox.run_tests(ws)
    baseline_modules = {b[:-3].replace("/", ".") for b in sandbox.baseline_tests()}
    broken = sorted(t for t, r in results.items() if t.split("::")[0] in baseline_modules and r != "passed")
    if status == "passed" and broken:  # e.g. a baseline test skipped by the candidate's code
        status = "failed"
        output += f"\nFAILED baseline tests did not pass (skipped or failing): {broken[:5]}"
    regression = sandbox.regression_check(ws, _new_tests(a)) if status == "passed" else {
        "status": "not_run", "detail": "runs once the full suite passes"}
    if regression["status"] == "proven":  # the tests that fail on the original must really pass (not skip) here
        not_passing = [t for t in regression["failing_on_original"] if results.get(t) != "passed"]
        if not_passing:
            regression = {"status": "invalid", "detail": f"{len(not_passing)} test(s) that fail on the original code "
                                                         f"did not pass on the candidate (skipped?): {not_passing[:3]}"}
    db.update("fix_attempts", "id", attempt_id, {"test_status": status, "test_output": output[-6000:],
                                                  "regression": regression})
    event(ctx, f"Tests for fix attempt #{a['attempt_no']}: {status.upper()}"
               + (f". Regression test: {regression['status'].replace('_', ' ')}" if status == "passed" else ""))
    db.audit("fix.tests", {"attempt_id": attempt_id, "status": status, "regression": regression["status"],
                           "tests": len(results)}, case_id=ctx.case_id, turn_id=ctx.turn_id,
             actor_type="agent", actor_id="agent", ok=status == "passed")
    remaining = config.settings.max_fix_attempts - _used(ctx.case_id)
    result = {"status": status, "summary": _failure_summary(output), "tests_run": len(results),
              "regression_test": regression}
    if status == "passed" and regression["status"] == "proven":
        result["next_step"] = (f"Tests passed and your regression test proves the bug. Now verify the OUTCOME: "
                               f"verify_fix(attempt_id={attempt_id}, path=..., params=...) with the production request "
                               f"that showed the problem. It compares the candidate with the independent reference "
                               f"across all the data, not only the example you looked at.")
    elif status == "passed":
        result["guidance"] = (f"Tests pass, but {regression['detail']}. A repair request needs a NEW test file under "
                              f"tests/ that fails on the original code because of the bug. Prepare another attempt "
                              f"(base_attempt_id={attempt_id}) that adds one. {remaining} attempt(s) left.")
    elif remaining > 0:
        result["guidance"] = (f"{remaining} attempt(s) left. Re-examine your hypothesis against the failing assertion "
                              f"before changing code; read the attempt's files with read_source_file(attempt_id=...) "
                              f"and use focused runs to debug your own test. If the failure contradicts your root "
                              f"cause, investigate more. If you cannot explain the failure, escalate.")
    escalated = _auto_escalate_if_exhausted(ctx)
    if escalated:
        result.update(escalated)
    return result


def _complaint(path: str, params: dict | None) -> tuple[str, dict]:
    parts = urlsplit(path or "")
    merged = dict(parse_qsl(parts.query))
    merged.update({k: str(v) for k, v in (params or {}).items()})
    return parts.path.rstrip("/") or "/", merged


def _reproduced(case_id: int, path: str, params: dict) -> bool:
    """Did the agent call this exact request on PRODUCTION earlier in the case, and get a real answer?"""
    for row in db.q("SELECT details FROM audit_log WHERE case_id=? AND action='tool.call_service_api' AND ok=1",
                    (case_id,)):
        details = row["details"] or {}
        args = details.get("args") or {}
        if args.get("attempt_id") is not None or '"status_code": 200' not in details.get("result", ""):
            continue
        if _complaint(args.get("path", ""), args.get("params")) == (path, params):
            return True
    return False


@tool("verify_fix", """
Verify a fix attempt's OUTCOME after its tests pass. Give the production request that showed the problem (the
path and params you called with call_service_api). The platform then runs the candidate on a throwaway copy of the
data and compares it with the independent reference across every business day and segment derived from the data,
plus a changed fixture, and checks unrelated endpoints are unchanged. You get the number of mismatches, examples of
expected vs actual, and the service's reconciliation log lines for those dates. A repair request needs a PASSED
verification of the current candidate on the current data.""",
      {"attempt_id": {"type": "integer"}, "path": {"type": "string"}, "params": {"type": "object"}},
      ["attempt_id", "path"], risk="sandbox_write")
def verify_fix(ctx, attempt_id, path, params=None):
    a = _attempt(ctx, attempt_id)
    if a["test_status"] != "passed":
        raise ToolError(f"run the full test suite first: tests for attempt {attempt_id} are '{a['test_status']}'")
    cpath, cparams = _complaint(path, params)
    if not _reproduced(ctx.case_id, cpath, cparams):
        raise ToolError(f"{cpath} {cparams} was not reproduced on production in this case. Verification is tied to "
                        f"the original problem: first call_service_api with that request (without attempt_id), then "
                        f"verify with the same path and params.")
    ws = Path(a["workspace"])
    found = verification.verifier_for(cpath)
    base = {"case_id": ctx.case_id, "attempt_id": attempt_id, "complaint": {"path": cpath, "params": cparams},
            "candidate_hash": verification.candidate_hash(ws), "snapshot_hash": verification.snapshot_hash(),
            "created_at": db.now()}
    if not found:
        vid = db.insert("verifications", {**base, "verifier": "none", "status": "unsupported",
                                          "summary": f"No contract check exists for {cpath}."})
        event(ctx, f"Outcome verification for attempt #{a['attempt_no']}: UNSUPPORTED (no contract check for {cpath}).")
        out = {"verification_id": vid, "status": "unsupported"}
        tid = _escalate_for_human_verification(ctx, a, cpath)
        out.update({"escalated": f"TKT-{tid}",
                    "guidance": f"The platform cannot verify outcomes for {cpath} automatically, so no further attempt "
                                f"could lead to a repair request. The case was escalated to engineering as TKT-{tid} "
                                f"with this attempt, its tests and your investigation, so a person can verify it. "
                                f"Nothing was deployed. You may call escalate_to_engineering once to add your evidence "
                                f"and hypotheses to that ticket; then tell the requester plainly what happens next."})
        return out
    name, check = found
    try:
        res = check(ws)
    except (verification.VerificationError, sandbox.PreviewError) as e:
        vid = db.insert("verifications", {**base, "verifier": name, "status": "error", "summary": str(e)[:1500]})
        event(ctx, f"Outcome verification for attempt #{a['attempt_no']} could not run.")
        out = {"verification_id": vid, "status": "error", "detail": str(e)[:1500]}
        escalated = _auto_escalate_if_exhausted(ctx)
        return {**out, **(escalated or {})}
    vid = db.insert("verifications", {**base, "verifier": name, "status": res["status"], "coverage": res["coverage"],
                                      "mismatches": res["mismatches"], "summary": res["summary"]})
    event(ctx, f"Outcome verification for attempt #{a['attempt_no']}: {res['status'].upper()}. {res['summary']}")
    db.audit("fix.verified", {"attempt_id": attempt_id, "status": res["status"], "verification_id": vid,
                              "mismatches": res["mismatch_count"]}, case_id=ctx.case_id, turn_id=ctx.turn_id,
             actor_type="agent", actor_id="agent", ok=res["status"] == "passed")
    out = {"verification_id": vid, "status": res["status"], "summary": res["summary"], "coverage": res["coverage"],
           "mismatch_count": res["mismatch_count"], "examples": res["mismatches"]}
    if res["status"] == "passed":
        out["next_step"] = f"Outcome verified. You may open_pull_request(attempt_id={attempt_id}) for human review."
        return out
    logs = verification.reconciliation_logs(res["mismatch_dates"])
    if logs:
        out["reconciliation_logs"] = logs
    unchecked = [s for s, used in evidence_coverage(ctx.case_id).items() if not used]
    if unchecked:
        out["evidence_not_yet_checked"] = unchecked
    remaining = config.settings.max_fix_attempts - _used(ctx.case_id)
    out["guidance"] = (f"The candidate still differs from the reference ({res['mismatch_count']} mismatches). Your "
                       f"root cause does not explain the whole discrepancy: compare the examples (which days, which "
                       f"fields, in which direction) and look for another contributing cause. {remaining} attempt(s) "
                       f"left; build on this one with base_attempt_id={attempt_id}.")
    escalated = _auto_escalate_if_exhausted(ctx)
    if escalated:
        out.update(escalated)
    return out


def latest_verification(attempt_id: int) -> dict | None:
    return db.q1("SELECT * FROM verifications WHERE attempt_id=? ORDER BY id DESC", (attempt_id,))


def repair_gate(attempt_id: int) -> dict:
    """Everything a repair request needs, re-checked now. {ok, reason, tests, regression, verification}."""
    a = db.q1("SELECT * FROM fix_attempts WHERE id=?", (attempt_id,))
    if not a:
        return {"ok": False, "reason": "the fix attempt no longer exists"}
    v = latest_verification(attempt_id)
    state = {"tests": a["test_status"], "regression": (a.get("regression") or {}).get("status", "not_run"),
             "verification": v["status"] if v else "not_run", "verification_id": v["id"] if v else None}

    def no(reason):
        return {**state, "ok": False, "reason": reason}
    if a["test_status"] != "passed":
        said = {"not_run": "have not been run", "failed": "failed", "error": "could not run"}.get(
            a["test_status"], f"ended as '{a['test_status']}'")
        return no(f"Tests for attempt #{a['attempt_no']} {said}.")
    if state["regression"] != "proven":
        return no(f"Attempt #{a['attempt_no']} has no regression test that fails on the original code "
                  f"({state['regression'].replace('_', ' ')}).")
    if not v:
        return no(f"The outcome of attempt #{a['attempt_no']} has not been verified.")
    if v["status"] != "passed":
        return no(f"Outcome verification {v['status']}: {v['summary'][:300]}")
    ws = Path(a["workspace"])
    if not ws.is_dir():
        return {**no("The attempt's workspace is missing, so the verified candidate no longer exists."),
                "verification": "stale"}
    if verification.candidate_hash(ws) != v["candidate_hash"]:
        return {**no("The attempt's files changed after verification: the evidence is stale."), "verification": "stale"}
    if verification.snapshot_hash() != v["snapshot_hash"]:
        return {**no("Production data or code changed after verification: the evidence is stale."),
                "verification": "stale"}
    return {**state, "ok": True, "reason": v["summary"]}


@tool("open_pull_request", """
Open a repair request (pull request) for human code review from a fix attempt whose full test suite passed, whose new
regression test fails on the original code, and whose outcome verify_fix PASSED on the current data. The platform
re-checks all of this and writes the evidence into the description. Nothing is deployed: an engineer must review and
merge. Describe root cause, evidence, change and tests; `notes` is optional extra context for the reviewer.""",
      {"attempt_id": {"type": "integer"}, "title": {"type": "string"}, "description": {"type": "string"},
       "notes": {"type": "string"}},
      ["attempt_id", "title", "description"], risk="external_write")
def open_pull_request(ctx, attempt_id, title, description, notes=""):
    a = _attempt(ctx, attempt_id)
    gate = repair_gate(attempt_id)
    if not gate["ok"]:
        raise ToolError(f"repair request blocked: {gate['reason']} Tests passing is not enough: the platform needs "
                        f"run_tests (full suite + regression test) and a passed verify_fix for this attempt.")
    if db.q1("SELECT id FROM pull_requests WHERE case_id=? AND status='open'", (ctx.case_id,)):
        raise ToolError("this case already has an open pull request")
    v = latest_verification(attempt_id)
    evidence = (f"## Evidence recorded by the platform\n"
                f"- Tests: full suite passed\n- Regression test: {(a['regression'] or {}).get('detail', '')}\n"
                f"- Outcome verified ({v['verifier']}, verification #{v['id']}): {v['summary']}\n"
                f"- Original problem: GET {v['complaint']['path']} {json.dumps(v['complaint']['params'])}\n"
                f"- Candidate fingerprint {v['candidate_hash']}, data fingerprint {v['snapshot_hash']}")
    body = description.rstrip() + "\n\n" + evidence + (f"\n\n## Notes from the agent\n{notes.strip()}" if notes.strip() else "")
    pr_id = db.insert("pull_requests", {
        "case_id": ctx.case_id, "attempt_id": attempt_id, "title": title, "description": body,
        "diff": a["diff"], "created_at": db.now(), "updated_at": db.now(),
    })
    ap = db.insert("approvals", {"case_id": ctx.case_id, "kind": "pr_merge", "subject_ref": f"PR-{pr_id}",
                                 "requested_role": "engineer", "summary": title, "created_at": db.now()})
    db.update_case(ctx.case_id, status="awaiting_review")
    db.notify("role:engineer", f"PR-{pr_id} awaiting review for case #{ctx.case_id}: {title}", ctx.case_id)
    event(ctx, f"Pull request PR-{pr_id} opened for human review (approval AP-{ap}).")
    return {"pr_id": pr_id, "approval_id": ap, "status": "awaiting engineer review"}


@tool("escalate_to_engineering", """
Escalate an issue you could not resolve autonomously to engineering, with a complete investigation report so
no one has to redo your work: what was reported, reproduction, evidence, hypotheses (confirmed/refuted),
fix attempts with their test and verification results (attached automatically), and suggested next steps.""",
      {
          "summary": {"type": "string"},
          "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
          "reproduction": {"type": "string"},
          "evidence": {"type": "array", "items": {"type": "string"}},
          "hypotheses": {"type": "array", "items": {"type": "string"}, "description": "Each prefixed CONFIRMED/REFUTED/OPEN"},
          "suggested_next_steps": {"type": "array", "items": {"type": "string"}},
      }, ["summary", "severity", "evidence", "hypotheses"], risk="external_write")
def escalate_to_engineering(ctx, summary, severity, evidence, hypotheses, reproduction="", suggested_next_steps=None):
    tid = _escalate(ctx, summary, severity, evidence, hypotheses, reproduction, suggested_next_steps)
    return {"ticket_id": tid, "status": "escalated"}


def _auto_escalate_if_exhausted(ctx) -> dict | None:
    """Out of attempts and no candidate passes the repair gate: escalate now, in code, with the evidence."""
    if _used(ctx.case_id) < config.settings.max_fix_attempts:
        return None
    if db.q1("SELECT id FROM pull_requests WHERE case_id=? AND status IN ('open','merged')", (ctx.case_id,)):
        return None
    attempts = db.q("SELECT * FROM fix_attempts WHERE case_id=? ORDER BY attempt_no", (ctx.case_id,))
    gates = {a["id"]: repair_gate(a["id"]) for a in attempts}
    if any(g["ok"] for g in gates.values()):
        return None
    if any(g["tests"] == "passed" and g["regression"] == "proven" and g["verification"] in ("not_run", "stale")
           for g in gates.values()):
        return None  # a candidate that passed its tests can still be (re)verified
    if gates[attempts[-1]["id"]]["tests"] == "not_run":
        return None  # the last candidate has not been tested yet
    if db.q1("SELECT id FROM tickets WHERE case_id=? AND kind='bug_escalation' AND status NOT IN ('done','wont_do')",
             (ctx.case_id,)):
        return None
    tid = _escalate(ctx, summary="Autonomous fix failed: no fix attempt passed tests, regression and outcome "
                                 "verification.", severity="high",
                    evidence=[f"Attempt #{a['attempt_no']}: {gates[a['id']]['reason']}" for a in attempts],
                    hypotheses=[f"OPEN: attempt #{a['attempt_no']}: {a['hypothesis']}" for a in attempts], auto=True)
    return {"escalated": f"TKT-{tid}",
            "guidance": f"No fix attempts remain, so the case was AUTOMATICALLY escalated to engineering as TKT-{tid} "
                        f"with every attempt, its tests and its verification attached. Nothing was deployed. You may "
                        f"call escalate_to_engineering once to add your evidence and hypotheses to that ticket. Then "
                        f"tell the requester honestly: no verified fix was found, production is unchanged, and "
                        f"engineering now owns it."}


def _escalate_for_human_verification(ctx, attempt: dict, path: str) -> int:
    """No automatic outcome check exists for this problem: hand the tested candidate to a person (one ticket per case;
    an existing escalation is enriched, not duplicated). Production is untouched; the workspace is kept for review."""
    attempts = db.q("SELECT * FROM fix_attempts WHERE case_id=? ORDER BY attempt_no", (ctx.case_id,))
    existing = db.q1("SELECT id FROM tickets WHERE case_id=? AND kind='bug_escalation' AND status NOT IN "
                     "('done','wont_do') ORDER BY id DESC", (ctx.case_id,))
    if existing:
        return existing["id"]
    tid = _escalate(ctx, summary=f"Needs human verification: attempt #{attempt['attempt_no']} passed its tests, but no "
                                 f"automatic outcome check exists for {path}, so the platform cannot open a repair "
                                 f"request.", severity="medium",
                    evidence=[f"Attempt #{a['attempt_no']}: {repair_gate(a['id'])['reason']}" for a in attempts],
                    hypotheses=[f"OPEN: attempt #{a['attempt_no']}: {a['hypothesis']}" for a in attempts],
                    suggested_next_steps=[f"Review attempt #{attempt['attempt_no']}'s diff in the case's Fix tab and "
                                          f"check the outcome of {path} by hand before applying it."], auto=True)
    event(ctx, f"The platform cannot check the outcome of {path} automatically, so a person must verify this fix. "
               f"Escalated to engineering as TKT-{tid}; nothing was deployed and production is unchanged.")
    return tid


def _escalate(ctx, summary, severity, evidence, hypotheses, reproduction="", suggested_next_steps=None, auto=False):
    """Create the escalation ticket, or enrich the one created automatically when attempts ran out."""
    case = _case(ctx)
    attempts = db.q("SELECT * FROM fix_attempts WHERE case_id=? ORDER BY attempt_no", (ctx.case_id,))
    parts = [f"## Summary\n{summary}", f"## Reported by\n{case['requester_id']}: {case['description']}"]
    if reproduction:
        parts.append(f"## Reproduction\n{reproduction}")
    parts.append("## Evidence\n" + "\n".join(f"- {e}" for e in evidence))
    parts.append("## Hypotheses\n" + "\n".join(f"- {h}" for h in hypotheses))
    if attempts:
        lines = []
        for a in attempts:
            v = latest_verification(a["id"])
            lines.append(f"- Attempt #{a['attempt_no']} (tests: {a['test_status']}; regression test: "
                         f"{(a.get('regression') or {}).get('status', 'not_run')}; outcome: "
                         f"{v['status'] if v else 'not verified'}): {a['hypothesis']}\n"
                         f"  Files: {', '.join(a['changed_files'])}\n"
                         f"  Test summary: {_failure_summary(a['test_output'])[:600]}"
                         + (f"\n  Verification: {v['summary'][:500]}" if v else ""))
        parts.append("## Autonomous fix attempts\n" + "\n".join(lines))
    if suggested_next_steps:
        parts.append("## Suggested next steps\n" + "\n".join(f"- {s}" for s in suggested_next_steps))
    title = f"[{severity.upper()}] {case['title']}"
    existing = db.q1("SELECT id FROM tickets WHERE case_id=? AND kind='bug_escalation' AND status NOT IN ('done','wont_do') "
                     "ORDER BY id DESC", (ctx.case_id,))
    if existing:  # one escalation per case: the agent's report replaces the automatic one
        tid = existing["id"]
        db.update("tickets", "id", tid, {"title": title, "description": "\n\n".join(parts), "updated_at": db.now()})
        event(ctx, f"Updated escalation TKT-{tid} with the investigation report.")
        db.audit("case.escalation_updated", {"ticket_id": tid}, case_id=ctx.case_id, turn_id=ctx.turn_id,
                 actor_type="agent", actor_id="agent")
        return tid
    tid = db.insert("tickets", {
        "case_id": ctx.case_id, "kind": "bug_escalation", "title": title,
        "description": "\n\n".join(parts), "acceptance_criteria": [], "assignee_role": "engineer",
        "created_at": db.now(), "updated_at": db.now(),
    })
    db.update_case(ctx.case_id, status="escalated")
    db.notify("role:engineer", f"Escalation TKT-{tid} ({severity}) for case #{ctx.case_id}: {summary[:150]}", ctx.case_id)
    how = "automatically (no fix attempt passed all checks)" if auto else "with the full investigation report"
    event(ctx, f"Escalated to engineering as TKT-{tid} {how}.")
    db.audit("case.escalated", {"ticket_id": tid, "auto": auto}, case_id=ctx.case_id, turn_id=ctx.turn_id,
             actor_type="agent" if not auto else "system", actor_id="agent" if not auto else "guardrail")
    return tid
