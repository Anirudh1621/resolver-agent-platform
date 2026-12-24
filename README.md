<p align="center">
  <img src="docs/assets/logo.svg" width="64" height="64" alt="Resolver logo">
</p>

<h1 align="center">Resolver</h1>

<p align="center"><b>Autonomous AI product and engineering platform</b><br>
Takes a vague request in plain language and owns it end to end: it investigates, classifies, fixes code behind human review,
writes PRDs, chases approvals and verifies the outcome. Every step is recorded and auditable.</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#evaluation">Evaluation</a> ·
  <a href="#api">API</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="docs/LIMITATIONS.md">Limitations</a>
</p>

![The case workspace: case list, conversation with the agent, and the inspector with classification and agent memory](docs/screenshots/workspace.png)

## What it does

People describe problems the way they experience them: *"the collection dashboard is showing incorrect numbers"*,
*"we need AI to improve agent productivity"*, *"agents can't call customers after 7 PM, please fix this"*.
Resolver turns each one into a case and works it like a senior engineer and product manager would:

| | |
|---|---|
| **Gathers context** | Asks only what it cannot find out itself, challenges vague claims, and records facts with their source so it never asks twice. |
| **Classifies with evidence** | Bug, new feature, enhancement, configuration/operational or duplicate. It gives a rationale and a confidence, and re-classifies when the evidence changes. |
| **Fixes bugs behind review** | Reproduces through the API, compares with the database, reads logs and code, then writes a fix plus a regression test in an isolated workspace. It runs the full suite and opens a pull request for an engineer, or escalates with the full investigation. |
| **Acts as a PM** | Grounds the request in data, writes a versioned PRD, locks agreed decisions, detects contradicting stakeholders, gets PM approval and creates tickets. |
| **Keeps ownership** | Tracks approvals, tickets and blockers, follows up on its own schedule, verifies the fix against the original problem and asks the requester to confirm. |
| **Learns** | Human corrections become lessons for similar future cases. Resolved cases become searchable knowledge, and superseded documents are flagged and ranked lower. |

It ships with a **sample collections service** (code, config, SQLite data, logs and tests) that contains planted
defects, a configuration issue and a compliance rule, so all of this can be watched end to end.
Everything runs on **free** model tiers: Google Gemini (default), Groq, or a local Ollama model.

## Tour

| | |
|---|---|
| ![Overview dashboard](docs/screenshots/overview.png) | ![Agent activity timeline](docs/screenshots/activity.png) |
| **Overview**: what needs you, agent health, live activity. | **Activity**: every agent turn with its tool calls, inputs, outputs, latency and tokens. |
| ![Pull request with diff](docs/screenshots/fix-and-pr.png) | ![Escalation after failed attempts](docs/screenshots/escalation.png) |
| **Fix & PRs**: root cause, the PR and its diff, every attempt with test results. | **Failed autonomous fix**: three attempts fail, so the case escalates with the evidence and production stays unchanged. |
| ![PRD version comparison](docs/screenshots/prd-compare.png) | ![Ticket board](docs/screenshots/tickets.png) |
| **PRD**: versioned sections, word-level comparison, decisions and conflicts. | **Tickets**: kanban with drag and drop; blocking a ticket asks why and wakes the agent. |
| ![Knowledge explorer](docs/screenshots/knowledge.png) | ![Analytics](docs/screenshots/analytics.png) |
| **Knowledge**: the agent's own retrieval index, with ranking signals and supersession. | **Analytics**: outcomes, model cost and latency, tool reliability, recorded evaluations. |
| ![Roles and permissions](docs/screenshots/admin-roles.png) | ![Light theme](docs/screenshots/workspace-light.png) |
| **Admin**: role matrix, agent tool risk levels, audit log, model switch, fault injection. | Light and dark themes, a <kbd>Ctrl</kbd>+<kbd>K</kbd> command palette, and a mobile layout. |

All screenshots show real data from five demo cases worked by `gemini-flash-lite-latest`; nothing is mocked.

## How it works

