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


def reply(ctx: ToolContext, text: str) -> None:
    db.add_message(ctx.case_id, "agent", f"{text}\n\n_(Test fixture written by the e2e seed, not by a model.)_")


# 1. Bug with a tested fix and a pull request waiting for an engineer -------------------------------------------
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
import json  # noqa: E402

attempt = json.loads(tool(c1, "propose_fix", hypothesis="Count SUCCESS payments by IST business day.",
                          root_cause="UTC day grouping and a status filter that keeps BOUNCED payments.",
                          edits=fix))["attempt_id"]
tests = json.loads(tool(c1, "run_tests", attempt_id=attempt))
if tests["status"] != "passed":
    raise SystemExit(f"seed.py: the fixture fix should pass the sample service's tests: {tests}")
preview = json.loads(tool(c1, "call_service_api", path="/dashboard/summary", params={"date": "2026-12-09"},
                          attempt_id=attempt))
tool(c1, "open_pull_request", attempt_id=attempt, title="Count SUCCESS payments by IST business day",
     description="Root cause: UTC grouping and BOUNCED payments counted. Change: IST day, SUCCESS only. Tests pass.",
     verification=f"GET /dashboard/summary?date=2026-12-09 on this attempt: {preview['body']['total_collected']}; "
                  f"finance ledger for 2026-12-09: 317400.00")
reply(c1, "I found two causes and opened **PR-1** for engineer review. Nothing is deployed until it is merged.")

# 2. Feature request with a PRD waiting for product sign-off ----------------------------------------------------
c2 = case("arjun", "We need AI-drafted call summaries so agents spend less time on wrap-up notes.")
tool(c2, "set_classification", category="new_feature", confidence=0.85, rationale="No summary capability exists today.")
tool(c2, "update_prd", change_note="first complete draft", sections={
    "problem_statement": "Agents spend about a quarter of logged-in time writing wrap-up notes.",
    "target_users": "Early and mid bucket calling agents.",
    "goals_and_success_metrics": "Wrap-up time per connected call down 40% from a 130 s baseline.",
    "proposed_solution": "Draft a summary when the call ends; the agent edits and confirms it.",
    "acceptance_criteria": "- Draft appears within 5 s of call end\n- Agent can edit before saving",
})
tool(c2, "record_decision", topic="summary_review", statement="Agents always confirm a summary before it is saved",
     status="agreed", source_user="arjun")
tool(c2, "request_approval", kind="prd", summary="PRD v1 for AI-drafted call summaries, ready for sign-off.")
reply(c2, "The PRD is complete and waiting for Priya's approval.")

# 3. Two stakeholders disagree: an open requirement conflict for the PM ----------------------------------------
c3 = case("arjun", "Show AI-suggested next best actions for every overdue account.")
tool(c3, "set_classification", category="new_feature", confidence=0.8, rationale="New recommendation capability.")
d = json.loads(tool(c3, "record_decision", topic="dpd_scope", statement="Include every DPD bucket",
                    status="agreed", source_user="arjun"))
tool(c3, "flag_conflict", decision_id=d["decision_id"], proposed_statement="Exclude 90+ DPD accounts (legal recovery owns them)",
     raised_by="neha", rationale="Finance says 90+ DPD accounts belong to legal recovery.")
reply(c3, "Neha's input conflicts with the agreed scope, so I asked Priya to decide (CF-1).")

# 4. Intentional compliance rule, explained and resolved ------------------------------------------------------
c4 = case("riya", "Calls are blocked after 7 PM. Please fix the dialer.")
tool(c4, "set_classification", category="config_or_operational", confidence=0.95,
     rationale="POL-COMP-7 blocks recovery calls outside 08:00-19:00 on purpose.")
tool(c4, "set_status", status="resolved", reason="working as designed",
     resolution="Calls after 19:00 are blocked by compliance policy POL-COMP-7; this is intended.")
reply(c4, "This is the compliance rule POL-COMP-7 working as designed, so nothing was changed.")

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

print(f"seeded {db.q1('SELECT COUNT(*) AS n FROM cases')['n']} cases into {data_dir}")
