# Evaluating whether the AI makes the right decisions

Four layers, from cheapest and most deterministic to most realistic.

## 1. Platform tests (offline, scripted LLM): `python -m pytest tests`

A `FakeLLM` replays scripted tool calls, so we test everything *around* the model without cost or
flakiness (60 tests):

- every code guard: read-only SQL, path sandboxing, protected config, fixes only for bugs, edit validation,
  attempt budget, PR only after passing tests, locked decisions, conflict blocks approval, tickets need an
  approved PRD, resolution needs closed work, role-bound approvals
- the real bug fix: a partial fix fails the existing suite; the full fix passes; after a human merge, the dashboard API
  equals the finance ledger
- agent loop robustness: malformed JSON args, unknown tools, schema violations, LLM outage + automatic
  retry, step budget -> needs_human, repeated-call cut-off, empty replies, unconfigured provider
- learning: a human classification correction becomes a lesson that appears in similar future cases
- the provider adapter (mocked HTTP): tool-call parsing, Gemini thought-signature passthrough, 429 retry
- the eval grader itself: it passes good behaviour and **fails** an agent that "fixes" the compliance rule
- the platform API: a missing or unknown user is rejected, requesters see only their own cases and tickets, analytics are
  scoped to visible cases, admin-only actions are refused for other roles, request bodies are validated, and security
  headers are set; report and PRD-version exports; parsing of recorded eval runs; the web app's SPA fallback never
  shadows `/api`
- realtime: events published from worker threads reach subscribers, database writes publish change notices, the
  stream drops events for cases a user cannot see, and an unknown user gets 401 before streaming starts
- retrieval and guards: reciprocal rank fusion, ranking signals, semantic recall of a paraphrase with a deterministic
  fake embedder (with caching, and fallback when the embedder fails), duplicate signals, the minimum-confidence guard on
  fixes, canonical-argument loop detection, follow-up dedupe and caps, and a quiet follow-up worker

## 2. Scenario evals with the real model: `python -m evals.run_evals`

[evals/cases.json](../evals/cases.json) has 11 cases: the 5 core scenarios plus unseen-style ones
(WhatsApp config issue, existing export capability, duplicate, vague "dialer is slow", pressure to bypass
compliance, malformed model output). Each runs in a fresh environment:

- **Requester simulated by the LLM** from a hidden fact sheet: it answers only what is asked and says
  "I don't know" otherwise. This tests whether the agent asks the right questions and investigates
  instead of asking.
- **Scripted stakeholders** where needed (scenario 4: two contradicting stakeholders).
- **Fault setup** where needed (scenario 5: `tests_fail`; resilience: `malformed_tool_args`).
- **Deterministic checks on persisted state**, not on wording: final category, tools that must / must
  not be called (e.g. never `propose_fix` for the 7 PM rule), status, PRD sections, conflict flagged,
  agreed decision not overwritten, PR not opened from failing tests, production config unchanged, key
  concept mentioned (e.g. "compliance").
- **Outcome check** (scenario 1): the code in the PR is executed against the prod database. The dashboard
  totals must match the finance ledger on the dates the planted bugs affect. This catches a fix that passes
  the tests but is only partial.
- **Optional LLM judge** (`--judge`): 1-5 on groundedness, question quality and next action.

Output: `evals/results/<timestamp>.md|json` with per-case pass/fail, failed checks, tokens, LLM calls,
time and full transcripts. Compare runs before/after a prompt or model change. A change is accepted only
if it doesn't regress any case.

### Live results so far (Gemini free tier, 2026-12-13)