```mermaid
flowchart LR
  subgraph Browser
    UI["React app<br/>cases · approvals · tickets<br/>knowledge · analytics · admin"]
  end
  UI -- "REST, X-User-Id" --> API
  API -- "server-sent events" --> UI
  subgraph Server["FastAPI process"]
    API["API routers<br/>cases · hitl · insights<br/>knowledge · admin · stream"]
    WF["workflow<br/>human actions + RBAC"]
    ORCH["agent orchestrator<br/>turn loop · budgets · loop detection"]
    REG["tool registry<br/>25 tools · risk levels · audit"]
    WORKER["follow-up worker"]
    BUS["event bus"]
    API --> WF --> ORCH
    WORKER --> ORCH
    ORCH --> REG
  end
  ORCH --> LLM["LLM adapter<br/>Gemini · Groq · Ollama"]
  REG --> DB[("SQLite<br/>cases · audit · llm_calls<br/>PRDs · tickets · approvals")]
  REG --> SB["sandbox<br/>prod copy · per-attempt<br/>workspaces · pytest"]
  REG --> KB["knowledge<br/>BM25 + optional embeddings<br/>fused with RRF"]
  DB -. "publish on write" .-> BUS -. stream .-> API
```

**One agent, many tools, guardrails in code.** A turn starts whenever something new happens on a case: a request,
a reply, an approval, a merge, a ticket update or a due follow-up. The orchestrator rebuilds a bounded *case file*
from the database (state, facts with sources, retrieved knowledge, similar cases, lessons and recent messages), then
lets the model call tools until it replies. The model decides *what* to do. The code decides what is *allowed*:

- **Investigation:** SQL runs on a read-only connection with a row cap, and file access cannot leave the service directory.
- **Fixes:** code may change only for cases classified as a bug with at least 60% confidence, and config and data files are protected.
- **Pull requests:** a PR can be opened only from an attempt whose tests passed. After the attempt budget is spent, escalation is the only path.
- **Decisions:** agreed decisions cannot be overwritten, only flagged as conflicts, and a PRD cannot be approved while a conflict is open.
- **Production:** no tool can write to production. Merging, approving, resolving conflicts and closing cases are human actions behind role-based access control.

```mermaid
flowchart TD
  A["Request in plain language"] --> B["Case file: state, facts, knowledge,<br/>similar cases, lessons, recent messages"]
  B --> C{"Model picks the next step"}
  C -- "missing info" --> Q["Ask a targeted question"] --> B
  C -- "investigate" --> I["Logs · database · service API · code · knowledge"] --> C
  C -- "classify" --> K{"Category + confidence"}
  K -- "bug" --> F["Fix + regression test<br/>in an isolated workspace"] --> T{"Full test suite"}
  T -- "fails, attempts left" --> F
  T -- "fails, budget spent" --> E["Escalate with every attempt<br/>production unchanged"]
  T -- "passes" --> PR["Pull request"] --> H["Engineer merges"] --> V["Agent verifies the fix,<br/>requester confirms"]
  K -- "feature / enhancement" --> P["Versioned PRD · decisions ·<br/>conflict detection"] --> PA["PM approval"] --> TK["Tickets"]
  K -- "config / compliance" --> CO["Explain the control,<br/>route to its owner"]
  K -- "duplicate" --> D["Link to the original case"]
```

Live updates travel over **server-sent events**. Every database write that matters publishes `{kind, case_id}` to an
in-process bus. The browser re-fetches only the queries that changed, through the same permission-checked endpoints, so
the stream never carries data a user could not otherwise see. If the stream drops, the app falls back to polling.

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (agent loop, context management, guardrails, state model,
human in the loop, observability) and [docs/DECISION_LOG.md](docs/DECISION_LOG.md) (what was considered and why).

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| Agent and API | Python 3.12, FastAPI, pydantic v2 | Small, typed, async where it matters (streaming). |
| Storage | SQLite (WAL), one file | Zero setup; every table is inspectable. The [limitations doc](docs/LIMITATIONS.md) covers scaling it out. |
| Models | Any OpenAI-compatible endpoint: Gemini, Groq, Ollama | Free tiers or fully local; no SDK lock-in. |
| Retrieval | BM25 + optional embeddings, reciprocal rank fusion | Explainable keyword ranking, with semantic recall when enabled. |
| Web app | React 19, TypeScript, Vite, Tailwind CSS v4, Radix primitives, TanStack Query | Typed against the API; accessible primitives; cache invalidation driven by events. |
| Charts, diffs, code | Recharts, jsdiff, highlight.js | Real data only; diffs rendered from the stored unified patches. |

