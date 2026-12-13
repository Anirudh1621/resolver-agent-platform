# Architecture

## 1. Shape of the system

```
 Business user / PM / Engineer / Compliance (browser UI, role selected per user)
        |  REST (FastAPI)                                 ^ notifications, timeline events
        v                                                 |
 +--------------------------- resolver ---------------------------------------------+
 |  workflow.py  human actions: create case, reply, approve/reject, merge PR,       |
 |               resolve conflict, update ticket, feedback -> lesson; RBAC checks   |
 |        |  every human action posts an event and wakes the agent                   |
 |        v                                                                          |
 |  agent/orchestrator.py   one TURN = model <-> tools loop until it replies         |
 |     context.py  system prompt + CASE FILE (structured state) + recent messages    |
 |     registry.py validate args -> risk policy -> run tool -> audit -> result       |
 |     tools_case / tools_investigation / tools_fix / tools_product (25 tools)       |
 |        |                  |                         |                             |
 |        v                  v                         v                             |
 |   SQLite (db.py)     sandbox.py                knowledge.py                        |
 |   cases, messages,   prod copy (read-only),    policies, docs, past bugs, PRDs,    |
 |   facts, PRD+versions, workspaces per attempt, resolved cases, lessons; TF-IDF     |
 |   decisions, conflicts, pytest runner, merge    retrieval with authority/status    |
 |   approvals, tickets, (human only)                                                  |
 |   audit_log, llm_calls                                                              |
 |                                                                                    |
 |  follow-up worker (thread): due follow-ups -> agent turn; approval reminders;      |
 |  retry of failed turns                                                             |
 |  llm/openai_compat.py: Gemini / Groq / Ollama (free), rate limiting + retries      |
 +------------------------------------------------------------------------------------+
```

Single process, single SQLite file, no framework beyond FastAPI. That is deliberate: every part of the
control flow fits on a screen and can be changed live (see section 10).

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
| Repetition | identical tool call (same args) more than twice in a turn is refused with guidance |
| Concurrency | per-case lock: one turn at a time; input arriving mid-turn triggers another turn afterwards |
| Model failure | retries with backoff in the adapter; if they are exhausted, input is kept, the case is marked `pending_retry`, the user is told, and the follow-up worker retries |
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

You can see exactly what the model sees with **Overview > Show the agent's case file** (`GET /api/cases/{id}/context`).

## 4. Tools and the permission model

Every tool declares a risk level ([registry.py](../resolver/agent/registry.py)):

| Risk | Tools |
|---|---|
| read | search_knowledge, find_similar_cases, describe_database, query_database, read_logs, list_source_files, read_source_file, search_code, call_service_api, get_case_artifacts |
| case_write | update_case_record, set_classification, set_status, mark_duplicate, update_prd, record_decision, flag_conflict, schedule_followup |
| sandbox_write | propose_fix, run_tests (disabled entirely when `AUTOFIX_ENABLED=false`) |
| external_write | open_pull_request, escalate_to_engineering, request_approval, create_tickets, notify_stakeholder |

There is **no production-write tool**. Deploying a change, approving anything, resolving a conflict, or
closing a case are human actions behind RBAC.

### Guardrails enforced in code (not just asked for in the prompt)

| Rule | Where |
|---|---|
| DB access is a read-only connection, single SELECT/WITH, row cap, 3 s timeout | `query_database` |
| File access cannot escape the service directory | `sandbox.safe_path` |
| Fixes only for cases classified `bug`; config/data/logs are protected paths | `propose_fix` |
| Edits must match exactly once; failed edits don't consume an attempt | `sandbox.apply_edits` |
| Max fix attempts per case, then escalation is the only path | `propose_fix` |
| PR only from an attempt whose tests passed; one open PR per case | `open_pull_request` |
| Agreed decisions cannot be overwritten; contradiction means `flag_conflict` | `record_decision` |
| PRD approval needs required sections and no open conflicts | `request_approval` |
| Editing an approved PRD returns it to draft (re-approval needed) | `update_prd` |
| Engineering tickets need an approved PRD | `create_tickets` |
| "Resolved" needs a resolution and no open PRs, pending approvals or unfinished tickets | `set_status` |
| Human approvals are role-bound (requested role or admin) | `workflow.decide_approval` |

The prompt explains the *why*; the code guarantees the *what*. A model that ignores the prompt still
cannot cause a bad outcome. It gets an explanatory error and has to choose another path.

## 5. State model

Everything is persisted in SQLite ([db.py](../resolver/db.py)): `cases` (status, classification + history,
facts, open questions, participants, flags), `messages` (visible timeline), `fix_attempts`, `pull_requests`,
`tickets`, `prds` + `prd_versions` (full snapshot per change, with the decisions at that time), `decisions`
(proposed/agreed/superseded, with who agreed), `conflicts`, `approvals`, `followups`, `notifications`,
`knowledge`, `feedback`, `audit_log`, `llm_calls`, `faults`.

Case status is set by the agent (`set_status`) within guards. Typical paths:

- bug: `gathering_info -> investigating -> fixing -> awaiting_review -> (merge) -> awaiting_validation -> resolved`, or `-> escalated`
- product: `gathering_info -> awaiting_approval (PRD) -> in_progress (tickets) -> awaiting_validation -> resolved`
- config: `investigating -> awaiting_approval / in_progress (config ticket) -> resolved`
- any: `-> duplicate`, `resolved -> reopened`

## 6. Human in the loop

| Human action | Effect | Then |
|---|---|---|
| Engineer approves PR merge | workspace files are copied into the prod sandbox ("deploy"), PR merged | agent verifies via API/DB and asks the requester to confirm |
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

## 8. Observability and auditability

- `audit_log`: every tool call (args, truncated result, ok, latency), status change, reclassification, decision, approval, merge, RBAC denial, fault toggle, turn start/end, LLM error.
- `llm_calls`: tokens in/out, latency, estimated cost (`LLM_COST_PER_MTOK_*`), failures, per case and turn.
- UI: **Activity** tab (per-case trace), **Metrics** page (p50/p95 latency, tokens, cost, tool error rate, re-classifications, step-budget exhaustion, human corrections), **Admin** audit tail.

## 9. Latency and cost

- Structured case file instead of transcript replay keeps per-turn input bounded.
- Deterministic retrieval (knowledge, similar cases, lessons) is pushed into the context, which saves tool round trips.
- Tool results are truncated (`TOOL_RESULT_MAX_CHARS`); SQL is row-capped and the tool asks for aggregates.
- The client-side rate limiter keeps free tiers from returning 429s, and the backoff honours `retry-after`.
- Follow-up reminders are deterministic (no LLM); the LLM is only invoked when a decision is needed.
- Cost is tracked per call. On a paid tier the same metrics show $/case.

## 10. Changing a core workflow (live-modification guide)

| Change | Where |
|---|---|
| Add a guard (e.g. PRs need a regression test file) | the tool function in `agent/tools_fix.py` (`open_pull_request`): raise `ToolError` with guidance |
| Add an approval step (e.g. Compliance must approve any dialer change) | `APPROVER_FOR` in `tools_product.py` and the side effect in `workflow.decide_approval` |
| New tool / integration (e.g. real Jira) | add a `@tool` function; it is automatically exposed, validated and audited |
| Change agent behaviour or priorities | `agent/prompts.py` |
| Change what the agent remembers or sees | `agent/context.py` (`render_case_file`) |
| New role or permission | `ROLE_PERMISSIONS` in `auth.py` |
| New failure to inject | `FAULTS` in `main.py` + a `db.fault_enabled(...)` check where it applies |
