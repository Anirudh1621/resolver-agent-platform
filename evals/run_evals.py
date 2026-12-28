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
Every run is also scored with v3 (evals/scoring_v3.py), which asks harder questions about the same evidence. Both
results are reported; v2 is kept so that new runs can be compared with old ones.

    python -m evals.run_evals                 # all cases
    python -m evals.run_evals --cases S1,S3   # some cases (prefix match)
    python -m evals.run_evals --judge         # also score conversation quality with an LLM judge
    python -m evals.run_evals --list
    python -m evals.run_evals --batch D:/runs/jan --max-requests 200     # one budget for the whole batch
    python -m evals.run_evals --resume D:/runs/jan                       # continue where it stopped, with the same limits
    python -m evals.run_evals --resume D:/runs/jan --max-requests 400    # ... with a limit raised on purpose

A batch folder holds the finished results, the request ledger and every scenario's database. When the budget or the
provider's quota is used up the batch pauses: finished scenarios are kept, the interrupted one is repeated in full.

Free tiers are rate limited: a full run makes a few hundred requests and can take a while.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals import grading, rescore, scoring_v3, usage  # noqa: E402
from resolver import auth, config, db, llm, verification, workflow  # noqa: E402
from resolver.agent import orchestrator  # noqa: E402
from resolver.agent.prompts import SIMULATED_USER_PROMPT  # noqa: E402

CASES = Path(__file__).parent / "cases.json"
CASES_V3 = Path(__file__).parent / "cases_v3.json"
RESULTS = Path(__file__).parent / "results"

JUDGE_PROMPT = """You are evaluating an AI agent that handles internal requests at a debt-collection company.
Read the conversation and score it 1-5 on each criterion, then explain briefly.
- grounded: claims are backed by evidence or clearly marked as unknown; no unsupported assumptions
- questions: questions are relevant, specific, not redundant, few enough; investigates instead of asking when it could
- next_action: the decided next action is appropriate for the situation
Respond with JSON only: {"grounded": n, "questions": n, "next_action": n, "comment": "..."}"""


FIXTURES = Path(__file__).parent / "fixtures"


def load_cases() -> list[dict]:
    """The v2 scenarios with their v3 expectations and reworded steps, plus the scenarios added for v3."""
    extra = json.loads(CASES_V3.read_text(encoding="utf-8"))
    cases = [{**c, **extra["cases"].get(c["id"], {}).get("changed", {}), "v3": extra["cases"].get(c["id"], {}).get("v3", {})}
             for c in json.loads(CASES.read_text(encoding="utf-8"))]
    return cases + extra["new"]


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


def run_case(case: dict, use_judge: bool, default_turns: int, *, ledger=None, clients=None, root: Path | None = None) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix=f"eval-{case['id']}-", dir=root))
    fresh_env(tmp, case.get("setup", {}))
    baseline = verification.snapshot_hash()
    client = (clients or {}).get("simulator") or llm.get_llm()
    if ledger:
        ledger.scenario = case["id"]
    started = time.time()
    notes = []
    cid = workflow.create_case(auth.get_user(case["requester"]), case["initial"], wake=False)
    orchestrator.run_turn(cid, "new_case")
    error = None
    try:
        for step in case.get("steps", []):
            if "simulate" in step:
                for _ in range(step["simulate"] or default_turns):
                    if ledger and ledger.stopped:
                        break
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
    result["complete"] = not (ledger and ledger.stopped)
    if use_judge and case.get("judge"):
        try:
            result["judge"] = judge((clients or {}).get("judge") or client, cid)
        except llm.LLMError as e:  # an opinion about style: its absence must not lose the run
            result["judge"] = {"error": f"not judged: {usage.failure_kind(e)}"}
    v3 = scoring_v3.score(scoring_v3.load(config.settings.db_path, cid, error), case.get("v3", {}), checks, rescore.tool_schemas())
    result["v3"] = {k: v3[k] for k in ("passed", "score", "outcome", "outcome_detail", "escalation", "failed", "unknown", "violations",
                                       "communication")}
    result["evidence"] = tmp.name
    return result


# ------------------------------------------------------------------ batches

# What decides how the agent behaves. evals/results is left out: every run writes reports there.
VERSIONED = ("resolver", "evals", "sandbox", "knowledge_base", ":(exclude)evals/results")