## Quick start

Requirements: Python 3.12+ and Node.js 20.19+ (22 recommended).

```bash
# 1. API and agent
python -m venv .venv
.venv\Scripts\activate                 # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env                 # macOS/Linux: cp .env.example .env
#    put a free key in .env: GEMINI_API_KEY=...  (https://aistudio.google.com/apikey, no card needed)
python -m resolver.cli check           # verifies the model, including tool calling

# 2. Web app
cd frontend
npm ci
npm run build                          # type-checks and bundles into frontend/dist
cd ..

# 3. Run
python -m uvicorn resolver.main:app
```

Open http://127.0.0.1:8000 and pick a persona. Permissions are real: the server checks every action against the role.
Switch persona from the account menu at the bottom of the sidebar.

| Persona | Role | Can |
|---|---|---|
| Riya Sharma, Arjun Mehta, Neha Verma | requester | raise requests, reply, confirm fixes, give feedback |
| Priya Nair | product manager | approve PRDs, resolve requirement conflicts, update tickets |
| Dev Patel | engineer | review and merge pull requests, approve config changes, update tickets |
| Kavita Rao | compliance | review regulatory changes, resolve compliance conflicts |
| Platform Admin | admin | everything, including fault injection and model switching |

**Frontend development** with hot reload: run the API as above, then `cd frontend && npm run dev` and open
http://127.0.0.1:5173. Vite proxies `/api` to port 8000.

**Other providers:** `LLM_PROVIDER=groq` with `GROQ_API_KEY`, or `LLM_PROVIDER=ollama` for a local model.
`python -m resolver.cli models` lists the models your key can use. On free tiers a turn takes 30-120 s, because calls are
spaced to stay inside rate limits. The case view shows the tools the agent is running while it works.

[docs/DEMO.md](docs/DEMO.md) walks through the five core scenarios step by step.

## Evaluation

Four layers, from cheap and deterministic to realistic ([docs/EVALUATION.md](docs/EVALUATION.md)):

| Layer | What it checks | Result |
|---|---|---|
| Platform tests, `python -m pytest tests` | Every guard, flow and failure path, with a scripted fake model. Covers RBAC, the event stream, hybrid retrieval and the API. | **60 passed** |
| Sample service tests, `cd sandbox/collections_service && python -m pytest` | The service the agent works on. The suite passes on the shipped code; the planted defects are deliberately not covered, so the agent has to write the regression test that exposes them. | **13 passed** |
| Web app, `cd frontend && npm run build` | Strict TypeScript against the API types, plus a production bundle | **passes** |
| Scenario evals with the real model, `python -m evals.run_evals` | Full conversations with an LLM-simulated requester, checked on persisted state, not wording; the bug scenario re-runs the PR'd code against the finance ledger | see below |

Recorded scenario runs on Gemini free tiers on 2026-12-13, all committed under [evals/results/](evals/results/).
They predate the guard changes in decisions D19-D20 of the [decision log](docs/DECISION_LOG.md). Those changes are covered by the offline tests but have not yet been re-run against the live model.

| | |
|---|---|
| Recorded runs | 8 (12 scenario runs) |
| Scenario runs passed | 7 of 12 |
| Classification correct | 8 of 9 graded runs (89%) |
| Per scenario | S1 dashboard bug: 2 of 5 passed (flaky on flash-lite; see limitations) · S2 ambiguous requirement: 1 of 2 · S3 7 PM calling rule: 2 of 2 · S4 conflicting stakeholders: 1 of 1 · S5 failed autonomous fix: 1 of 2 |

The failed runs are kept on purpose. Several of them led to fixes that the decision log records, such as enforced
escalation after the last failed attempt and an outcome check that catches partial fixes. The Analytics page shows the same
runs, with per-scenario checks and the full reports.

## API

Interactive OpenAPI docs are served at `/docs`. Every endpoint except health and the persona list needs an `X-User-Id`
header, and results are filtered by what that user may see.

