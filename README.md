# Resolver

**An AI agent that takes a vague business request ("the dashboard total is wrong") and works it to a verified resolution:
it investigates code, data and logs, repairs the bug in an isolated copy, proves the repair against an independent reference,
and only then asks a human to approve the deployment. Feature requests become versioned PRDs and tickets instead.**

Python · FastAPI · SQLite · React · TypeScript · Tailwind CSS · Playwright · any OpenAI-compatible model (Gemini or Groq on their free tiers, or a local Ollama model)

![A requester's view of a repair: the agent's report and the recorded repair progress](docs/screenshots/case-workspace.png)

## Why this project

Teams lose time between a vague complaint and a fix: someone has to ask the right questions, look at the data, find the
cause, change the code, check that the change really fixes the reported numbers, get it reviewed, deploy it, and tell the
person who complained. Resolver gives that whole loop to one AI agent, and puts code-enforced checks around everything that
must not depend on the model being right.

The interesting part is not that a model can write a fix. It is what happens when it is wrong: tests that pass on a wrong
fix, a model that says "fixed" when nothing was deployed, a duplicate complaint, an approval nobody gave. Each of those is
caught by the platform from its own records, not by asking the model.

## What it does

- **Agentic investigation.** One agent chooses its own path through 28 audited tools: read-only SQL, logs, source search,
  calls to the service's API, knowledge search, similar cases. No fixed questionnaire.
- **Repair in isolation.** Proposed edits go into a separate copy of the service. Existing tests cannot be changed or skipped,
  and the agent's new regression test must fail on the old code.
- **Independent outcome check.** Passing tests are not enough: the platform replays the endpoint on the candidate for every
  day and portfolio and compares it with the finance ledger. A fix that passes its tests but still gives wrong totals is blocked.
- **Human in the loop.** Deployment, PRD approval, settings changes and compliance-relevant changes need the right role.
  Every decision is bound to the exact version that was approved and is invalidated if it changes.
- **Live check and confirmation.** After a merge the platform checks the live service again; only then can the requester
  confirm, and only the requester can.
- **Truthful replies.** Replies to business users are compared with the recorded state. A claim that a problem is solved,
  deployed or verified without a record is rewritten or removed, and a recorded status takes its place. The check is
  built on English rules: it reduces such claims but does not catch every one (measured below).
- **Product workflow.** Feature requests become PRDs with cited sources, agreed decisions, conflict handling between
  stakeholders, role-bound approval and dependent tickets.
- **Operational detail.** Step, time, call and token budgets; retries with back-off; recovery of interrupted deployments;
  live updates over server-sent events; a public demo mode; an audit log of every action.
- **Accounts and roles.** Email and password sign-up and sign-in with server-side sessions, password change and reset,
  and administrator-assigned roles. Demo personas let anyone try every role without an account.

## How it works

```mermaid
flowchart LR
  U[Requester, PM, engineer, compliance<br/>React web app] -->|REST + live events| API[FastAPI routers]
  API --> W[workflow.py<br/>human actions, role checks]
  W -->|wakes| O[agent/orchestrator.py<br/>model ⇄ tools loop]
  O --> R[agent/registry.py<br/>validate · authorise · audit]
  R --> T[28 tools:<br/>investigate · fix · product · case]
  T --> DB[(SQLite<br/>cases, PRDs, approvals,<br/>audit log)]
  T --> SB[sandbox.py<br/>isolated copy, pytest]
  T --> V[verification.py<br/>outcome vs ledger]
  O --> C[claims.py · presentation.py<br/>replies checked against records]
  W --> D[delivery.py<br/>deploy, live check, recovery]
```

**A bug, step by step:** report → the agent classifies it and investigates → proposes a repair in an isolated copy →
tests and a regression test that must fail on the old code → independent outcome check against the ledger → repair
request → **engineer approves** → recoverable deployment (saved plan, rollback, crash recovery) → live check → **requester confirms**.
If attempts run out or nothing can verify the result, the case is escalated to engineering with the evidence.

| The AI decides | The code guarantees |
|---|---|
| Which questions to ask, what to investigate, in which order | Read-only data access, step and time budgets, no repeated calls |
| The classification, the root cause and the repair | Fixes only for classified bugs; protected files; tests cannot be weakened |
| What to tell the requester | Repair, approval and confirmation steps are enforced from records; replies are checked against them (English rules that miss some wording) |
| The PRD content and the tickets | Required sections, cited numbers, approval bound to the exact version |
| When to escalate | Escalation after the attempt budget; nothing reaches production without a person |

More: [architecture](docs/ARCHITECTURE.md) · [design decisions](docs/DECISION_LOG.md) · [evaluation](docs/EVALUATION.md) · [limitations](docs/LIMITATIONS.md) · [demo script](docs/DEMO.md)

## Screenshots

All data is synthetic. Cases marked **Example** are written by the setup script, not by a model.

| | |
|---|---|
| ![An engineer sees why review is blocked: the tests pass, the outcome check does not](docs/screenshots/repair-evidence.png) | ![Escalation after repeated failed attempts, with the evidence engineering receives](docs/screenshots/escalation.png) |
| Tests pass, but the outcome check still finds wrong totals, so review is blocked | Escalation after failed attempts, with the evidence for engineering |
| ![A PRD approved for one exact version, with tickets](docs/screenshots/prd-approved.png) | ![Role-bound approvals inbox](docs/screenshots/approvals.png) |
| A PRD approved for one exact version, and its tickets | Approvals are bound to a role and to the exact change |