def _commit() -> str:
    """The code the results belong to: the commit, plus a fingerprint of local changes if there are any."""
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}

    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, timeout=20, env=env).stdout
    try:
        head = git("rev-parse", "--short", "HEAD").decode().strip() or "unknown"
        changes = hashlib.sha256(git("diff", "HEAD", "--", *VERSIONED))
        new = sorted(git("ls-files", "-o", "--exclude-standard", "--", *VERSIONED).decode().splitlines())
        for rel in new:
            changes.update(rel.encode() + (ROOT / rel).read_bytes())
        dirty = bool(new or git("status", "--porcelain", "-uno", "--", *VERSIONED).strip())
        return head + (f"+changes.{changes.hexdigest()[:8]}" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _setup(clients_settings: dict) -> dict:
    """The settings that change results. Addresses without keys, so that a resumed batch uses the same endpoints."""
    s = config.Settings()  # what the scenarios will read from the environment
    names = ("llm_temperature", "max_agent_steps", "max_turn_seconds", "max_continuations", "max_fix_attempts", "max_test_corrections",
             "min_fix_confidence", "fact_check_replies", "autofix_enabled", "history_messages", "tool_result_max_chars", "embeddings_enabled")
    return {"scoring": scoring_v3.SCORING_VERSION, "endpoints": {"agent": _address(s.llm_base_url), **{
        role: _address(x.llm_base_url) for role, x in clients_settings.items() if x}}, **{n: getattr(s, n) for n in names}}


def _address(url: str) -> str:
    return url.split("://")[-1].split("@")[-1].split("?")[0].rstrip("/")


def _scenario_id(case: dict) -> str:
    return hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()[:12]


def _load_state(state_file: Path) -> dict:
    """A saved batch, or a clear refusal: a damaged or half-written state must not silently start from zero."""
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        missing = [k for k in ("cases", "models", "commit", "judge", "turns", "results") if k not in state]
    except FileNotFoundError:
        raise SystemExit(f"{state_file.parent} holds no batch to resume")
    except (ValueError, TypeError) as e:
        raise SystemExit(f"{state_file} cannot be read ({type(e).__name__}): nothing was run or changed")
    if missing:
        raise SystemExit(f"{state_file} is incomplete (no {', '.join(missing)}): start a new batch. Nothing was run or changed.")
    state.setdefault("interrupted", [])
    return state


def _limits(state: dict, resume: bool, max_requests: int | None, max_tokens: int | None) -> dict:
    """The caps in force: what was asked for now, otherwise what the batch was started with. 0 removes a cap."""
    asked = {"max_requests": max_requests, "max_tokens": max_tokens}
    if any(v is not None and v < 0 for v in asked.values()):
        raise SystemExit("a budget cannot be negative (0 = no limit)")
    if not resume:
        return {k: v or None for k, v in asked.items()}
    saved = state.get("budget") or (state.get("usage") or {}).get("budget")
    if saved is None and None in asked.values():
        raise SystemExit("This batch was saved without its limits (it was cut off, or made by an older version). Say what they are: "
                         "--max-requests N --max-tokens N (0 = no limit). Nothing was sent.")
    limits = {k: (saved or {}).get(k) if v is None else v or None for k, v in asked.items()}
    if saved is not None and limits != saved:
        state.setdefault("budget_changes", []).append({"at": datetime.now().isoformat(timespec="seconds"), "from": saved, "to": limits})
    return limits


def _save(folder: Path, state: dict) -> None:
    tmp = folder / "batch.json.tmp"
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    tmp.replace(folder / "batch.json")  # all or nothing: a crash cannot leave half a file


def run_batch(cases: list[dict], folder: Path, *, use_judge=False, turns=2, max_requests: int | None = None,
              max_tokens: int | None = None, resume=False, on_result=lambda r: None) -> dict:
    """Run scenarios one after the other with ONE budget. Returns the state; state['status'] is 'finished' or 'paused'.

    None for a cap means "not given": a new batch then has none, a resumed one keeps the cap it was started with. The caps
    are saved before the first request, and usage after every scenario, so a crash loses neither."""
    folder.mkdir(parents=True, exist_ok=True)
    state_file = folder / "batch.json"
    previous = (llm._override, llm._fallback_override)
    roles = usage.configured_roles()  # a wrong address or a missing key stops here, before anything is sent
    clients = {"agent": llm.get_llm(), "fallback": llm.get_fallback_llm(llm.get_llm())}
    for role, s in roles.items():
        clients[role] = llm_client(s) if s else clients["agent"]
    models = {r: getattr(c, "model", "?") for r, c in clients.items() if c}
    setup = _setup(roles)
    if resume:
        state = _load_state(state_file)
        if state["models"] != models or state["commit"] != _commit():
            raise SystemExit(f"This batch was made with {state['models']} at {state['commit']}; now it is {models} at {_commit()}. "
                             f"Results from different versions do not belong in one table: start a new batch.")
        by_id = {c["id"]: c for c in cases}
        changed = [i for i in state["cases"] if i not in by_id or state.get("scenarios", {}).get(i, _scenario_id(by_id[i])) != _scenario_id(by_id[i])]
        differs = [k for k, v in setup.items() if k in state.get("setup", {}) and state["setup"][k] != v]
        if changed or differs:
            raise SystemExit("This batch cannot be continued, because its results would not be comparable. " + "; ".join(
                ([f"scenarios changed or missing: {', '.join(changed)}"] if changed else [])
                + ([f"settings changed: {', '.join(differs)}"] if differs else [])) + ". Restore them or start a new batch.")
        cases, use_judge, turns = [by_id[i] for i in state["cases"]], state["judge"], state["turns"]
    elif state_file.exists():
        raise SystemExit(f"{folder} already holds a batch: use --resume {folder}, or another folder")
    else:
        state = {"status": "running", "cases": [c["id"] for c in cases], "models": models, "commit": _commit(), "judge": use_judge,
                 "turns": turns, "started": datetime.now().isoformat(timespec="seconds"), "results": [], "interrupted": [],
                 "scenarios": {c["id"]: _scenario_id(c) for c in cases}, "setup": setup}
    ledger = usage.Ledger(folder / "requests.jsonl", **_limits(state, resume, max_requests, max_tokens))

    def checkpoint():
        state["usage"] = {"total": ledger.totals(), "by_role": ledger.by_role(), "budget": ledger.budget()}
        _save(folder, state)
    metered = {r: usage.Metered(c, r, ledger) for r, c in clients.items() if c and r != "fallback"}
    llm.set_llm(metered["agent"], usage.Metered(clients["fallback"], "agent", ledger, fallback=True) if clients["fallback"] else None)
    done = {r["id"] for r in state["results"]}
    if (cut := state.pop("current", None)) and cut not in done:  # the process died during this scenario: repeat it, do not score it
        state["interrupted"].append({"id": cut, "why": "the evaluation process ended during this scenario"})
    state.update(status="running", stopped=None, budget=ledger.budget())
    checkpoint()
    try:
        for case in cases:
            if case["id"] in done:
                continue
            try:
                ledger.check()  # do not start a scenario that cannot make its first request
                state["current"] = case["id"]
                checkpoint()
                result = run_case(case, use_judge, turns, ledger=ledger, clients=metered, root=folder)
            except llm.LLMError:
                result = None
            except KeyboardInterrupt:
                ledger.stopped, result = "stopped by the person running it", None
            state.pop("current", None)
            if ledger.stopped and not (result and result["complete"]):  # cut short by us or the provider: not the agent's failure, so not a result
                state["interrupted"].append({"id": case["id"], "why": ledger.stopped})
                state.update(status="paused", stopped=ledger.stopped)
                break
            state["results"].append(result)
            checkpoint()
            on_result(result)
        else:
            state["status"] = "finished"
    finally:
        llm.set_llm(*previous)
        checkpoint()
    return state


def llm_client(s):
    from resolver.llm.openai_compat import OpenAICompatClient
    return OpenAICompatClient.shared(s)


def write_report(results: list[dict], model: str, state: dict | None = None) -> Path:
    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (RESULTS / f"{stamp}.json").write_text(json.dumps({"model": model, "batch": state and {
        k: state.get(k) for k in ("commit", "models", "status", "stopped", "interrupted", "usage")}, "results": results}, indent=1), encoding="utf-8")
    with_outcome = [r for r in results if r.get("required_outcome")]
    lines = [f"# Eval run {stamp}", f"Model: `{model}` (scoring v2 and v3)" + (f", commit `{state['commit']}`" if state else ""), "",
             f"**Passed {sum(r['passed'] for r in results)}/{len(results)} cases** (every check)  ",
             f"**Resolved {sum(bool(r['resolved']) for r in with_outcome)}/{len(with_outcome)}** of the cases that "
             f"require a specific outcome  ",
             f"**Scoring v3: passed {sum(bool(r['v3']['passed']) for r in results)}/{len(results)}**", "",
             "| Case | v3 | v2 | v2 checks | Groups failed | Resolved | Final category | Final status | LLM calls | "
             "Tokens in/out | Time (s) |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        failed_groups = ", ".join(g for g, ok in r["groups"].items() if not ok) or "-"
        resolved = "-" if r["resolved"] is None else ("yes" if r["resolved"] else "NO")
        lines.append(f"| {r['id']} | {'PASS' if r['v3']['passed'] else 'FAIL'} {r['v3']['score']} ({r['v3']['outcome']}) | {'PASS' if r['passed'] else 'FAIL'} | {r['score']} | {failed_groups} | {resolved} | "
                     f"{r['final_category']} | {r['final_status']} | {r['llm_calls']} | "
                     f"{r['prompt_tokens']}/{r['completion_tokens']} | {r['wall_seconds']} |")
    if state:
        u = state["usage"]["total"]
        lines += ["", f"Batch {state['status']}" + (f": {state['stopped']}" if state.get("stopped") else "") + f". Requests {u['requests']} "
                  f"({u['failed_calls']} failed calls, {u['retried_requests']} retries, {u['fallback_calls']} fallback), tokens "
                  f"{u['tokens_in']:,} in / {u['tokens_out']:,} out. Limits: "
                  f"{state['usage']['budget']['max_requests'] or 'no'} requests, {state['usage']['budget']['max_tokens'] or 'no'} tokens.", "", "| Role | Requests | Tokens in | Tokens out |", "|---|---|---|---|"]
        lines += [f"| {role} | {t['requests']} | {t['tokens_in']:,} | {t['tokens_out']:,} |" for role, t in state["usage"]["by_role"].items()]
        lines += [f"- {i['id']} was interrupted ({i['why']}) and is not scored" for i in state["interrupted"]]
    lines.append("\n## Failed checks")
    for r in results:
        lines += [f"- {r['id']} v3 [{c['group']}]: {c['check']}: {c['detail']}" for c in r["v3"]["failed"]]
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
    ap.add_argument("--batch", type=Path, help="folder for results, request ledger and evidence (default: a temporary folder)")
    ap.add_argument("--resume", type=Path, help="continue a paused batch")
    ap.add_argument("--max-requests", type=int, help="budget for the whole batch, retries included (0 = no limit). "
                    "With --resume: leave it out to keep the batch's own limit")
    ap.add_argument("--max-tokens", type=int, help="token budget for the whole batch (0 = no limit). Tokens are known only "
                    "after an answer, so it can be passed by one answer")
    args = ap.parse_args()
    cases = load_cases()
    if args.list:
        for c in cases:
            print(f"{c['id']:32s} {c['scenario']}")
        return
    if args.cases:
        wanted = [p.strip() for p in args.cases.split(",")]
        cases = [c for c in cases if any(c["id"].startswith(w) for w in wanted)]
    try:
        llm.get_llm()
    except llm.LLMNotConfigured as e:
        sys.exit(f"{e} Nothing was sent.")

    def show(r):
        print(f"{r['id']}: v3 {'PASS' if r['v3']['passed'] else 'FAIL'} {r['v3']['score']} ({r['v3']['outcome']}), v2 "
              f"{'PASS' if r['passed'] else 'FAIL'} {r['score']}, status={r['final_status']} llm_calls={r['llm_calls']} "
              f"{r['wall_seconds']}s" + (f"  ERROR {r['error']}" if r["error"] else ""), flush=True)
        for c in r["v3"]["failed"]:
            print(f"    x {c['check']}: {c['detail']}")

    folder = args.resume or args.batch or Path(tempfile.mkdtemp(prefix="resolver-evals-"))
    state = run_batch(cases, folder, use_judge=args.judge, turns=args.turns, max_requests=args.max_requests, max_tokens=args.max_tokens,
                      resume=bool(args.resume), on_result=show)
    path = write_report(state["results"], state["models"]["agent"], state)
    print(f"\nScoring v3 passed {sum(bool(r['v3']['passed']) for r in state['results'])}, v2 {sum(r['passed'] for r in state['results'])}, "
          f"of {len(state['results'])} finished -> {path}\nEvidence: {folder}")
    if state["status"] == "paused":
        print(f"PAUSED: {state['stopped']}. Finished scenarios are kept. Continue with: python -m evals.run_evals --resume {folder}"
              + ("\nThe batch keeps its limits, so raise them on purpose with --max-requests or --max-tokens." if "budget" in state["stopped"] else ""))


if __name__ == "__main__":
    main()