| Area | Endpoints |
|---|---|
| Cases | `GET/POST /api/cases` · `GET /api/cases/{id}` (state, messages, turns, attempts, PRs, PRD, tickets, approvals, similar cases) · `POST …/messages` · `…/retry` · `…/feedback` · `…/participants` · `…/close` |
| Exports | `GET /api/cases/{id}/report.md` · `…/prd.md` · `…/prd/versions/{v}` · `…/context` (the exact case file the model sees) |
| Human in the loop | `GET /api/approvals` · `POST /api/approvals/{id}/decide` · `GET /api/conflicts` · `POST /api/conflicts/{id}/resolve` · `GET /api/tickets` · `PATCH /api/tickets/{id}` · notifications |
| Insights | `GET /api/overview` · `/api/analytics` · `/api/metrics` · `/api/evals` · `/api/evals/{run}` |
| Knowledge | `GET /api/knowledge?q=&kind=` (hybrid search with ranking signals) · `GET /api/knowledge/{id}` |
| Admin | `GET /api/admin/system` · `GET/POST /api/admin/model` · `GET /api/roles` · `GET /api/audit` (filterable, paginated) · faults · run follow-ups · reset sample service |
| Realtime | `GET /api/events?user=` (server-sent events: `ready`, change notices, `resync`, heartbeats) |

## Project layout

```
resolver/
  main.py                 app setup: middleware (request ids, security headers), routers, web app
  api/                    routers: cases, hitl, insights, knowledge_api, admin, stream (+ shared deps/schemas)
  agent/orchestrator.py   the agent loop: budgets, retries, loop detection, continuation
  agent/context.py        per-turn case file: state, facts, knowledge, similar cases, lessons
  agent/registry.py       tool registry: validation, risk policy, audit
  agent/tools_*.py        25 tools: case memory, investigation, fixing, product, follow-up
  workflow.py             human actions (approvals, merges, conflicts, tickets, feedback) + follow-up worker
  knowledge.py            hybrid retrieval (BM25 + embeddings, RRF), duplicate detection
  events.py               in-process event bus for server-sent events
  metrics.py              outcomes, latency, cost, tool reliability, turn summaries
  sandbox.py              prod copy of the sample service, isolated workspaces, test runner, merge
  llm/                    OpenAI-compatible adapter (Gemini/Groq/Ollama) + scripted fake for tests
frontend/                 React + TypeScript web app (Vite, Tailwind)
sandbox/collections_service/   the sample service the agent works on
knowledge_base/           policies (one deliberately outdated), product docs, past bugs, a historical PRD
evals/                    scenario cases, harness (simulated users, state checks, LLM judge), recorded results
tests/                    platform tests
```

## Deploying

The `Dockerfile` is multi-stage: a Node stage builds the web app, and the Python image serves it alongside the API.

```bash
docker build -t resolver .
docker run -p 8000:8000 -e GEMINI_API_KEY=... resolver
```

- **Render (free web service):** `render.yaml` deploys the image. Set `GEMINI_API_KEY` in the dashboard.
  Render may ask for a card to verify the account.
- **Hugging Face Spaces (Docker):** the image runs as uid 1000, as Spaces requires.
- Data is demo data and resets when the container restarts. Free instances sleep when idle, so the first load can take a minute.

Keys stay on the server: the API reports only whether a provider is configured, never the key.

## Limitations

The honest list is in [docs/LIMITATIONS.md](docs/LIMITATIONS.md). The most important points:

- Sign-in is a persona picker. Authorisation is enforced on every request, but there is no real authentication; replace `auth.current_user` with SSO/JWT for real use.
- It runs as a single process (SQLite, in-process worker and event bus). Running several replicas needs Postgres, a queue and a shared event channel.
- Model-written code runs in a subprocess on the host, without OS-level isolation.
- Free-tier quotas and small models make the hardest scenario (S1) flaky. The guards contain the damage, and the evals measure it.
- Tickets, PRs and notifications are internal records, not Jira, GitHub or Slack integrations.

## Future work

- Real integrations as tools behind the same guards: GitHub pull requests, Jira tickets, Slack or email notifications.
- Container-per-run test execution and git worktrees for large repositories.
- Postgres plus a shared event channel, so the API can run as several replicas.
- SSO/OIDC sign-in with per-tenant data separation.
- Scheduled synthetic checks after a merge, instead of verification on the agent's next turn.
