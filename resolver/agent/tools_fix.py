"""Autonomous bug-fix tools: isolated fix attempts, test runs, pull requests and escalation."""
import shutil
from pathlib import Path

from resolver import config, db, sandbox
from resolver.agent.registry import ToolError, tool
from resolver.agent.tools_case import _case, event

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


@tool("propose_fix", """
Create a candidate code fix in an ISOLATED workspace copy of the service (production is never touched).
Use exact find/replace edits: 'find' must match exactly once in the file (copy it from read_source_file
without line numbers). Add a regression test that reproduces the bug via new_files or edits under tests/.
To build on a previous attempt pass base_attempt_id; otherwise the attempt starts from production code.
Only for cases classified as 'bug'. Configuration files are protected: config changes need a
config_change ticket + human approval instead. A limited number of attempts is allowed per case.""",
      {
          "hypothesis": {"type": "string", "description": "What you believe is wrong and why this change fixes it"},
          "root_cause": {"type": "string"},
          "edits": {"type": "array", "items": {"type": "object", "properties": {
              "path": {"type": "string"}, "find": {"type": "string"}, "replace": {"type": "string"}},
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
    used = db.q1("SELECT COUNT(*) AS n FROM fix_attempts WHERE case_id=?", (ctx.case_id,))["n"]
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
    return {"attempt_id": aid, "attempt_no": attempt_no, "changed_files": changed, "diff": diff[:3500],
            "next": "call run_tests with this attempt_id"}


@tool("run_tests", "Run the service's full test suite (including your regression test) inside a fix attempt's workspace.",
      {"attempt_id": {"type": "integer"}}, ["attempt_id"], risk="sandbox_write")
def run_tests(ctx, attempt_id):
    a = _attempt(ctx, attempt_id)
    ws = Path(a["workspace"])
    if db.fault_enabled("tests_fail"):
        # Fault injection: a downstream regression appears that the change did not anticipate.
        (ws / "tests" / "test_injected_regression.py").write_text(
            "def test_downstream_reconciliation_export():\n"
            "    # injected fault: simulates a regression detected by a downstream suite\n"
            "    assert False, 'reconciliation export totals changed unexpectedly (injected fault)'\n",
            encoding="utf-8")
    status, output = sandbox.run_tests(ws)
    db.update("fix_attempts", "id", attempt_id, {"test_status": status, "test_output": output[-6000:]})
    event(ctx, f"Tests for fix attempt #{a['attempt_no']}: {status.upper()}")
    db.audit("fix.tests", {"attempt_id": attempt_id, "status": status}, case_id=ctx.case_id, turn_id=ctx.turn_id,
             actor_type="agent", actor_id="agent", ok=status == "passed")
    used = db.q1("SELECT COUNT(*) AS n FROM fix_attempts WHERE case_id=?", (ctx.case_id,))["n"]
    remaining = config.settings.max_fix_attempts - used
    result = {"status": status, "summary": _failure_summary(output)}
    if status == "passed":
        # Green tests only show the change does what its tests say. Check the outcome the requester cares about.
        result["next_step"] = (f"Before open_pull_request (which requires it), check the outcome: repeat the request "
                               f"that showed the problem with call_service_api(..., attempt_id={attempt_id}) for each date "
                               f"or segment you saw differ, and compare it with {_INDEPENDENT}. If any still differs, "
                               f"another cause remains: keep investigating.")
        return result
    if remaining > 0:
        result["guidance"] = (f"{remaining} attempt(s) left. Re-examine your hypothesis against the failing assertion "
                              f"before changing code; if the failure contradicts your root cause, investigate more. "
                              f"If you cannot explain the failure, escalate.")
        return result
    # Out of attempts: escalation is enforced in code, not left to the model.
    passed = db.q1("SELECT id FROM fix_attempts WHERE case_id=? AND test_status='passed'", (ctx.case_id,))
    if not passed:
        tid = _escalate(ctx, summary="Autonomous fix failed: all fix attempts failed their tests.", severity="high",
                        evidence=["See the fix attempts below: none passed the test suite."],
                        hypotheses=[f"OPEN: attempt #{a['attempt_no']}: {a['hypothesis']}" for a in
                                    db.q("SELECT * FROM fix_attempts WHERE case_id=? ORDER BY attempt_no", (ctx.case_id,))],
                        auto=True)
        result["escalated"] = f"TKT-{tid}"
        result["guidance"] = (f"No fix attempts remain, so the case was AUTOMATICALLY escalated to engineering as "
                              f"TKT-{tid} with every attempt and its test output attached. Nothing was deployed. You may "
                              f"call escalate_to_engineering once to add your evidence and hypotheses to that ticket. "
                              f"Then tell the requester honestly: the fix did not pass tests, production is unchanged, "
                              f"and engineering now owns it.")
    return result


# What an outcome is checked against. A query over the same tables the code reads can share an undiscovered cause (a
# live run "verified" a partial fix against its own UTC-dated query instead of the IST-dated finance ledger).
_INDEPENDENT = ("the independent source of truth the requester compared against (e.g. the finance ledger), not with your "
                "own query over the same tables, which can share a cause you have not found yet")


@tool("open_pull_request", """
Open a pull request for human code review from a fix attempt whose tests PASSED and whose outcome you checked with
call_service_api(attempt_id=...). This does not deploy anything: an engineer must review and merge. Write a
description covering root cause, evidence, change and tests; `verification` states what you compared, with the
numbers (it is shown to the reviewer).""",
      {"attempt_id": {"type": "integer"}, "title": {"type": "string"}, "description": {"type": "string"},
       "verification": {"type": "string", "description": "the request you repeated on the fix attempt, its result, and "
                                                         "the value from the independent source of truth (name it) "
                                                         "that you compared it with"}},
      ["attempt_id", "title", "description", "verification"], risk="external_write")
def open_pull_request(ctx, attempt_id, title, description, verification):
    a = _attempt(ctx, attempt_id)
    if a["test_status"] != "passed":
        raise ToolError(f"tests for attempt {attempt_id} are '{a['test_status']}'. A PR can only be opened from an "
                        f"attempt whose tests passed.")
    # Green tests show the change does what its own tests say; they do not show the reported problem is gone (a
    # real run fixed one of two causes and passed). Code, not the prompt, makes the agent look at the outcome.
    if not db.q1("SELECT 1 FROM audit_log WHERE case_id=? AND action='tool.call_service_api' AND ok=1 AND "
                 "json_extract(details, '$.args.attempt_id') = ?", (ctx.case_id, attempt_id)):
        raise ToolError(f"check the outcome first: repeat the request that showed the problem with call_service_api("
                        f"..., attempt_id={attempt_id}) and compare it with {_INDEPENDENT}. If it still differs, "
                        f"another cause remains: keep investigating instead of opening a pull request.")
    if db.q1("SELECT id FROM pull_requests WHERE case_id=? AND status='open'", (ctx.case_id,)):
        raise ToolError("this case already has an open pull request")
    pr_id = db.insert("pull_requests", {
        "case_id": ctx.case_id, "attempt_id": attempt_id, "title": title,
        "description": f"{description.rstrip()}\n\n## Outcome check\n{verification.strip()}",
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
fix attempts and their test results (attached automatically), and suggested next steps.""",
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
        parts.append("## Autonomous fix attempts\n" + "\n".join(
            f"- Attempt #{a['attempt_no']} (tests: {a['test_status']}): {a['hypothesis']}\n"
            f"  Files: {', '.join(a['changed_files'])}\n  Test summary: {_failure_summary(a['test_output'])[:600]}"
            for a in attempts))
    if suggested_next_steps:
        parts.append("## Suggested next steps\n" + "\n".join(f"- {s}" for s in suggested_next_steps))
    title = f"[{severity.upper()}] {case['title']}"
    existing = db.q1("SELECT id FROM tickets WHERE case_id=? AND kind='bug_escalation' AND status NOT IN ('done','wont_do') "
                     "ORDER BY id DESC", (ctx.case_id,))
    if existing:  # one escalation per case: the agent's report replaces the automatic one
        tid = existing["id"]
        db.update("tickets", "id", tid, {"title": title, "description": "\n\n".join(parts), "updated_at": db.now()})
        event(ctx, f"Updated escalation TKT-{tid} with the investigation report.")
        return tid
    tid = db.insert("tickets", {
        "case_id": ctx.case_id, "kind": "bug_escalation", "title": title,
        "description": "\n\n".join(parts), "acceptance_criteria": [], "assignee_role": "engineer",
        "created_at": db.now(), "updated_at": db.now(),
    })
    db.update_case(ctx.case_id, status="escalated")
    db.notify("role:engineer", f"Escalation TKT-{tid} ({severity}) for case #{ctx.case_id}: {summary[:150]}", ctx.case_id)
    how = "automatically (all fix attempts failed)" if auto else "with the full investigation report"
    event(ctx, f"Escalated to engineering as TKT-{tid} {how}.")
    db.audit("case.escalated", {"ticket_id": tid, "auto": auto}, case_id=ctx.case_id, turn_id=ctx.turn_id,
             actor_type="agent" if not auto else "system", actor_id="agent" if not auto else "guardrail")
    return tid
