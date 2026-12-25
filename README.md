<p align="center">
  <img src="docs/assets/logo.svg" width="64" height="64" alt="Resolver logo">
</p>

<h1 align="center">Resolver</h1>

<p align="center"><b>Autonomous AI product and engineering platform</b><br>
Takes a vague request in plain language and owns it end to end: it investigates, classifies, fixes code behind human review,
writes PRDs, chases approvals and verifies the outcome. Every step is recorded and auditable.</p>

<p align="center">
  <a href="https://github.com/Anirudh1621/resolver-agent-platform/actions/workflows/ci.yml"><img src="https://github.com/Anirudh1621/resolver-agent-platform/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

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
| **Fixes bugs behind review** | Reproduces through the API, compares with the database, reads logs and code, then writes a fix plus a regression test in an isolated workspace. The platform then proves three things itself: the full suite passes, the new test fails on the original code, and the fixed code's output matches the finance ledger. Only then can the agent open a repair request for an engineer; otherwise it escalates with the full investigation. |
| **Acts as a PM** | Grounds the request in data, writes a versioned PRD, locks agreed decisions (each tied to the message it came from), detects contradicting stakeholders, gets approval for the exact PRD version and creates tickets. Changes that touch a compliance control go to compliance, not the PM. |
| **Keeps ownership** | Tracks approvals, tickets and blockers, follows up on its own schedule, verifies the fix against the original problem and asks the requester to confirm. Only the requester's confirmation (or a human closing it with a reason) resolves a case. |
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

