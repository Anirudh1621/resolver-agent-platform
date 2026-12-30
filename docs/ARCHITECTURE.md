# Architecture

## 1. Shape of the system

```
 Business user / PM / Engineer / Compliance (React web app: a registered account or a demo persona)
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
 |     tools_case / tools_investigation / tools_fix / tools_product (28 tools)       |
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
| Runaway loops | step budget per turn (`MAX_AGENT_STEPS`, default 24). With 3 steps left the agent is told to wrap up. At the limit, one final call without tools forces a progress update, grounded in platform facts (test results, PRs) so it can't claim work it didn't do. The turn then continues automatically for up to `MAX_CONTINUATIONS` (2) more rounds, also after an answer without text. Only if the model stops responding, or stays silent in the last round, is the case flagged `needs_human` and the PM notified |
| Answers without text, forgotten steps | one more step per round to correct an empty answer, and one if a verified repair is not submitted; both count against the step budget. A refused action and an undecided duplicate are brought up once each, inside an existing tool result |
| Time | wall-clock budget per turn (`MAX_TURN_SECONDS`, default 900 s) on top of the step budget |
| Repetition | identical tool call (same arguments in canonical form, so reordered keys count as the same) more than twice in a turn is refused with guidance |
| Concurrency | per-case lock: one turn at a time; input arriving mid-turn triggers another turn afterwards. Human decisions (approvals, conflicts) and due follow-ups are claimed with compare-and-set updates, so two people or workers acting at once cannot both win |
| Model failure | retries with backoff in the adapter. If they are exhausted, input is kept, the case is marked `pending_retry`, the user is told, and the worker retries with exponential back-off (1, 2, 4 ... 60 min, or the provider's retry-after). Errors retrying cannot fix (bad key, unknown model) are not retried automatically; an admin is notified |
| Claims about work | code compares every reply, notification, ticket and approval text with the records ([claims.py](../resolver/claims.py)). A contradiction or technical language for a business user gets one rewrite; if it is still wrong, the reply is replaced by one built from the records. That something works again may only be said after a passed live check, a finished ticket or the requester's confirmation; a reply on an unsolved problem that does not say so gets the recorded step added. After fix work an extra model call also looks for subtler contradictions (`FACT_CHECK_REPLIES`) |
| Promised updates | if an update was promised or a person must act, and no check is scheduled, the platform schedules one (`AUTO_FOLLOWUP_HOURS`). After 3 automatic checks without human activity it tells the product manager and stops |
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

Between rounds the model loses its raw tool results, so [findings.py](../resolver/findings.py) keeps up to 16 short notes per
case. They hold no personal data and disappear when the production data or code they describe changes.

You can see exactly what the model sees with **Overview > Agent's case file** in the case inspector (`GET /api/cases/{id}/context`).

## 4. Tools and the permission model

Every tool declares a risk level ([registry.py](../resolver/agent/registry.py)):

| Risk | Tools |
|---|---|
| read | search_knowledge, find_similar_cases, describe_database, query_database, read_logs, list_source_files, read_source_file, search_code, call_service_api, get_case_artifacts |
| case_write | update_case_record, set_classification, set_status, mark_duplicate, dismiss_duplicate, update_prd, record_decision, flag_conflict, schedule_followup |
| sandbox_write | propose_fix, run_tests, correct_test, verify_fix (disabled entirely when `AUTOFIX_ENABLED=false`) |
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
| Existing tests and test configuration cannot change; a case may correct only its own crashed test, twice, and must keep every check and the values that feed it | `integrity.correction_problems`, `correct_test` |
| A very likely duplicate is linked, or set aside with a confirmed difference, before a repair is proposed, submitted or merged. The agent's word is not enough: the people on the case described the difference, or a product manager, engineer or administrator confirms it on the case page | `tools_case.require_duplicate_answer`, [duplicates.py](../resolver/duplicates.py), [difference.py](../resolver/difference.py), `workflow.decide_duplicate` |
| While a problem is unsolved, a sentence for the requester that could be read as a result is rewritten or taken out. What it says is judged before its form: a request, a plan or a description of a calculation does not excuse an outcome. A statement about the reported thing is also set against the report: universal, enabling, permitting and changed statements are outcomes unless they repeat the fault, are limited to a part or are said with care (D73). When a sentence is taken out, advice from the records is added. Before a case is classified, outcomes alone are checked | `claims.check(for_reader=True)`, [statements.py](../resolver/statements.py), [outcomes.py](../resolver/outcomes.py) |
| A requester sees which steps the agent took, not the wording that was checked and taken out (drafts, removed sentences, raw texts given to writing tools). Staff see both | `presentation.View.activity` |
| One view decides what each reader sees, whenever a page, report or case file is made. Staff get the records as stored. A requester gets the recorded status of each repair attempt and request instead of the technical proposal, and every other model text (summary, classification, facts, ticket and approval texts, follow-up reasons, timeline notes, results of writing tools) as a reply would show it. The activity shows a requester what was read, not code or the output of an undeployed repair; engineering and escalation tickets show their state. Follow-ups are never dropped. Nothing stored changes, so records of older versions are covered too | [presentation.py](../resolver/presentation.py), used by `api/cases`, `api/hitl`, `api/insights` and `context.render_case_file(view=...)` |
| An amount offered as exact, correct or final needs an observation of it: the same value, from the source the sentence names, for its day and code, still current (live readings only after the last deployment or reset; the newest reading of a figure). "Correct" needs the ledger, measured. A person's figure counts as what they saw. Reading tools store their observations with the audit row | [evidence.py](../resolver/evidence.py), `claims._unsupported_amount`, `registry` |
| A reset of the sample service marks deployed repairs as reverted and withdraws the confirmation question in the same transaction | `delivery.reset_production` |
| After a reset, a resolved or closed case keeps its status and confirmation as history; its status box and an event note say that the repair is not installed now | `delivery._revert_deployed`, `claims.status_items` |
| The repair progress shown on the case page and in the exported report (tests, outcome check, review, deployment, live check) is computed from the records of the newest attempt and its own pull request only. An older passing deployment never counts for a newer attempt; a failed or unfinished outcome check is shown as needing attention, not as waiting; a reset, an interrupted deployment or a reopened problem replaces an earlier success. The recorded lines next to it leave out what the card already shows | `repair_status.project`, `claims.status_items` |
| Optional strict mode (`RECORD_ONLY_BUGS=true`, off by default): for an open problem (a classified bug, a measured difference, a repair attempt, or an unclassified complaint), the final reply to a business user is the recorded progress alone (the progress card, or the recorded step when there is no card) and no model draft is copied into it. It also drops the model's questions and findings, which is why it is off by default | `orchestrator._review_reply` |
| A failing existing test is also run on the unchanged code, so its cause is not guessed | `run_tests`, `sandbox.without_the_repair` |
| "Agreed" needs the person's own words to confirm the statement; otherwise they are asked in the app | `decisions.judge`, `workflow.confirm_decision` |
| Settings approvals state the exact old and new value, go to the owner named by the policy, and are refused if the setting changed | `config_changes.py`, `workflow.approval_blockers` |
| Write tools refuse unknown arguments instead of dropping them | `registry.unknown_arguments` |
| A regression test must exist and fail on the original code with an assertion (a crash or error proves nothing), and the same tests must pass, not skip, on the candidate; baseline tests cannot be edited, deleted or skipped | `run_tests`, `sandbox.regression_check` |
| Repair request (the sample's internal pull request) only when the platform recorded, for that attempt: tests passed, regression proven, and a passing `verify_fix` that is not stale (any later edit or a missing workspace makes it stale); one open request per case | `open_pull_request`, `tools_fix.repair_gate` |
| Outcome verification is computed by the platform, never reported by the model: the endpoint is replayed on a snapshot of the candidate for every date and portfolio and compared with `finance_ledger` (totals, counts) and the contract's channel split, then again on a changed dataset against the contract, and unrelated endpoints must not change. An empty or inconsistent reference, an empty domain, or a missing, truncated or malformed answer is an error, never a pass | `verify_fix`, `verification.verify_dashboard` |
| An answer about a day or portfolio that has no records is labelled as missing data in the tool result (an empty SQL answer too), and a reply cannot present those zeros as a fault, also when it leaves out the day or the portfolio; a zero seen with data for what the reply names is kept. A linked duplicate promises only what the platform sends: one message when the case it is linked to is resolved or closed | `tools_investigation._coverage_note`, `verification.data_coverage`, `claims._empty_result_problem`, `claims.check` |
| Who is signed in: an account by its session cookie (only a hash is stored; a change needs the app's own header), a demo persona by its id. The persona header never opens an account, and no demo persona, whatever its role, sees or changes a registered person's case, records or account; only a registered administrator manages accounts | `auth.current_user`, `auth.can_view_case`, `auth.private_case`, `accounts`, `api/limits.py` |
| No automatic outcome check for the reported problem (`unsupported`): escalate at once, one ticket per case, attempt and workspace kept for a person to verify | `tools_fix._escalate_for_human_verification` |
| Escalation after the attempt budget, but not while a tested candidate is still waiting for verification | `tools_fix._auto_escalate_if_exhausted` |
| A merge is refused if production changed since the attempt's base (optimistic concurrency) | `sandbox.check_mergeable` |
| A deployment is recoverable, not atomic: a failed copy is rolled back, and if the process stops in between, files can be partly updated until the next start or the worker finishes or undoes it from the plan. The plan (every file before and after) is saved with the approval, and the next start or the worker compares production with it. Content the plan does not know is never overwritten: the deployment is `recovery_required`, and no other repair can be prepared or deployed until an engineer has settled it | `delivery.begin`, `delivery.install`, `delivery.recover`, `sandbox.undo_deployment` |
| A repair that was rejected, closed or never deployed cannot be confirmed. An answer without the repair has to be stated (`instead_of_repair`) and is shown to the requester | `delivery.undelivered`, `delivery.blockers`, `set_status`, `workflow.confirm_resolution` |
| After a merge the platform repeats the outcome check on the live service. Only a passed check, with no other open work, moves the case to `awaiting_validation`; until then nobody can confirm or resolve it | `delivery.check_live`, `delivery.advance`, `delivery.blockers` |
| Agreed decisions cannot be overwritten (checked before anything else); contradiction means `flag_conflict`; each decision must cite a message from a person on the case | `record_decision` |
| PRD approval needs required sections and no open conflicts; it is bound to a fingerprint of the sections and agreed decisions | `request_approval`, `prd_fingerprint` |
| Any change to the PRD or its decisions supersedes a pending approval and invalidates an approved one | `refresh_prd_approvals` |
| Changes touching a compliance control (from policy front matter: `final_authority: compliance`, `controls:`) are approved by compliance, and only compliance resolves their conflicts | `request_approval`, `workflow.resolve_conflict` |
| Engineering tickets need an approval for the current fingerprint | `create_tickets` |
| Numbers in a PRD without a cited source are returned to the agent as `unsourced_numbers` | `update_prd` |
| A requester's case is resolved only when they confirm: with the button, or with a message that plainly says it is solved. A refusal, question, doubt, condition, thanks, or a "yes" that was taken back or belongs to another question leaves the case open. Staff can close a case with a reason, and own the cases they raise | `confirmation.judge`, `confirmation.complete`, `workflow.close_case` |
| A confirmation belongs to one answer and one repair, saved when the requester is asked. That answer becomes the resolution, the timeline entry and the knowledge entry, whatever the agent writes later. Another answer or a newer repair needs a new request, and a page that still shows an older answer cannot confirm the new one | `delivery.proposal`, `confirmation.asked` |
| Clicks and typed replies carry the version of the answer that was on the page. A reply about an older answer is kept, but confirms nothing. A click without a version counts only if there was a single answer, saved with the question | `confirmation.complete`, `workflow.post_message` |
| Checks and updates of a confirmation are one transaction. A confirmed case can only be taken up again by reopening it. That ends the confirmation and withdraws the published solution | `confirmation.complete`, `confirmation.settled`, `db.update_case` |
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
refuses user- or model-written code; only the built-in example seeding runs its fixed, predefined code inside an
explicit `trusted_execution()` block. See [LIMITATIONS.md](LIMITATIONS.md).

## 5. State model

Everything is persisted in SQLite ([db.py](../resolver/db.py)): `cases` (status, classification + history,
facts, open questions, participants, flags), `messages` (visible timeline), `fix_attempts`, `pull_requests`,
`tickets`, `prds` + `prd_versions` (full snapshot per change, with the decisions at that time), `decisions`
(proposed/agreed/superseded, with who agreed), `conflicts`, `approvals`, `followups`, `notifications`,
`knowledge`, `feedback`, `duplicate_checks`, `findings`, `deployments`, `audit_log`, `llm_calls`, `faults`. Schema changes are additive migrations applied at
startup (`db.MIGRATIONS`, checked against `PRAGMA table_info`), so an existing database upgrades in place.

Case status is set by the agent (`set_status`) within guards, except after a decision on a repair request: the platform records
that outcome itself ([delivery.py](../resolver/delivery.py)), so it does not depend on the model's next answer. Typical paths:

- bug: `gathering_info -> investigating -> fixing -> awaiting_review -> (merge) deployed -> (live check passes) awaiting_validation -> (requester confirms) -> resolved`, or `-> escalated`
- repair rejected: `awaiting_review -> fixing`; deployment failed or cut off: stays `awaiting_review`, and the engineer can approve again once production is one complete version
- sample service reset: `deployed / awaiting_validation -> fixing`; the repair request becomes `reverted` (its live check and history stay) and has to be deployed again
- product: `gathering_info -> awaiting_approval (PRD) -> in_progress (tickets) -> awaiting_validation -> resolved`
- config: `investigating -> awaiting_approval / in_progress (config ticket) -> resolved`
- any: `-> duplicate`, `resolved/closed -> reopened` (the requester or staff, with a reason)

## 6. Human in the loop

| Human action | Effect | Then |
|---|---|---|
| Engineer approves PR merge | refused if production changed since the attempt's base; otherwise workspace files are copied into the prod sandbox ("deploy"), the PR is merged and the case is `deployed` | the platform checks the live service. Passed and nothing else open: `awaiting_validation`, and the requester is notified. The agent is woken afterwards and explains the result |
| Engineer presses **Check production again** after a deployment that was cut off | complete new version: the repair counts as deployed; no file of it left: the approval waits again; anything else: still needs recovery | as after an approval, or the engineer can approve again |
| Engineer presses **Check again** | the live check runs once more (possible until it has passed) | as above. The worker also repeats a check that could not run, up to three tries in total |
| Engineer rejects PR | PR rejected with comment, case back to `fixing` | agent revisits using the review comment |
| PM approves PRD | PRD `approved`, versioned | agent creates engineering tickets |
| PM / Compliance resolves conflict | keep existing, accept new, or a custom statement; the old decision is superseded, never deleted | agent updates PRD and informs both stakeholders |
| Engineer/PM updates ticket | status/blocker recorded; if a deployed repair was only waiting for this ticket, the requester is asked to confirm | on blocked/done, agent chases or validates |
| Anyone gives feedback | classification correction or "reply was wrong", stored as a **lesson** | agent re-plans; future similar cases see the lesson |

## 7. Knowledge and continuous learning

[knowledge.py](../resolver/knowledge.py) indexes `knowledge_base/*.md` (with front matter: kind, authority,
status, superseded_by, updated) and items learned at runtime:

- **Previously resolved bugs / historical PRDs / product docs / org rules**: seeded markdown.
- **Resolved cases**: written automatically when a case is resolved (problem, category and the complete confirmed answer).
- **Duplicates and recurring issues**: `find_similar_cases` plus similar cases shown in every case file; `mark_duplicate` links requesters to the original case.
- **Incorrect AI decisions**: human feedback becomes a `lesson` item (authority above docs), injected into the case file of similar future cases.
- **Conflicting or outdated information**: every result carries kind, authority, status and date; superseded items are shown but flagged and demoted. The prompt says policy > lesson > doc > case, and newer > older, and asks the agent to state which source it relied on.

**Shortening.** Items are stored completely. In prompts and lists they are shortened by `knowledge.excerpt`: the beginning and the end stay, and the text says how
many characters are missing. The agent reads a whole item with `search_knowledge` and `item_id`, under the same access rules as a search. Very long items come in parts that join up exactly.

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
- For long source lines, `read_source_file` accepts a one-based `start_column` for the requested `start_line`.
  Keep the same `attempt_id` when reading a proposal. Search previews report the first matching column on long lines.
- Tool results stay within `TOOL_RESULT_MAX_CHARS`. Structured ones remain valid JSON with every field (`registry.fit`); long items and source files come in pages that say where to go on; SQL is row-capped and the tool asks for aggregates.
- The client-side rate limiter keeps free tiers from returning 429s, and the backoff honours `retry-after`.
- Follow-up reminders are deterministic (no LLM); the LLM is only invoked when a decision is needed.
- Cost is tracked per call, with the number of HTTP attempts, so retries count against the rolling 24-hour call and
  token budgets (`LLM_DAILY_CALL_BUDGET`, `LLM_DAILY_TOKEN_BUDGET`), which are checked again before every retry. An optional same-provider `LLM_FALLBACK_MODEL`
  answers when the main model is rate-limited or down; those calls are logged with a `:fallback` purpose.
- `python -m evals.measure` summarises the recorded runs offline (median 8.6k prompt tokens and 7 s per call; tool
  specs about 4.9k tokens at that time). Tools are now offered by stage: an estimated 7% less text on the first step of a new
  case and 9% more in the repair stage (counted from the tool specifications offered at each stage). The effect on speed is not measured.

## 10. Changing a core workflow (live-modification guide)

| Change | Where |
|---|---|
| Add a guard (e.g. PRs need a regression test file) | the tool function in `agent/tools_fix.py` (`open_pull_request`): raise `ToolError` with guidance |
| Add an approval step (e.g. Compliance must approve any dialer change) | `APPROVER_FOR` in `tools_product.py` and the side effect in `workflow.decide_approval` |
| New tool / integration (e.g. real Jira) | add a `@tool` function; it is automatically exposed, validated and audited |
| Change agent behaviour or priorities | `agent/prompts.py` |
| Change what the agent remembers or sees | `agent/context.py` (`render_case_file`) |
| New role or permission | `ROLE_PERMISSIONS` in `auth.py` |
| Single sign-on (for example Google) | a sign-in route in `api/accounts_api.py` that calls `accounts.start_session` for the verified email |
| New failure to inject | `FAULTS` in `resolver/api/admin.py` + a `db.fault_enabled(...)` check where it applies |
| New API endpoint | the matching router in `resolver/api/`; reuse `User` and `visible_case` from `deps.py` for permissions |
| New screen or panel | `frontend/src/pages/` or `frontend/src/components/case/`; add the call to `lib/api.ts` and the shape to `lib/types.ts` |
| Something new should update live | publish from the write path (`events.publish(kind, case_id)`) and map the kind to query keys in `frontend/src/lib/realtime.tsx` |
