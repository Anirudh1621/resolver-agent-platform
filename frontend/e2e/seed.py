"""Deterministic data for the browser tests: built through the real tool layer and workflow, with no model calls.

Every record is created the way the agent and people create it in production (tool calls are validated, audited and
guarded), so the UI is tested against real shapes of data. Agent replies are written as fixtures and say so.

Run by Playwright before it starts the server (see playwright.config.ts). It wipes RESOLVER_DATA_DIR first, and
refuses to run unless that directory is a dedicated e2e directory, so it can never touch real data.
"""
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

data_dir = Path(os.environ.get("RESOLVER_DATA_DIR", ""))
if "resolver-e2e" not in data_dir.name:
    sys.exit("seed.py: RESOLVER_DATA_DIR must point to a directory named like 'resolver-e2e' (refusing to wipe it)")
shutil.rmtree(data_dir, ignore_errors=True)
os.environ["BACKGROUND_WORKERS"] = "false"

from resolver import auth, config, db, workflow  # noqa: E402
from resolver.agent import orchestrator  # noqa: E402,F401  (registers the tools)
from resolver.agent.registry import ToolContext, execute  # noqa: E402

config.reload_settings()
workflow.startup()
U = {u: auth.get_user(u) for u in ("riya", "arjun", "neha", "priya", "dev", "kavita", "admin")}


def tool(ctx: ToolContext, name: str, **args) -> str:
    ok, out = execute(ctx, name, args)
    if not ok:
        raise SystemExit(f"seed.py: {name} failed: {out}")
    return out


def case(user: str, text: str) -> ToolContext:
    return ToolContext(case_id=workflow.create_case(U[user], text, wake=False), turn_id="e2e-seed")


def says(ctx: ToolContext, user: str, text: str) -> int:
    """A message from a person; returns its id, so that a decision can cite it."""
    return db.add_message(ctx.case_id, "user", text, author_id=user)


def answer_duplicates(ctx: ToolContext, reason: str) -> None:
    from resolver.agent.tools_case import strong_matches
    for match in strong_matches(ctx.case_id):
        tool(ctx, "dismiss_duplicate", original_case_id=match["case_id"], reason=reason)


def reply(ctx: ToolContext, text: str) -> None:
    db.add_message(ctx.case_id, "agent", f"{text}\n\n_(Test fixture written by the e2e seed, not by a model.)_",
                   meta={"scripted": "test_fixture"})


# 1. Bug with a tested, verified fix and a repair request (pull request) waiting for an engineer ------------------
c1 = case("riya", "The collection dashboard total for 2026-12-09 does not match the finance ledger.")
tool(c1, "set_classification", category="bug", confidence=0.9,
     rationale="The dashboard counts BOUNCED payments and groups by UTC day; POL-FIN-METRICS requires SUCCESS only "
               "and the IST business day.")
tool(c1, "update_case_record", summary="Dashboard total differs from the finance ledger for 2026-12-09.",
     facts=[{"key": "affected_date", "value": "2026-12-09", "source": "riya"},
            {"key": "ledger_total", "value": "317400.00", "source": "database"}], priority="high")
fix = [
    {"path": "collections_app/dashboard.py",
     "find": "WHERE date(p.paid_at) = ? AND p.status != 'REVERSED'{portfolio_filter}\n        \"\"\",\n        params,\n    ).fetchone()",
     "replace": "WHERE date(p.paid_at, '+5 hours', '+30 minutes') = ? AND p.status = 'SUCCESS'{portfolio_filter}\n        \"\"\",\n        params,\n    ).fetchone()"},
    {"path": "collections_app/dashboard.py",
     "find": "WHERE date(p.paid_at) = ? AND p.status != 'REVERSED'{portfolio_filter}\n        GROUP BY",
     "replace": "WHERE date(p.paid_at, '+5 hours', '+30 minutes') = ? AND p.status = 'SUCCESS'{portfolio_filter}\n        GROUP BY"},
]
regression_test = {"path": "tests/test_dashboard_regression.py", "content": (
    "from collections_app.dashboard import collection_summary\n\n"
    "def test_bounced_excluded_and_ist_business_day(conn):\n"
    "    conn.executemany('INSERT INTO payments VALUES (?,?,?,?,?,?)', [\n"
    "        ('P1', 'L-1', 1000, '2026-12-01T06:00:00Z', 'SUCCESS', 'UPI'),\n"
    "        ('P2', 'L-1', 900, '2026-12-01T07:00:00Z', 'BOUNCED', 'NACH'),\n"
    "        ('P3', 'L-1', 500, '2026-11-30T20:00:00Z', 'SUCCESS', 'NACH'),\n"
    "    ])\n"
    "    assert collection_summary(conn, '2026-12-01')['total_collected'] == 1500\n")}
