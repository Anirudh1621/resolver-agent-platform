# Resolver: Autonomous AI Product & Engineering Agent

**Live demo:** https://resolver-021h.onrender.com

**Demo video:** https://drive.google.com/drive/folders/10AiINs4wS8sh2EtIGeeMSQpyjnOJvzp9?usp=sharing (watch Part 1, 2, 3 in order)

- It runs on a free instance that sleeps when idle, so the first load can take about a minute.
- Use "Acting as" (top right) to switch between requester, PM, engineer, compliance and admin.
- Demo data resets whenever the instance restarts.

Business and operations teams describe problems in plain language ("the dashboard is showing incorrect
numbers", "we need AI to improve agent productivity"). Resolver owns each request end to end:

- **understands and gathers context**: asks only what it can't find out itself, and challenges vague claims
- **classifies** the request (bug / new feature / enhancement / config-or-operational / duplicate), explains why, and revises the classification when evidence changes
- **fixes bugs autonomously**: reproduces through the API, compares with the database, reads logs, code and config, proposes a fix with a regression test in an isolated workspace, runs the tests, opens a PR for human review, or escalates with a full investigation report
- **acts as a PM for requirements**: grounds the problem in data, challenges the proposed solution, writes a versioned PRD, locks agreed decisions, flags stakeholder conflicts, gets approval, and creates tickets
- **keeps ownership**: tracks tickets, approvals and blockers, follows up, verifies the fix against the original problem, reopens if it didn't work, and keeps a full audit trail
- **learns**: human corrections become lessons, resolved cases become knowledge, and outdated or conflicting knowledge is flagged

It includes a **sandbox "collections service"** (code, config, SQLite data, logs, tests) with real planted
defects, configuration issues and a compliance rule. The agent investigates and fixes problems in it.

> Runs entirely on **free** LLM tiers: Google Gemini (default), Groq, or a local Ollama model.

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env            # macOS/Linux: cp .env.example .env
```

1. Get a free Gemini API key at https://aistudio.google.com/apikey (no card needed) and put it in `.env` as `GEMINI_API_KEY=...`.
   Alternative: a Groq key (https://console.groq.com/keys) with `LLM_PROVIDER=groq` and `GROQ_API_KEY=...`.
2. Check that the model works, including tool calling: `python -m resolver.cli check`
   (`python -m resolver.cli models` lists the models your key can use; set `LLM_MODEL` to pick one.)
   - The default is `gemini-flash-lite-latest`: fast, with its own daily quota.
   - For the hardest scenario (the dashboard bug), `LLM_MODEL=gemini-3.5-flash` does better. Its free tier allows
     only about 20 requests/day, and one bug investigation uses 15-25.
3. Run: `python -m uvicorn resolver.main:app --reload`, then open http://127.0.0.1:8000

Use the **Acting as** selector (top right) to switch between demo users:

| User | Role | Can |
|---|---|---|
| Riya Sharma, Arjun Mehta, Neha Verma | requester | raise requests, reply, give feedback |
| Priya Nair | pm | approve PRDs, arbitrate conflicts, update tickets |
| Dev Patel | engineer | review/merge PRs, approve config changes, update tickets |
| Kavita Rao | compliance | compliance reviews, arbitrate compliance conflicts |
| Platform Admin | admin | everything, including fault injection |

On free tiers a turn can take 30 to 120 s, because calls are spaced to stay inside rate limits.
The UI shows the agent's last action while it works.

## Tests and evaluation

```bash
python -m pytest tests                     # 35 platform tests (offline, scripted LLM): guards, RBAC, failures, flows
cd sandbox/collections_service && python -m pytest   # the sample service's own test suite
python -m evals.run_evals --list           # 11 scenario evals with the REAL model
python -m evals.run_evals --cases S1,S3    # run some; results go to evals/results/
python -m evals.run_evals --judge          # add an LLM-as-judge score for conversation quality
```

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): components, agent loop, context management, guardrails, state, HITL, observability, failure handling, how to change a workflow
- [docs/DECISION_LOG.md](docs/DECISION_LOG.md): approaches considered, rejected and implemented, with reasons
- [docs/EVALUATION.md](docs/EVALUATION.md): how we judge whether the AI makes the right decisions, and what happens when it doesn't
- [docs/DEMO.md](docs/DEMO.md): step-by-step walkthrough of the 5 mandatory scenarios (also the video script)
- [docs/LIMITATIONS.md](docs/LIMITATIONS.md): what is not implemented, known problems, and why
- [sandbox/README.md](sandbox/README.md): the sample service and what is planted in it

## Project layout

```
resolver/                 the platform
  main.py                 FastAPI app (REST API + UI)
  agent/orchestrator.py   the agent loop (budgets, retries, loop detection, persistence)
  agent/context.py        per-turn context: system prompt + structured case file + recent conversation
  agent/prompts.py        system prompt
  agent/registry.py       tool registry: validation, risk policy, audit
  agent/tools_*.py        25 tools: case memory, investigation, fixing, product, follow-up
  workflow.py             human-in-the-loop actions (approvals, merges, conflicts, tickets, feedback) + follow-up worker
  knowledge.py            knowledge store and retrieval (TF-IDF), similar cases
  sandbox.py              prod copy of the sample service, isolated fix workspaces, test runner, merge
  llm/                    provider adapter (OpenAI-compatible: Gemini/Groq/Ollama) + scripted fake for tests
  auth.py, db.py, metrics.py, config.py, cli.py, static/
sandbox/collections_service/   sample app the agent works on (code, config, seed data, logs, tests)
knowledge_base/           policies (incl. an outdated one), product docs, past bugs, historical PRD, org
evals/                    scenario cases + harness (simulated users, deterministic checks, LLM judge)
tests/                    platform tests
```

## Deploying

`Dockerfile` builds a self-contained image (`docker build -t resolver . && docker run -p 8000:8000 -e GEMINI_API_KEY=... resolver`).
- **Render (used for the live demo):** `render.yaml` deploys it on the free instance type. Set `GEMINI_API_KEY` in the dashboard.
  Render may ask for a card to verify your account.
- The data is demo data and resets whenever the container restarts.