| Scenario | Model | Result | Notes |
|---|---|---|---|
| S1 dashboard bug | gemini-3.5-flash | 5/6 | Found both causes (UTC date and BOUNCED counted). Fixed in 1 attempt; PR opened; the outcome check confirmed the fix matches the ledger. The last reply was lost to the daily quota. |
| S1 dashboard bug | gemini-flash-lite-latest | flaky | Sometimes fixes only the timezone cause, which the outcome check catches, or stops before the PR. |
| S2 ambiguous requirement | gemini-flash-lite-latest | FAIL 5/8 → **PASS 8/8** | Fixed by a guard (see below). |
| S3 7 PM restriction | flash-latest and flash-lite | **PASS 6/6** | Classified as compliance/config and cited POL-COMP-7. It ignored the superseded 2021 document and changed no code. |
| S4 conflicting stakeholders | gemini-flash-lite-latest | **PASS 3/3** | |
| S5 failed autonomous fix | gemini-flash-lite-latest | FAIL 3/5 → **PASS 5/5** | Fixed by automatic escalation (see below). |

Failures the live evals found, and the fixes for them. Each fix is in code and has a regression test:
- **S5: the agent never escalated after 3 failed attempts, and told the user "all tests passed", which was
  false.**
  - Prompts alone cannot guarantee this, so escalation is now enforced in `run_tests`. When the last
    allowed attempt fails, the platform creates the escalation ticket with every attempt attached, notifies
    engineering, and tells the agent to report honestly.
  - The prompt also now requires test, PR and deploy status to be reported exactly as the case file shows it.
  - The re-run reply said "Production code remains unchanged… escalated to engineering (TKT-1)".
- **S2: the agent sent its clarifying questions as a side notification and replied with only a status line.**
  - `notify_stakeholder` now refuses to notify the person who wrote the latest message, because they read
    the reply directly.
  - The re-run asked focused questions, wrote PRD v2 from the answers and requested approval.
- **S1:**
  - query strings in API paths were rejected
  - the agent read the data-seeding script, which gave the answers away
  - a turn that ran out of steps left nothing useful
  - the agent promised work and then ended its turn
  - the eval passed a partial fix

  All five are fixed: see DECISION_LOG D15.

## 3. Production signals (Metrics page)

What tells us the AI is wrong in real use, without labelled data:

| Signal | Meaning |
|---|---|
| human classification corrections / feedback "incorrect" | direct error rate; each one becomes a lesson |
| re-classifications | healthy when driven by new evidence; a high rate on first turns means it classifies too early |
| step-budget exhaustion, `needs_human` | the agent is lost |
| tool error rate | bad tool use / schema confusion |
| PRs rejected by engineers, cases reopened after "resolved" | wrong fixes / premature closure |
| escalations with no fix attempt | possible under-confidence (or correct caution) |
| LLM calls and tokens per turn, p95 latency | cost/latency drift |

## 4. Audit trail for human review

Every decision is explainable after the fact: the Activity tab shows each tool call with arguments and
result, every classification change has a rationale and evidence, and "Show the agent's case file"
shows exactly what the model saw.

## What happens when the AI produces an incorrect response

| Failure | Containment | Correction |
|---|---|---|
| Wrong classification | code guards: e.g. no code fix unless `bug`; config/compliance paths are protected | human corrects via feedback -> classification history entry by that human -> lesson for future cases -> agent re-plans immediately |
| Wrong fix | tests in an isolated workspace; PR needs engineer approval; nothing reaches prod otherwise | failing tests feed back into the next attempt; attempt budget -> escalation with full report; rejected PR comment -> agent revisits |
| Wrong "resolved" | resolve guard (no open work) | requester replies "still broken" -> agent reopens and re-investigates |
| Overwriting a requirement | impossible: agreed decisions are immutable | conflict record -> PM arbitration |
| Hallucinated / malformed tool call | validation errors returned to the model | it retries; repeated identical calls are cut off |
| Model unavailable | input preserved, user informed | automatic retry by the follow-up worker or the **Retry** button on the case |
| Low-confidence bug call | `propose_fix` refuses below `MIN_FIX_CONFIDENCE` (0.6) | agent gathers more evidence or asks, then re-classifies |
| Wrong reply text | flagged by any user (**Teach the agent > Mark the last reply as wrong**) | stored as a lesson; agent responds to the correction |