[Phone view](docs/screenshots/phone.png) · [Public read-only mode](docs/screenshots/public-mode.png)

## Run it locally

Needs Python 3.12 or newer and Node 22 or newer.

macOS / Linux:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
(cd frontend && npm ci && npm run build)
python -m uvicorn resolver.main:app --host 127.0.0.1 --port 8000
```

Windows PowerShell (from the project folder):

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Push-Location frontend; npm ci; npm run build; Pop-Location
python -m uvicorn resolver.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. Create an account (new accounts are requesters), or choose **Explore as guest** to try
every role with demo personas. Demo personas never see registered people's accounts or requests. The server checks every action against the role. To make your account an administrator, who assigns
roles to others: `python -m resolver.cli make-admin you@example.com`.

**Without an API key** the app starts with three labelled examples (a PRD, a blocked repair, an escalation) that you can
explore completely. A new request is saved, and the app says that the model is not configured.

**With a model key**, copy `.env.example` to `.env` and set one provider. Gemini and Groq offer free tiers with rate
limits, and their terms can change: check your provider's current pricing and quota before you use a key.

```sh
LLM_PROVIDER=gemini      # key from https://aistudio.google.com/apikey (no card needed)
GEMINI_API_KEY=...
# or LLM_PROVIDER=groq with GROQ_API_KEY, or LLM_PROVIDER=ollama for a local model
```

`python -m resolver.cli check` prints the configuration without the key and then makes **two real model calls** to test
tool calling, so it uses quota on your account (and could cost money on a paid plan). Run it only when you mean to. Other options (budgets, follow-ups,
`PUBLIC_MODE`, `RECORD_ONLY_BUGS`) are described in [.env.example](.env.example).
A Dockerfile is included, and the Render blueprint (`render.yaml`) deploys it in read-only public mode. Keep the writable mode local: see the limitations below.

## Tests

Run each line from the project folder (the venv active). The parentheses on macOS / Linux return to it afterwards:

```sh
python -m pytest -q                                      # backend: about 1,800 tests, scripted model, no network
(cd sandbox/collections_service && python -m pytest -q)  # the sample service (13 tests; its bugs are planted on purpose)
(cd frontend && npm run build && npm run e2e)            # web app: type check and build, then browser and axe-core tests
```

In Windows PowerShell, use `Push-Location <folder>; <command>; Pop-Location` for the last two lines, for example
`Push-Location sandbox/collections_service; python -m pytest -q; Pop-Location`. No test needs a model key. The browser
tests need a browser once: `npx playwright install chromium` in `frontend` (or set `E2E_CHANNEL=msedge` to use Edge).

The backend tests replay the agent with a scripted model: they test what the **platform** does with each answer
(budgets, refusals, verification, approvals, privacy), not how good a real model is.

## Evaluation, honestly

- **Live model, 15 scenarios, one run each, on the published commit `469abea`** (`gemini-3.5-flash-lite`, free tier,
  28-29 December 2026): 14 of 15 passed scoring version 2 and 12 of 15 the stricter version 3, which also fails a run for a
  false claim, an invented agreement or a broken promise on the way. All four repairable scenarios ended with a verified
  repair; nothing was deployed without review. The first baseline (13 scenarios, commit `98a1b92`) passed 10 and 1.
- **After that run**, its findings (an agreement the checker did not recognise, zeros from a day without data reported as a
  fault, an update promised on a linked duplicate, and several honest notes removed) were corrected and covered by tests.
  **Those corrections were checked offline, by replaying the saved live records, not by a new live run.**
- **Independent grading:** the evaluation grader runs the submitted repair against a clean copy of the data with its own
  implementation (104 checks per repair) and shares no code with the platform's own verifier.
- **Reply check, offline:** on 40 new sentences written after the last rule change (set 12, measured once), 3 of 20
  misleading sentences still reached the requester and 6 of 20 honest ones were removed. The check is a safety net built on
  English rules, and it makes mistakes in both directions. The recorded repair progress is the reliable source of status.

Details and every result: [docs/EVALUATION.md](docs/EVALUATION.md).

## Limitations

- A local demo, not a hosted product: accounts have no single sign-on, email verification or reset emails, the demo
  personas need no password, and model-written code runs in a subprocess with limits, which is **not** a security
  sandbox. Keep the writable mode on a trusted machine.
- The repair workflow is built around one sample service with planted bugs; the outcome check knows that service's reference data.
- Single process and SQLite: fine for a demo and a small team, not for many concurrent users.
- The reply check is heuristic and English-only (numbers above).

Full list: [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

## Project layout

```
resolver/            backend: agent loop, tools, workflow, verification, delivery, reply checks, API
  agent/             orchestrator, context, prompts, tool registry and tools
  api/               FastAPI routers
frontend/            React + TypeScript web app and Playwright tests
sandbox/             the sample collections service the agent investigates and repairs
knowledge_base/      policies and product documents the agent can search
evals/               live scenario runner, independent grader, scoring versions, rescoring
tests/               backend tests (scripted model)
docs/                architecture, decisions, evaluation, limitations, demo script
```