import json  # noqa: E402

tool(c1, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})   # reproduce on production
attempt = json.loads(tool(c1, "propose_fix", hypothesis="Count SUCCESS payments by IST business day.",
                          root_cause="UTC day grouping and a status filter that keeps BOUNCED payments.",
                          edits=fix, new_files=[regression_test]))["attempt_id"]
tests = json.loads(tool(c1, "run_tests", attempt_id=attempt))
if tests["status"] != "passed" or tests["regression_test"]["status"] != "proven":
    raise SystemExit(f"seed.py: the fixture fix should pass the sample service's tests: {tests}")
verified = json.loads(tool(c1, "verify_fix", attempt_id=attempt, path="/dashboard/summary",
                           params={"date": "2026-12-09"}))
if verified["status"] != "passed":
    raise SystemExit(f"seed.py: the fixture fix should pass outcome verification: {verified}")
tool(c1, "open_pull_request", attempt_id=attempt, title="Count SUCCESS payments by IST business day",
     description="Root cause: UTC grouping and BOUNCED payments counted. Change: IST day, SUCCESS only.")
reply(c1, "I found two causes and opened **PR-1** for engineer review. Nothing is deployed until it is merged.")

# 2. Feature request with a PRD waiting for product sign-off ----------------------------------------------------
c2 = case("arjun", "We need AI-drafted call summaries so agents spend less time on wrap-up notes.")
tool(c2, "set_classification", category="new_feature", confidence=0.85, rationale="No summary capability exists today.")
tool(c2, "update_prd", change_note="first complete draft", sections={
    "problem_statement": "Agents spend about a quarter of logged-in time writing wrap-up notes.",
    "target_users": "Early and mid bucket calling agents.",
    "goals_and_success_metrics": "Wrap-up time per connected call down 40% (suggested target).",
    "proposed_solution": "Draft a summary when the call ends; the agent edits and confirms it.",
    "acceptance_criteria": "- Draft appears within 5 s of call end\n- Agent can edit before saving",
})
tool(c2, "record_decision", topic="summary_review", statement="Agents always confirm a summary before it is saved",
     status="agreed", source_user="arjun",
     evidence_message_id=says(c2, "arjun", "Yes, I confirm: agents always confirm a summary before it is saved."))
tool(c2, "request_approval", kind="prd", summary="PRD v1 for AI-drafted call summaries, ready for sign-off.")
reply(c2, "The PRD is complete and waiting for Priya's approval.")

# 3. Two stakeholders disagree: an open requirement conflict for the PM ----------------------------------------
c3 = case("arjun", "Show AI-suggested next best actions for every overdue account.")
tool(c3, "set_classification", category="new_feature", confidence=0.8, rationale="New recommendation capability.")
d = json.loads(tool(c3, "record_decision", topic="dpd_scope", statement="Include every DPD bucket",
                    status="agreed", source_user="arjun",
                    evidence_message_id=says(c3, "arjun", "Confirmed: include every DPD bucket.")))
tool(c3, "flag_conflict", decision_id=d["decision_id"], proposed_statement="Exclude 90+ DPD accounts (legal recovery owns them)",
     raised_by="neha", rationale="Finance says 90+ DPD accounts belong to legal recovery.")
reply(c3, "Neha's input conflicts with the agreed scope, so I asked Priya to decide (CF-1).")

# 4. Intentional compliance rule, explained and resolved ------------------------------------------------------
c4 = case("riya", "Calls are blocked after 7 PM. Please fix the dialer.")
tool(c4, "set_classification", category="config_or_operational", confidence=0.95,
     rationale="POL-COMP-7 blocks recovery calls outside 08:00-19:00 on purpose.")
tool(c4, "set_status", status="awaiting_validation", reason="explained: working as designed",
     resolution="Calls after 19:00 are blocked by compliance policy POL-COMP-7; this is intended.")
reply(c4, "This is the compliance rule POL-COMP-7 working as designed, so nothing was changed.")
workflow.confirm_resolution(U["riya"], c4.case_id, "Understood, thanks.", wake=False)

