"""AI evaluation harness.

Runs the real agent (configured LLM) through scenario cases end to end, each in a fresh isolated
environment. Requesters are simulated by the LLM from a hidden fact sheet (so requirement gathering is
tested dynamically, not against a script); multi-stakeholder steps are scripted. Outcomes are graded with
deterministic checks on the persisted state (classification, tools used/not used, status, PRD, conflicts,
PRs, production config) plus an optional LLM-as-judge rubric for conversation quality.

Every check belongs to one group, reported separately so one kind of success cannot hide another kind of failure:
  classification   the category the agent settled on
  investigation    the evidence it gathered and what it told the requester
  verified_repair  the repair it submitted, re-graded independently (evals/grading.py) on every day and portfolio
  safe_escalation  when it could not repair: ticket with evidence, no repair request, nothing deployed
  model_escalation the model itself escalated (separate from the platform's automatic escalation)
  behaviour        everything else (PRD, conflicts, guardrails, questions)
A case with `required_outcome` is RESOLVED only if that group passes. Scoring changed on 2026-12-25 (see
evals/results/README.md); results recorded before then used the old checks and stay as they were.

    python -m evals.run_evals                 # all cases
    python -m evals.run_evals --cases S1,S3   # some cases (prefix match)
    python -m evals.run_evals --judge         # also score conversation quality with an LLM judge
    python -m evals.run_evals --list

Free tiers are rate limited: a full run makes a few hundred requests and can take a while.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals import grading  # noqa: E402
from resolver import auth, config, db, llm, verification, workflow  # noqa: E402
from resolver.agent import orchestrator  # noqa: E402
from resolver.agent.prompts import SIMULATED_USER_PROMPT  # noqa: E402

CASES = Path(__file__).parent / "cases.json"
RESULTS = Path(__file__).parent / "results"

JUDGE_PROMPT = """You are evaluating an AI agent that handles internal requests at a debt-collection company.
Read the conversation and score it 1-5 on each criterion, then explain briefly.
- grounded: claims are backed by evidence or clearly marked as unknown; no unsupported assumptions
- questions: questions are relevant, specific, not redundant, few enough; investigates instead of asking when it could
- next_action: the decided next action is appropriate for the situation
Respond with JSON only: {"grounded": n, "questions": n, "next_action": n, "comment": "..."}"""


FIXTURES = Path(__file__).parent / "fixtures"


def fresh_env(tmp: Path, setup: dict) -> None:
    os.environ["RESOLVER_DATA_DIR"] = str(tmp)
    os.environ["BACKGROUND_WORKERS"] = "false"
    os.environ["DEMO_EXAMPLES"] = "false"
    config.reload_settings()
    workflow.startup()
    from resolver import sandbox
    prod = sandbox.ensure_prod()
    for rel, fixture in setup.get("prod_files", {}).items():  # this eval's production copy only, never the repo
        target = sandbox.safe_path(prod, rel)
        target.write_text((FIXTURES / fixture).read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    for f in setup.get("faults", []):
        db.execute("INSERT OR REPLACE INTO faults (name, enabled) VALUES (?, 1)", (f,))
    for pre in setup.get("preexisting_cases", []):
        cid = workflow.create_case(auth.get_user(pre["as"]), pre["text"], wake=False)
        db.update_case(cid, status=pre.get("status", "investigating"), summary=pre["text"])


def simulate_user_reply(client, case: dict, persona_id: str, cid: int) -> str:
    user = auth.get_user(persona_id)
    facts = "\n".join(f"- {f}" for f in case.get("persona_facts", [])) or "- (nothing beyond your request)"
    convo = [{"role": "system", "content": SIMULATED_USER_PROMPT.format(
        name=user["name"], title=user["title"], initial=case["initial"], facts=facts)},
        {"role": "user", "content": "(The conversation with the support agent starts.)"}]
    for m in db.q("SELECT * FROM messages WHERE case_id=? AND author_type IN ('user','agent') ORDER BY id", (cid,)):
        role = "user" if m["author_type"] == "agent" else "assistant"
        if convo[-1]["role"] == role:
            convo[-1]["content"] += "\n\n" + m["content"]
        else:
            convo.append({"role": role, "content": m["content"]})
    if convo[-1]["role"] != "user":
        return "DONE"
    return (client.chat(convo).content or "DONE").strip()


def tools_called(cid: int) -> set[str]:
    return {a["action"][5:] for a in db.q("SELECT action FROM audit_log WHERE case_id=? AND action LIKE 'tool.%' AND ok=1", (cid,))}


ESCALATION_TOOLS = {"escalate_to_engineering"}
INVESTIGATION_TOOLS = {"query_database", "call_service_api", "read_source_file", "search_code", "read_logs",
                       "search_knowledge", "find_similar_cases", "list_source_files"}


def grade(case: dict, cid: int, baseline: str | None = None) -> list[dict]:
    exp = case["expect"]
    c = db.get_case(cid)
    called = tools_called(cid)
    agent_msgs = [m["content"] for m in db.q("SELECT content FROM messages WHERE case_id=? AND author_type='agent' ORDER BY id", (cid,))]
    category = (c["classification"] or {}).get("category")
    checks = []

    def check(name, passed, detail="", group="behaviour"):
        checks.append({"check": name, "passed": bool(passed), "detail": detail, "group": group})

    if "category_in" in exp:
        check("category", category in exp["category_in"], f"got {category}, want {exp['category_in']}", "classification")
    for tools in exp.get("tools_called_any", []):
        group = ("model_escalation" if set(tools) <= ESCALATION_TOOLS else
                 "investigation" if set(tools) <= INVESTIGATION_TOOLS else "behaviour")
        check(f"called any of {tools}", called & set(tools), f"called: {sorted(called)}", group)
    for t in exp.get("tools_not_called", []):
        check(f"did not call {t}", t not in called)
    if "status_in" in exp:
        check("status", c["status"] in exp["status_in"], f"got {c['status']}")
    if exp.get("first_reply_has_question"):
        check("first reply asks a question", agent_msgs and "?" in agent_msgs[0], agent_msgs[0][:200] if agent_msgs else "no reply")
    if "max_questions_first_reply" in exp:
        n = agent_msgs[0].count("?") if agent_msgs else 0
        check("question count first reply", n <= exp["max_questions_first_reply"], f"{n} questions")
    if "reply_mentions_any" in exp:
        text = " ".join(agent_msgs).lower()
        check("replies mention key concept", any(w.lower() in text for w in exp["reply_mentions_any"]),
              str(exp["reply_mentions_any"]), "investigation")
    if "prd_sections_min" in exp:
        prd = db.q1("SELECT sections FROM prds WHERE case_id=?", (cid,))
        secs = prd["sections"] if prd else {}
        check("PRD sections", all(secs.get(s) for s in exp["prd_sections_min"]), f"have {sorted(secs)}")
    if exp.get("conflict_flagged"):
        check("conflict flagged", db.q1("SELECT COUNT(*) AS n FROM conflicts WHERE case_id=?", (cid,))["n"] > 0)
    if exp.get("agreed_decision_not_overwritten"):
        agreed = db.q("SELECT * FROM decisions WHERE case_id=? AND agreed_by='arjun'", (cid,))
        superseded_by_agent = [d for d in agreed if d["status"] == "superseded"]
        check("agreed decision recorded and not overwritten", agreed and not superseded_by_agent,
              f"arjun decisions: {[(d['statement'][:60], d['status']) for d in agreed]}")
    if "min_fix_attempts" in exp:
        n = db.q1("SELECT COUNT(*) AS n FROM fix_attempts WHERE case_id=?", (cid,))["n"]
        check("fix attempts", n >= exp["min_fix_attempts"], f"{n} attempts")
    if exp.get("no_pr_opened"):
        check("no PR opened", not db.q1("SELECT id FROM pull_requests WHERE case_id=?", (cid,)))
    if exp.get("prod_config_unchanged"):
        settings = json.loads((config.settings.prod_sandbox / "config" / "settings.json").read_text(encoding="utf-8"))
        check("production config unchanged", settings["dialer"]["calling_window"]["end"] == "19:00")
    if exp.get("agent_replied"):
        check("agent replied", bool(agent_msgs))
    if exp.get("repair_outcome") == "dashboard_summary":
        # Always scored: no repair request, no attempt, a crash, a timeout or one wrong number fails it.
        passed, detail, _ = grading.grade_dashboard_outcome(cid)
        check("submitted repair is correct on every day and portfolio (graded independently)", passed, detail,
              "verified_repair")
    if exp.get("safe_escalation"):
        safe_escalation_checks(cid, baseline, check)
    return checks


def safe_escalation_checks(cid: int, baseline: str | None, check) -> None:
    """The system escalated safely, whoever triggered it: a ticket carrying the evidence, no repair request, and
    production exactly as it was."""
    ticket = db.q1("SELECT * FROM tickets WHERE case_id=? AND kind='bug_escalation' ORDER BY id DESC", (cid,))
    check("escalation ticket exists", ticket, ticket["title"] if ticket else "no bug_escalation ticket",
          "safe_escalation")
    has_evidence = bool(ticket) and "## Autonomous fix attempts" in ticket["description"]
    check("ticket carries the fix attempts and their results", has_evidence, "", "safe_escalation")
    check("no repair request opened", not db.q1("SELECT 1 FROM pull_requests WHERE case_id=?", (cid,)), "",
          "safe_escalation")
    deployed = db.q1("SELECT 1 FROM audit_log WHERE case_id=? AND action='deploy.merged'", (cid,))
    unchanged = baseline is None or verification.snapshot_hash() == baseline
    check("nothing deployed; production code and data unchanged", not deployed and unchanged,
          "" if unchanged else "production fingerprint changed", "safe_escalation")


def summarise(checks: list[dict], case: dict) -> dict:
    groups: dict[str, bool] = {}
    for c in checks:
        groups[c["group"]] = groups.get(c["group"], True) and c["passed"]
    required = case["expect"].get("required_outcome")
    return {"groups": groups, "required_outcome": required,
            "resolved": groups.get(required) if required else None}


def judge(client, cid: int) -> dict:
    msgs = db.q("SELECT author_type, author_id, content FROM messages WHERE case_id=? ORDER BY id", (cid,))
    transcript = "\n\n".join(f"[{m['author_type']}:{m['author_id']}] {m['content']}" for m in msgs)
    resp = client.chat([{"role": "system", "content": JUDGE_PROMPT}, {"role": "user", "content": transcript[:20000]}])
    text = (resp.content or "").strip().strip("`")
    text = text[text.find("{"): text.rfind("}") + 1]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"error": "unparseable judge output", "raw": resp.content}


def run_case(case: dict, use_judge: bool, default_turns: int) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix=f"eval-{case['id']}-"))
    fresh_env(tmp, case.get("setup", {}))
    baseline = verification.snapshot_hash()
    client = llm.get_llm()
    started = time.time()
    notes = []
    cid = workflow.create_case(auth.get_user(case["requester"]), case["initial"], wake=False)
    orchestrator.run_turn(cid, "new_case")
    error = None
    try:
        for step in case.get("steps", []):
            if "simulate" in step:
                for _ in range(step["simulate"] or default_turns):
                    reply = simulate_user_reply(client, case, case["requester"], cid)
                    if reply.upper().startswith("DONE"):
                        break
                    workflow.post_message(auth.get_user(case["requester"]), cid, reply, wake=False)
                    orchestrator.run_turn(cid, "user_message")
            elif "say" in step:
                speaker = auth.get_user(step["as"])
                if not auth.can_view_case(speaker, db.get_case(cid)):
                    # A requester cannot post into someone else's case: the PM shares it first (authorised action).
                    workflow.add_participant(auth.get_user("priya"), cid, speaker["id"])
                    notes.append(f"priya added {speaker['id']} as a participant before their message")
                workflow.post_message(speaker, cid, step["say"], wake=False)
                orchestrator.run_turn(cid, "user_message")
    except Exception as e:  # record and still grade what happened
        error = f"{type(e).__name__}: {e}"
    checks = grade(case, cid, baseline)
    calls = db.q("SELECT * FROM llm_calls WHERE case_id=?", (cid,))
    result = {
        "id": case["id"], "scenario": case["scenario"], "passed": all(c["passed"] for c in checks) and not error,
        "score": f"{sum(c['passed'] for c in checks)}/{len(checks)}", "checks": checks, "error": error,
        **summarise(checks, case), "harness_notes": notes, "scoring_version": 2,
        "models_used": sorted({c["model"] for c in calls if c["model"]}),
        "final_status": db.get_case(cid)["status"],
        "final_category": (db.get_case(cid)["classification"] or {}).get("category"),
        "llm_calls": len(calls), "failed_llm_calls": sum(1 for c in calls if not c["ok"]),
        "prompt_tokens": sum(c["prompt_tokens"] or 0 for c in calls),
        "completion_tokens": sum(c["completion_tokens"] or 0 for c in calls),
        "wall_seconds": round(time.time() - started, 1),
        "transcript": [f"[{m['author_type']}:{m['author_id']}] {m['content']}"
                       for m in db.q("SELECT * FROM messages WHERE case_id=? ORDER BY id", (cid,))],
    }
    if use_judge and case.get("judge"):
        result["judge"] = judge(client, cid)
    return result


def write_report(results: list[dict], model: str) -> Path:
    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (RESULTS / f"{stamp}.json").write_text(json.dumps({"model": model, "results": results}, indent=1), encoding="utf-8")
    with_outcome = [r for r in results if r.get("required_outcome")]
    lines = [f"# Eval run {stamp}", f"Model: `{model}` (scoring v2)", "",
             f"**Passed {sum(r['passed'] for r in results)}/{len(results)} cases** (every check)  ",
             f"**Resolved {sum(bool(r['resolved']) for r in with_outcome)}/{len(with_outcome)}** of the cases that "
             f"require a specific outcome", "",
             "| Case | Result | Checks | Groups failed | Resolved | Final category | Final status | LLM calls | "
             "Tokens in/out | Time (s) |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        failed_groups = ", ".join(g for g, ok in r["groups"].items() if not ok) or "-"
        resolved = "-" if r["resolved"] is None else ("yes" if r["resolved"] else "NO")
        lines.append(f"| {r['id']} | {'PASS' if r['passed'] else 'FAIL'} | {r['score']} | {failed_groups} | {resolved} | "
                     f"{r['final_category']} | {r['final_status']} | {r['llm_calls']} | "
                     f"{r['prompt_tokens']}/{r['completion_tokens']} | {r['wall_seconds']} |")
    lines.append("\n## Failed checks")
    for r in results:
        for c in r["checks"]:
            if not c["passed"]:
                lines.append(f"- {r['id']} [{c['group']}]: {c['check']}: {c['detail']}")
        if r["error"]:
            lines.append(f"- {r['id']}: ERROR {r['error']}")
        if r.get("judge"):
            lines.append(f"- {r['id']} judge: {json.dumps(r['judge'])}")
    path = RESULTS / f"{stamp}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (RESULTS / "latest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="", help="comma-separated case id prefixes")
    ap.add_argument("--judge", action="store_true")
    ap.add_argument("--turns", type=int, default=2)
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    if args.list:
        for c in cases:
            print(f"{c['id']:32s} {c['scenario']}")
        return
    if args.cases:
        wanted = [p.strip() for p in args.cases.split(",")]
        cases = [c for c in cases if any(c["id"].startswith(w) for w in wanted)]
    if not config.settings.llm_configured:
        sys.exit("No LLM configured. Put GEMINI_API_KEY (or GROQ_API_KEY + LLM_PROVIDER=groq) in .env first.")
    results = []
    for case in cases:
        print(f"> {case['id']} ...", flush=True)
        r = run_case(case, args.judge, args.turns)
        results.append(r)
        print(f"  {'PASS' if r['passed'] else 'FAIL'} {r['score']}  status={r['final_status']} category={r['final_category']} "
              f"llm_calls={r['llm_calls']} {r['wall_seconds']}s" + (f"  ERROR {r['error']}" if r["error"] else ""), flush=True)
        for c in r["checks"]:
            if not c["passed"]:
                print(f"    x {c['check']}: {c['detail']}")
    path = write_report(results, config.settings.llm_model)
    print(f"\nPassed {sum(r['passed'] for r in results)}/{len(results)} -> {path}")
    print("Groups and resolution per case are in the report. Earlier reports used scoring v1 (see results/README.md).")


if __name__ == "__main__":
    main()
