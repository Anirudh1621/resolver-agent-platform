# Architecture

## 1. Shape of the system

```
 Business user / PM / Engineer / Compliance (React web app, persona per user)
        |  REST (resolver/api/* routers)                  ^ server-sent events: change notices,
        v                                                 |   client re-fetches what changed
 +--------------------------- resolver ---------------------------------------------+
 |  workflow.py  human actions: create case, reply, approve/reject, merge PR,       |
 |               resolve conflict, update ticket, feedback -> lesson; RBAC checks   |
 |        |  every human action posts an event and wakes the agent                   |
 |        v                                                                          |
 |  agent/orchestrator.py   one TURN = model <-> tools loop until it replies         |
 |     context.py  system prompt + CASE FILE (structured state) + recent messages    |
 |     registry.py validate args -> risk policy -> run tool -> audit -> result       |
 |     tools_case / tools_investigation / tools_fix / tools_product (26 tools)       |
 |        |                  |                         |                             |
 |        v                  v                         v                             |
 |   SQLite (db.py)     sandbox.py                knowledge.py                        |
 |   cases, messages,   prod copy (read-only),    policies, docs, past bugs, PRDs,    |
 |   facts, PRD+versions, workspaces per attempt, resolved cases, lessons; BM25 +     |
 |   decisions, conflicts, pytest runner, merge    optional embeddings, fused (RRF)   |
 |   approvals, tickets, (human only)                                                  |
 |   audit_log, llm_calls                                                              |
 |                                                                                    |
 |  follow-up worker (thread): due follow-ups -> agent turn; approval reminders;      |
 |  retry of failed turns                                                             |
 |  llm/openai_compat.py: Gemini / Groq / Ollama (free), rate limiting + retries      |
 |  events.py: in-process bus; db writes publish {kind, case_id} -> /api/events       |
 +------------------------------------------------------------------------------------+
```

Single process, single SQLite file, no framework beyond FastAPI. That is deliberate: every part of the
control flow fits on a screen and can be changed live (see section 10).

- **API:** `resolver/main.py` only wires middleware (request ids, security headers, a safe 500 response) and routers.
  The endpoints live in `resolver/api/`: `cases.py`, `hitl.py` (approvals, conflicts, tickets, notifications),
  `insights.py` (overview, analytics, metrics, recorded evals), `knowledge_api.py`, `admin.py` and `stream.py`
  (server-sent events). Request bodies are validated pydantic models with length limits and literal enums.
- **Web app:** `frontend/` is a React + TypeScript single-page app (Vite, Tailwind CSS, Radix primitives,
  TanStack Query). `npm run build` writes `frontend/dist`, which `resolver/web.py` serves with an SPA fallback.
  API routes are never shadowed. The app keeps no business logic: every action is an API call, so the server
  stays the only authority on permissions.
- **Live updates:** writes that matter (`db.audit`, `add_message`, `update_case`, `notify`) publish a change notice.
  `/api/events` drops notices for cases the user cannot see and batches the rest for 150 ms. The browser then
  invalidates exactly the affected queries. The stream carries no case data.

## 2. The agent loop (dynamic, not a hard-coded workflow)

A **turn** starts when something new happens on a case: a new request, a user reply, a human action
(approval, merge, ticket update, conflict resolution, feedback) or a due follow-up.

```
build context -> LLM(tools) -> [tool calls] -> execute each (validated, permission-checked, audited)
              ^                                  |
              +------ tool results --------------+        ... until the model replies with text
```

The model decides what to do and in which order: which questions to ask, what to investigate, whether
to classify now, fix, escalate, write a PRD or wait. The orchestrator only enforces:

| Concern | Mechanism |
|---|---|
| Runaway loops | step budget per turn (`MAX_AGENT_STEPS`, default 24). With 3 steps left the agent is told to wrap up. At the limit, one final call without tools forces a progress update, grounded in platform facts (test results, PRs) so it can't claim work it didn't do. The turn then continues automatically for up to `MAX_CONTINUATIONS` (2) more rounds. Only if the model stops responding is the case flagged `needs_human` and the PM notified |
| Time | wall-clock budget per turn (`MAX_TURN_SECONDS`, default 900 s) on top of the step budget |
| Repetition | identical tool call (same arguments in canonical form, so reordered keys count as the same) more than twice in a turn is refused with guidance |
| Concurrency | per-case lock: one turn at a time; input arriving mid-turn triggers another turn afterwards. Human decisions (approvals, conflicts) and due follow-ups are claimed with compare-and-set updates, so two people or workers acting at once cannot both win |
| Model failure | retries with backoff in the adapter. If they are exhausted, input is kept, the case is marked `pending_retry`, the user is told, and the worker retries with exponential back-off (1, 2, 4 ... 60 min, or the provider's retry-after). Errors retrying cannot fix (bad key, unknown model) are not retried automatically; an admin is notified |
| Claims about work | after fix work, one extra call checks the reply against what the platform recorded (attempts, test results, PRs, escalations) and corrects contradictions (`FACT_CHECK_REPLIES`) |
| Malformed output | invalid JSON args, unknown tools and schema violations go back to the model as tool errors, so it self-corrects |
| Empty answers | one extra call without tools to obtain the reply |

## 3. Context management across conversations

Replaying full tool transcripts every turn is expensive and grows without bound. Instead each turn
gets:

1. **System prompt** (static): behaviour, classification rules, bug/config/product paths, ownership.
2. **Case file**, rebuilt every turn from persistent state ([context.py](../resolver/agent/context.py)):
   requester and participants, status, classification with history, **known facts with sources (agent memory)**,
   open questions, decisions (agreed = locked), conflicts, PRD outline, fix attempts, PRs, tickets,
   approvals, pending follow-ups, **retrieved knowledge** (with authority/status flags), **similar cases**,
   **relevant lessons from human corrections**, and the people directory.
3. **Recent conversation**: the last `HISTORY_MESSAGES` visible messages (users, agent, system events).

The agent writes its memory explicitly with `update_case_record` (facts with source, open questions, summary).
That is how it "remembers previous responses and avoids redundant questions": the facts are in front of it
every turn, marked "do not ask again". Multiple stakeholders can post on the same case. Each message is
attributed by name, title and role, so the agent can tell who said what.

You can see exactly what the model sees with **Overview > Agent's case file** in the case inspector (`GET /api/cases/{id}/context`).

## 4. Tools and the permission model

Every tool declares a risk level ([registry.py](../resolver/agent/registry.py)):

| Risk | Tools |
|---|---|
| read | search_knowledge, find_similar_cases, describe_database, query_database, read_logs, list_source_files, read_source_file, search_code, call_service_api, get_case_artifacts |
| case_write | update_case_record, set_classification, set_status, mark_duplicate, update_prd, record_decision, flag_conflict, schedule_followup |
| sandbox_write | propose_fix, run_tests, verify_fix (disabled entirely when `AUTOFIX_ENABLED=false`) |
| external_write | open_pull_request, escalate_to_engineering, request_approval, create_tickets, notify_stakeholder |

There is **no production-write tool**. Deploying a change, approving anything, resolving a conflict, or
closing a case are human actions behind RBAC.

### Guardrails enforced in code (not just asked for in the prompt)

| Rule | Where |
|---|---|
| DB access is a read-only connection, single SELECT/WITH, row cap, 3 s timeout | `query_database` |
| File access cannot escape the service directory | `sandbox.safe_path` |
| Fixes only for cases classified `bug` with at least `MIN_FIX_CONFIDENCE`; config/data/logs are protected paths, compared after normalising `./`, `..`, backslashes and case | `propose_fix`, `sandbox.normalize_rel` |
| Edits must match exactly once; failed edits don't consume an attempt | `sandbox.apply_edits` |
| Max fix attempts per case, then escalation is the only path | `propose_fix` |
| A regression test must exist and fail on the original code with an assertion (a crash or error proves nothing), and the same tests must pass, not skip, on the candidate; baseline tests cannot be edited, deleted or skipped | `run_tests`, `sandbox.regression_check` |
| Repair request (the sample's internal pull request) only when the platform recorded, for that attempt: tests passed, regression proven, and a passing `verify_fix` that is not stale (any later edit or a missing workspace makes it stale); one open request per case | `open_pull_request`, `tools_fix.repair_gate` |
| Outcome verification is computed by the platform, never reported by the model: the endpoint is replayed on a snapshot of the candidate for every date and portfolio and compared with `finance_ledger` (totals, counts) and the contract's channel split, then again on a changed dataset against the contract, and unrelated endpoints must not change. An empty or inconsistent reference, an empty domain, or a missing, truncated or malformed answer is an error, never a pass | `verify_fix`, `verification.verify_dashboard` |
| No automatic outcome check for the reported problem (`unsupported`): escalate at once, one ticket per case, attempt and workspace kept for a person to verify | `tools_fix._escalate_for_human_verification` |
| Escalation after the attempt budget, but not while a tested candidate is still waiting for verification | `tools_fix._auto_escalate_if_exhausted` |
| A merge is refused if production changed since the attempt's base (optimistic concurrency) | `sandbox.check_mergeable` |
| Agreed decisions cannot be overwritten (checked before anything else); contradiction means `flag_conflict`; each decision must cite a message from a person on the case | `record_decision` |
| PRD approval needs required sections and no open conflicts; it is bound to a fingerprint of the sections and agreed decisions | `request_approval`, `prd_fingerprint` |
| Any change to the PRD or its decisions supersedes a pending approval and invalidates an approved one | `refresh_prd_approvals` |
| Changes touching a compliance control (from policy front matter: `final_authority: compliance`, `controls:`) are approved by compliance, and only compliance resolves their conflicts | `request_approval`, `workflow.resolve_conflict` |
| Engineering tickets need an approval for the current fingerprint | `create_tickets` |
| Numbers in a PRD without a cited source are returned to the agent as `unsourced_numbers` | `update_prd` |
| "Resolved" needs a resolution, no open work, and the requester's confirmation in a message sent after the answer was delivered (or a human closing the case with a reason) | `set_status`, `workflow.confirm_resolution`, `workflow.close_case` |
| Human approvals are role-bound and checked against current blockers inside the same transaction as the state change | `workflow.decide_approval` |
| Material from other cases (knowledge, similar cases, duplicates) reaches the prompt only if every non-staff viewer of this case may see it; filtered before ranking | `access.py`, `knowledge.similar_cases` |

The prompt explains the *why*; the code guarantees the *what*. A model that ignores the prompt still
cannot cause a bad outcome. It gets an explanatory error and has to choose another path. The limit of this is
judgement: code can force the agent to check the outcome, but not to compare it with the right thing. Human review
of the pull request is the backstop for that. For the sample dashboard this limit was removed: `verify_fix` makes the
comparison itself instead of trusting the agent's choice.

### Running model-written code

`sandbox.run_tests` and `sandbox.preview_api` share one launcher (`_run_isolated`). It starts a child process with:
- an allow-listed environment (no API keys)
- its own process group, so a timeout kills the whole tree
- output capped at 200 KB
- CPU, memory and file-size limits on Linux/macOS

The **fix preview** runs the attempt's version of the service API against a private snapshot of the production
database, taken with the SQLite backup API. The agent sees what the fix would change before anyone merges it.
**Verification** (`verification.py`) uses the same launcher on a copy of the candidate and runs all its requests in
a few batch processes (one per dataset and code version), so checking 26 days × 4 portfolio views does not start a hundred subprocesses.
This isolation contains accidents, not attacks: the child runs as the same OS user. In public mode `_run_isolated`
refuses to run at all (the seed script uses an explicit `trusted_execution()` block). See [LIMITATIONS.md](LIMITATIONS.md).

## 5. State model

Everything is persisted in SQLite ([db.py](../resolver/db.py)): `cases` (status, classification + history,
facts, open questions, participants, flags), `messages` (visible timeline), `fix_attempts`, `pull_requests`,
`tickets`, `prds` + `prd_versions` (full snapshot per change, with the decisions at that time), `decisions`
(proposed/agreed/superseded, with who agreed), `conflicts`, `approvals`, `followups`, `notifications`,
`knowledge`, `feedback`, `audit_log`, `llm_calls`, `faults`. Schema changes are additive migrations applied at
startup (`db.MIGRATIONS`, checked against `PRAGMA table_info`), so an existing database upgrades in place.

Case status is set by the agent (`set_status`) within guards. Typical paths:

- bug: `gathering_info -> investigating -> fixing -> awaiting_review -> (merge) -> awaiting_validation -> (requester confirms) -> resolved`, or `-> escalated`
- product: `gathering_info -> awaiting_approval (PRD) -> in_progress (tickets) -> awaiting_validation -> resolved`
- config: `investigating -> awaiting_approval / in_progress (config ticket) -> resolved`
- any: `-> duplicate`, `resolved/closed -> reopened` (the requester or staff, with a reason)

## 6. Human in the loop

| Human action | Effect | Then |
|---|---|---|
| Engineer approves PR merge | refused if production changed since the attempt's base; otherwise workspace files are copied into the prod sandbox ("deploy") and the PR is merged | agent verifies via API/DB and asks the requester to confirm |
| Engineer rejects PR | PR rejected with comment | agent revisits using the review comment |
| PM approves PRD | PRD `approved`, versioned | agent creates engineering tickets |
| PM / Compliance resolves conflict | keep existing, accept new, or a custom statement; the old decision is superseded, never deleted | agent updates PRD and informs both stakeholders |
| Engineer/PM updates ticket | status/blocker recorded | on blocked/done, agent chases or validates |
| Anyone gives feedback | classification correction or "reply was wrong", stored as a **lesson** | agent re-plans; future similar cases see the lesson |

## 7. Knowledge and continuous learning

[knowledge.py](../resolver/knowledge.py) indexes `knowledge_base/*.md` (with front matter: kind, authority,
status, superseded_by, updated) and items learned at runtime:

- **Previously resolved bugs / historical PRDs / product docs / org rules**: seeded markdown.
- **Resolved cases**: written automatically when a case is resolved (problem, category, resolution).
- **Duplicates and recurring issues**: `find_similar_cases` plus similar cases shown in every case file; `mark_duplicate` links requesters to the original case.
- **Incorrect AI decisions**: human feedback becomes a `lesson` item (authority above docs), injected into the case file of similar future cases.
- **Conflicting or outdated information**: every result carries kind, authority, status and date; superseded items are shown but flagged and demoted. The prompt says policy > lesson > doc > case, and newer > older, and asks the agent to state which source it relied on.

**Ranking.** `knowledge.search` ranks by BM25. When `EMBEDDINGS_ENABLED=true` it also embeds the query and
documents through the provider's OpenAI-compatible `/embeddings` endpoint, caching document vectors in SQLite by
content hash. The two rankings are combined with reciprocal rank fusion, then adjusted for authority and
supersession. Any embedding failure falls back to keywords and starts a 5-minute cooldown. Each result reports
its signals (keyword rank, BM25, semantic rank and similarity, matched terms), and so does the Knowledge page.
**Duplicate detection** uses TF-IDF cosine over each case's request, summary and resolution, so the threshold is
stable: at 0.3 or above a case is shown as a *likely duplicate* with the shared terms, and the agent decides.

## 8. Observability and auditability

- `audit_log`: every tool call (args, truncated result, ok, latency), status change, reclassification, decision, approval, merge, RBAC denial, fault toggle, turn start/end, LLM error.
- `llm_calls`: tokens in/out, latency, estimated cost (`LLM_COST_PER_MTOK_*`), failures, per case and turn.
- `metrics.turn_summaries`: per turn, the trigger, duration, tools used, tool and model errors, tokens, cost and whether the step budget ran out.
- Every API response carries an `X-Request-ID`, and the server logs one line per API call.
- UI: the **Activity** tab (turn timeline with each tool call's input, output, risk and latency), the **Analytics**
  page (outcomes, autonomous and escalation rates, latency distribution, tool reliability, cost by case, recorded
  evaluation runs, CSV/JSON export) and **Admin** (filterable, paginated audit log; system health; role matrix).
  Only recorded actions and evidence are shown. The model's private reasoning is not stored.

## 9. Latency and cost

- Structured case file instead of transcript replay keeps per-turn input bounded.
- Deterministic retrieval (knowledge, similar cases, lessons) is pushed into the context, which saves tool round trips.
- Tool results are truncated (`TOOL_RESULT_MAX_CHARS`); SQL is row-capped and the tool asks for aggregates.
- The client-side rate limiter keeps free tiers from returning 429s, and the backoff honours `retry-after`.
- Follow-up reminders are deterministic (no LLM); the LLM is only invoked when a decision is needed.
- Cost is tracked per call, with the number of HTTP attempts, so retries count against the rolling 24-hour call and
  token budgets (`LLM_DAILY_CALL_BUDGET`, `LLM_DAILY_TOKEN_BUDGET`). An optional same-provider `LLM_FALLBACK_MODEL`
  answers when the main model is rate-limited or down; those calls are logged with a `:fallback` purpose.
- `python -m evals.measure` summarises the recorded runs offline (median 8.6k prompt tokens and 7 s per call; tool
  specs about 4.9k tokens). No prompt was shortened, because the effect on accuracy could not be measured without live
  runs.

## 10. Changing a core workflow (live-modification guide)

| Change | Where |
|---|---|
| Add a guard (e.g. PRs need a regression test file) | the tool function in `agent/tools_fix.py` (`open_pull_request`): raise `ToolError` with guidance |
| Add an approval step (e.g. Compliance must approve any dialer change) | `APPROVER_FOR` in `tools_product.py` and the side effect in `workflow.decide_approval` |
| New tool / integration (e.g. real Jira) | add a `@tool` function; it is automatically exposed, validated and audited |
| Change agent behaviour or priorities | `agent/prompts.py` |
| Change what the agent remembers or sees | `agent/context.py` (`render_case_file`) |
| New role or permission | `ROLE_PERMISSIONS` in `auth.py` |
| New failure to inject | `FAULTS` in `resolver/api/admin.py` + a `db.fault_enabled(...)` check where it applies |
| New API endpoint | the matching router in `resolver/api/`; reuse `User` and `visible_case` from `deps.py` for permissions |
| New screen or panel | `frontend/src/pages/` or `frontend/src/components/case/`; add the call to `lib/api.ts` and the shape to `lib/types.ts` |
| Something new should update live | publish from the write path (`events.publish(kind, case_id)`) and map the kind to query keys in `frontend/src/lib/realtime.tsx` |