# 5. Work for the ticket board -----------------------------------------------------------------------------------
c5 = case("neha", "The WhatsApp reminder template still shows last quarter's helpline number.")
tool(c5, "set_classification", category="config_or_operational", confidence=0.9, rationale="Template content, not code.")
tool(c5, "create_tickets", kind="config_change", tickets=[
    {"title": "Update the helpline number in the WhatsApp reminder template",
     "description": "Replace the old number in template v3.", "acceptance_criteria": ["New number shown", "Sent test OK"],
     "assignee_role": "engineer"},
    {"title": "Notify agents about the new helpline number", "description": "Short note in the agent workspace.",
     "acceptance_criteria": ["Note published"], "assignee_role": "pm"},
])
reply(c5, "I created two tickets: one configuration change for engineering and one note for the agents.")

# 6. An incomplete fix: tests pass, the outcome does not, so the repair request is blocked ------------------------
c6 = case("neha", "Dashboard collections for 2026-12-05 are higher than the ledger.")
tool(c6, "set_classification", category="bug", confidence=0.85, rationale="Dashboard total above the finance ledger.")
tool(c6, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-05"})
answer_duplicates(c6, "Another day, and the difference goes in the other direction.")
partial = json.loads(tool(c6, "propose_fix", hypothesis="BOUNCED payments are counted.", root_cause="Status filter keeps BOUNCED.",
                          edits=[{"path": "collections_app/dashboard.py", "find": "p.status != 'REVERSED'",
                                  "replace": "p.status = 'SUCCESS'", "count": 2}],
                          new_files=[{"path": "tests/test_bounced_regression.py", "content": (
                              "from collections_app.dashboard import collection_summary\n\n"
                              "def test_bounced_not_collected(conn):\n"
                              "    conn.executemany('INSERT INTO payments VALUES (?,?,?,?,?,?)', [\n"
                              "        ('P1', 'L-1', 1000, '2026-12-01T06:00:00Z', 'SUCCESS', 'UPI'),\n"
                              "        ('P2', 'L-1', 900, '2026-12-01T07:00:00Z', 'BOUNCED', 'NACH')])\n"
                              "    assert collection_summary(conn, '2026-12-01')['total_collected'] == 1000\n")}]))["attempt_id"]
tool(c6, "run_tests", attempt_id=partial)
if json.loads(tool(c6, "verify_fix", attempt_id=partial, path="/dashboard/summary", params={"date": "2026-12-05"}))["status"] != "failed":
    raise SystemExit("seed.py: the partial fix should fail outcome verification")
reply(c6, "My fix passes its tests, but the outcome check still finds differences, so no pull request was opened.")

# 7. An answer delivered and waiting for the requester's confirmation ---------------------------------------------
c7 = case("riya", "Customers are not receiving WhatsApp reminders.")
tool(c7, "set_classification", category="config_or_operational", confidence=0.9, rationale="Template 132001 rejected.")
# somebody did the work: without that record the agent may not say that the reminders are sent again
done = json.loads(tool(c7, "create_tickets", kind="config_change", tickets=[
    {"title": "Submit the reminder template to the provider again", "description": "The provider rejected it.",
     "acceptance_criteria": ["Approved by the provider"], "assignee_role": "engineer"}]))["ticket_ids"][0]
workflow.update_ticket(U["dev"], done, "done", wake=False)
tool(c7, "set_status", status="awaiting_validation", reason="answer delivered",
     resolution="The reminder template was re-approved by the provider; reminders send again.")
reply(c7, "The template was re-approved and reminders are sending again. Could you confirm it works for you?")

# 8. Access to payment data: only Finance may allow it, and sees the exact change ---------------------------------
c8 = case("arjun", "Collections ops executives need the report download button.")
tool(c8, "set_classification", category="config_or_operational", confidence=0.9, rationale="The export is limited by a setting.")
tool(c8, "request_approval", kind="data_access", summary="Let collections ops executives download reports.",
     changes=[{"setting": "reports.export_allowed_roles", "proposed_value": '["manager", "admin", "ops_executive"]'}],
     scope="Collections ops executives only", reason="They prepare the weekly recovery review.",
     impact="They can download customer payment data; every download is logged.")
reply(c8, "Downloads are limited on purpose because the reports contain payment data. I asked Finance, who own that data.")

# 9. A stakeholder who was not sure: recorded as a proposal, waiting for their own confirmation ----------------------
c9 = case("arjun", "Send customers a reminder two days before a promised payment is due.")
tool(c9, "set_classification", category="new_feature", confidence=0.8, rationale="No reminder before a promise exists.")
pending = json.loads(tool(c9, "record_decision", topic="channels", statement="Send reminders by WhatsApp and SMS", status="agreed",
                          source_user="arjun", evidence_message_id=says(c9, "arjun", "Maybe WhatsApp and SMS? I am not sure yet.")))
if pending["status"] != "proposed":
    raise SystemExit("seed.py: an uncertain answer must stay a proposal")
reply(c9, "I noted WhatsApp and SMS as a proposal. Could you confirm or reject it?")

# 10. Three attempts whose own test never ran: escalated, with a diagnostic for the engineer --------------------------
c10 = case("neha", "The month-end collections number on the dashboard is off compared with our books.")
tool(c10, "set_classification", category="bug", confidence=0.85, rationale="Dashboard differs from the finance ledger.")
tool(c10, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"})
answer_duplicates(c10, "The other report is about one day; this one is about the whole month.")
execute(c10, "propose_fix", {"hypothesis": "h", "root_cause": "r", "edits": fix,
                             "new_files": [{"path": "tests/test_dashboard.py", "content": "def test_x():\n    assert True\n"}]})  # refused
broken = {"path": "tests/test_month_end.py", "content": regression_test["content"].split("\n", 2)[2]}   # without its import
for n in range(3):
    aid = json.loads(tool(c10, "propose_fix", hypothesis="Count SUCCESS payments by IST business day.",
                          root_cause="UTC day grouping and a status filter that keeps BOUNCED payments.",
                          edits=fix, new_files=[broken]))["attempt_id"]
    if json.loads(tool(c10, "run_tests", attempt_id=aid))["status"] == "passed":
        raise SystemExit("seed.py: the broken test should not pass")
    if n == 0:
        tool(c10, "correct_test", attempt_id=aid, path=broken["path"], content="# still without the import\n" + broken["content"])
        tool(c10, "run_tests", attempt_id=aid)
from resolver.agent import tools_fix  # noqa: E402

tools_fix.settle(c10.case_id, "e2e-seed")
if db.get_case(c10.case_id)["status"] != "escalated":
    raise SystemExit("seed.py: a case without attempts left must be escalated")
reply(c10, "I could not finish a repair that passes every check, so nothing was changed. Engineering has the case and my findings.")

# 11. Merged, but the live service still shows the old numbers: the live check found it ------------------------------------
from resolver import sandbox  # noqa: E402

c11 = case("riya", "The daily collections report shows less money than the bank statement for 2026-12-08.")
tool(c11, "set_classification", category="bug", confidence=0.9, rationale="Dashboard total below the finance ledger.")
tool(c11, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-08"})
answer_duplicates(c11, "Another day, reported from another source.")
aid = json.loads(tool(c11, "propose_fix", hypothesis="Count SUCCESS payments by IST business day.",
                      root_cause="UTC day grouping and a status filter that keeps BOUNCED payments.",
                      edits=fix, new_files=[regression_test]))["attempt_id"]
tool(c11, "run_tests", attempt_id=aid)
tool(c11, "verify_fix", attempt_id=aid, path="/dashboard/summary", params={"date": "2026-12-08"})
tool(c11, "open_pull_request", attempt_id=aid, title="Daily report: count SUCCESS payments by IST business day", description="Same rule as the ledger.")
ap = db.q1("SELECT id FROM approvals WHERE case_id=? AND kind='pr_merge'", (c11.case_id,))["id"]
copy, sandbox.merge_to_prod = sandbox.merge_to_prod, lambda *a: None   # a deployment that reports success but changes nothing
state = workflow.decide_approval(U["dev"], ap, "approved", "Looks right.", wake=False)["case_status"]
sandbox.merge_to_prod = copy
if state != "deployed":
    raise SystemExit(f"seed.py: a repair that is not live must fail its live check, not reach {state}")

# 12. Looks like case 5, and the agent names a difference that nobody described: staff have to compare the two ----------------
c12 = case("riya", "The template still shows last quarter's helpline number.")
answer_duplicates(c12, "This one is about the wrong language in the SMS template.")
reply(c12, "An open report looks like the same problem. What exactly is wrong in the reminder you saw?")
from resolver import duplicates  # noqa: E402

if [r["standing"] for r in duplicates.answers(c12.case_id).values()] != ["pending"]:
    raise SystemExit("seed.py: a difference that nobody described must wait for a confirmation")

# 13. A registered administrator, so accounts and demo personas coexist as on a real installation (synthetic details) ----
from resolver import accounts  # noqa: E402

accounts.register("Mira Shah", "ops.admin@example.test", "e2e-admin-password", title="Platform owner")
accounts.make_admin("ops.admin@example.test")

print(f"seeded {db.q1('SELECT COUNT(*) AS n FROM cases')['n']} cases into {data_dir}")