The screenshots in this tour show cases worked by `gemini-flash-lite-latest` during development (2026-12). They are
historical model output, captured before the verification and approval changes described below, so a few panels look
different today. [docs/screenshots/current/](docs/screenshots/current/) has screenshots of the current build, taken
with the seeded examples. Those examples are written by a setup script and labelled **Example** in the app; no model
wrote them.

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
    REG["tool registry<br/>26 tools · risk levels · audit"]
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
- **Privacy:** knowledge from other cases reaches the model only if every non-staff person on the current case could open it themselves. The filter runs before ranking, so hidden cases cannot shape the answer.
- **Fixes:** code may change only for cases classified as a bug with at least 60% confidence, and config, data and baseline test files are protected.
- **Repair requests** (the sample's internal stand-in for pull requests): one can be opened only when the platform has recorded three pieces of evidence for the attempt. First, the full suite passes. Second, the attempt's new test fails on the original code with an assertion (a crash proves nothing) and passes on the fix. Third, `verify_fix` has replayed the affected endpoint on a copy of the fixed code and data and matched every date and portfolio against the finance ledger (total, transaction count and every payment channel by label and amount), on a second dataset as well, without changing unrelated endpoints. Missing, truncated or malformed answers, or an empty or inconsistent reference, make verification an error, never a pass. The model cannot report these results itself. Editing the attempt afterwards makes the evidence stale. After the attempt budget is spent, escalation is the only path; a problem with no automatic outcome check (`unsupported`) is escalated straight away for a person to verify.
- **Decisions and approvals:** agreed decisions cannot be overwritten, only flagged as conflicts, and each must cite the message it came from. An approval is bound to a fingerprint of the PRD and its decisions: any later change supersedes it. Tickets are created only from an approved, unchanged PRD.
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
  T -- "passes" --> R{"New test fails on the<br/>original code?"}
  R -- "no: proves nothing" --> F
  R -- "yes" --> O{"Platform replays the endpoint on the<br/>fixed code and compares with the ledger"}
  O -- "still wrong" --> I
  O -- "matches on every date and portfolio" --> PR["Repair request"] --> H["Engineer merges"] --> V["Agent verifies the fix,<br/>requester confirms"]
  K -- "feature / enhancement" --> P["Versioned PRD · decisions ·<br/>conflict detection"] --> PA["PM approval"] --> TK["Tickets"]
  K -- "config / compliance" --> CO["Explain the control,<br/>route to its owner"]
  K -- "duplicate" --> D["Link to the original case"]
```

Live updates travel over **server-sent events**. Every database write that matters publishes `{kind, case_id}` to an
in-process bus. The browser re-fetches only the queries that changed, through the same permission-checked endpoints, so
the stream never carries data a user could not otherwise see. If the stream drops, the app reconnects with back-off
and polls every 20 s in the meantime.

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

On an empty install, Resolver seeds three labelled **Example** cases in the background, so the screens are not blank:
an approved PRD with tickets, a repair blocked because its outcome check failed, and an escalation after three failed
attempts. They are written by `resolver/demo.py` without a model. Set `DEMO_EXAMPLES=false` to start empty.

**Other providers:** `LLM_PROVIDER=groq` with `GROQ_API_KEY`, or `LLM_PROVIDER=ollama` for a local model.
`python -m resolver.cli models` lists the models your key can use. On free tiers a turn takes 30-120 s, because calls are
spaced to stay inside rate limits. The case view shows the tools the agent is running while it works.

[docs/DEMO.md](docs/DEMO.md) walks through the five core scenarios step by step.

## Evaluation

Five layers, from cheap and deterministic to realistic ([docs/EVALUATION.md](docs/EVALUATION.md)):

| Layer | What it checks | Result |
|---|---|---|
| Platform tests, `python -m pytest tests` | Every guard, flow and failure path, with a scripted fake model: verified repair, privacy between cases, approvals bound to PRD content, RBAC for every role, public mode and budgets, concurrency, retries, the event stream, hybrid retrieval, sandbox isolation and the API. | **223 passed** |
| Sample service tests, `cd sandbox/collections_service && python -m pytest` | The service the agent works on. The suite passes on the shipped code; the planted defects are deliberately not covered, so the agent has to write the regression test that exposes them. | **13 passed** |
| Browser tests, `cd frontend && npm run e2e` | Playwright against a real server with seeded cases (no model needed): 17 user flows (approvals, conflicts, tickets, verification evidence, requester confirmation, close reasons, palette, outage, live-update recovery, phone layout) and axe-core WCAG 2.1 AA scans of 13 screens in both themes. | **43 passed** |
| Web app, `cd frontend && npm run build` | Strict TypeScript against the API types, plus a production bundle | **passes** |
| Scenario evals with the real model, `python -m evals.run_evals` | Full conversations with an LLM-simulated requester, checked on persisted state, not wording. A case counts as resolved only when its required outcome is met; repairs are graded by an independent grader on 104 dashboard requests. | see below |

[CI](.github/workflows/ci.yml) runs the first four layers on every push and pull request, then builds the Docker image and
smoke-tests it: health check, web routes, authentication, non-root user, and data surviving a restart.
The browser tests need the built web app and a browser: run `npx playwright install chromium` once, or set
`E2E_CHANNEL=chrome` (or `msedge`) to use one that is already installed.

**Recorded scenario runs** (`gemini-flash-lite-latest`, free tier, 2026-12-25, scoring version 1), committed under
[evals/results/](evals/results/). They ran on the code **before** verified repair, privacy filtering, approval
fingerprints and scoring version 2, so they are history, not the accuracy of the current build:

| Run | Result | Notes |
|---|---|---|
| S1-S5, core scenarios | 3 of 5 | S2 ambiguous requirement, S3 7 PM calling rule and S4 conflicting stakeholders passed. **S1 failed** the outcome check: the agent fixed one of the two planted causes, so its PR'd dashboard still disagreed with the ledger. **S5 failed** one check: the case did escalate, but through the platform's enforced escalation, because the model never called the escalation tool itself. |
| S1 re-runs while tightening the outcome check | 0 of 4 | Every run fixed one of the two causes, and the agent compared against the wrong thing (its own query, or one unaffected date). This led to `verify_fix`, where the platform makes the comparison itself. Details are in [EVALUATION.md](docs/EVALUATION.md). |
| E6-E11, unseen-style cases | 6 of 6 | WhatsApp config issue, existing capability, duplicate, vague "dialer is slow", pressure to bypass compliance, malformed model output. |

**Not yet measured on the current build:** scoring version 2 and the two new repair cases (E12, E13) have only been
tested offline, because no authorised model key was available for this work. Expect S1 on the free model to end
in a blocked repair and an escalation, rather than a partial fix reaching review; that has not been confirmed live yet.
Run `python -m evals.run_evals --cases S1,S5,E12,E13` with your own key to measure it. Earlier development runs from
2026-12-13 (7 of 12 passed) are kept for history as well. The Analytics page shows every recorded run, with
per-scenario checks and full transcripts.

## API

Interactive OpenAPI docs are served at `/docs`. Every endpoint except health and the persona list needs an `X-User-Id`
header, and results are filtered by what that user may see.

| Area | Endpoints |
|---|---|
| Cases | `GET/POST /api/cases` · `GET /api/cases/{id}` (state, messages, turns, attempts, PRs, PRD, tickets, approvals, similar cases) · `POST …/messages` · `…/retry` · `…/feedback` · `…/participants` · `…/close` |
| Exports | `GET /api/cases/{id}/report.md` · `…/prd.md` · `…/prd/versions/{v}` · `…/context` (the exact case file the model sees) |
| Human in the loop | `GET /api/approvals` · `GET /api/approvals/history` · `POST /api/approvals/{id}/decide` · `GET /api/conflicts` · `POST /api/conflicts/{id}/resolve` · `GET /api/tickets` · `PATCH /api/tickets/{id}` · notifications |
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
  agent/tools_*.py        26 tools: case memory, investigation, fixing, product, follow-up
  access.py               who may see which case, used to filter what other cases contribute to a prompt
  verification.py         outcome verification: replays an endpoint on the fixed code and compares with the ledger
  workflow.py             human actions (approvals, merges, conflicts, tickets, feedback) + follow-up worker
  knowledge.py            hybrid retrieval (BM25 + embeddings, RRF), duplicate detection
  events.py               in-process event bus for server-sent events
  metrics.py              outcomes, latency, cost, tool reliability, turn summaries
  sandbox.py              prod copy of the sample service, isolated workspaces, test runner, regression check, merge
  demo.py                 labelled example cases for an empty install (no model)
  api/limits.py           public read-only mode and per-user write rate limit
  llm/                    OpenAI-compatible adapter (Gemini/Groq/Ollama), budgets and fallback (guard.py), scripted fake for tests
frontend/                 React + TypeScript web app (Vite, Tailwind)
frontend/e2e/             Playwright user flows and axe accessibility scans, with a seed script (no model needed)
sandbox/collections_service/   the sample service the agent works on
knowledge_base/           policies (one deliberately outdated), product docs, past bugs, a historical PRD
evals/                    scenario cases, harness (simulated users, state checks, LLM judge), independent grader, recorded results
tests/                    platform tests
.github/workflows/ci.yml  tests, web build, browser tests, Docker build and smoke test
```

## Deploying

The `Dockerfile` is multi-stage: a Node stage builds the web app, and the Python image serves it alongside the API.

```bash
docker build -t resolver .
docker run -p 8000:8000 -e GEMINI_API_KEY=... resolver
```

- **Render (free web service):** `render.yaml` describes a **read-only public demo**: `PUBLIC_MODE=true` refuses every
  write, agent turn and code execution with a clear message, hides the admin and audit endpoints, and serves the
  labelled examples from its own database (`data/public-demo`), so switching it on over an existing installation never
  publishes that installation's cases. A key is optional there, because public mode never calls the model. Render may ask for a card to
  verify the account. Note that a Render Blueprint linked to this repository deploys automatically on every push to its
  branch unless auto-deploy is switched off in the dashboard.
- **Limits for any shared install:** `RATE_LIMIT_WRITES_PER_MINUTE` (per user), `AGENT_CONCURRENCY`,
  `LLM_DAILY_CALL_BUDGET` / `LLM_DAILY_TOKEN_BUDGET` (rolling 24 hours, counting every HTTP attempt including retries),
  and an optional same-provider `LLM_FALLBACK_MODEL` used when the main model is rate-limited or unavailable. When a
  budget is spent, the case says so and retries after the oldest call ages out. `GET /api/health` shows them all.
- **Hugging Face Spaces (Docker):** the image runs as uid 1000, as Spaces requires.
- Data lives in `/app/data` inside the container: it survives a restart of the same container, but not a redeploy on hosts
  without a persistent disk (Render's free tier has none, so the examples are re-seeded after each redeploy). Free
  instances sleep when idle, so the first load can take a minute.
- `GET /api/health` reports whether a model is configured, public mode, limits and budget use, for the platform's health check.

Keys stay on the server: the API reports only whether a provider is configured, never the key.

## Limitations

The honest list is in [docs/LIMITATIONS.md](docs/LIMITATIONS.md). The most important points:

- Sign-in is a persona picker. Authorisation is enforced on every request, but there is no real authentication; replace `auth.current_user` with SSO/JWT for real use.
- It runs as a single process (SQLite, in-process worker and event bus). Running several replicas needs Postgres, a queue and a shared event channel.
- Model-written code (test runs, verification and fix previews) runs in a separate process with a scrubbed environment, a timeout that kills
  the whole process tree, capped output and, on Linux, resource limits. That contains accidents, not attacks: the process runs as
  the same OS user, so it could read other files that user can read (such as `.env`). Run the full workflow only on a machine
  you trust with a key you can revoke; public mode switches code execution off entirely.
- On the free default model the hardest scenario (S1) found only one of its two causes in every recorded run. The guards keep the partial fix
  out of production, but the agent does not reliably finish the job. The new scoring and the two added repair cases have not been run
  against a live model yet (see [EVALUATION.md](docs/EVALUATION.md)).
- Tickets, PRs and notifications are internal records, not Jira, GitHub or Slack integrations.

## Future work

- Real integrations as tools behind the same guards: GitHub pull requests, Jira tickets, Slack or email notifications.
- Container-per-run test execution and git worktrees for large repositories.
- Postgres plus a shared event channel, so the API can run as several replicas.
- SSO/OIDC sign-in with per-tenant data separation.
- Scheduled synthetic checks after a merge, instead of verification on the agent's next turn.
