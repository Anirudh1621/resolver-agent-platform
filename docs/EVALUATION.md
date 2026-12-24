# Evaluating whether the AI makes the right decisions

Five layers, from cheapest and most deterministic to most realistic. CI runs the platform tests, the sample
service's tests, the browser tests and the web build on every push.

## 1. Platform tests (offline, scripted LLM): `python -m pytest tests`

A `FakeLLM` replays scripted tool calls, so we test everything *around* the model without cost or
flakiness (131 tests):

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
- hardening (`test_hardening.py`): two people deciding the same approval or conflict at once (only one wins), a merge
  refused when production changed underneath it, retry back-off and non-retryable model errors, a wall-clock turn
  budget, schema migrations on an old database, demo faults that expire, the reply fact-check, protected paths written
  as `./config/../config/x` or with backslashes, and sandbox isolation (no server secrets, timeouts kill the process
  tree, output capped)
- the fix preview and the outcome gate: the preview of a full fix equals the ledger while production is unchanged; a
  partial fix that passes its tests is exposed by the preview; code that crashes is reported with its traceback; a
  pull request is refused until that same attempt's outcome was checked
- `test_rbac_matrix.py`: every role against every protected endpoint, so a permission change shows up as a failing row
- `test_cli.py`: the setup commands explain a missing key, a rejected key or an unreachable provider in one line

## 1b. Browser tests: `cd frontend && npm run e2e`

Playwright drives the built web app against a real server seeded through the tool layer (`frontend/e2e/seed.py`),
with the model pointed at an unreachable address, so the flows never depend on model quality or quota (35 tests):
- 13 user flows: sign-in, deep links, a requester's isolation (UI and API), an engineer merging a PR from the
  approvals inbox, a PM settling a conflict, tickets by drag and drop and by keyboard, the command palette, theme
  persistence, audit filtering, report download, a model outage (message kept, fault expiry shown), live updates
  recovering after the server goes away, and the phone layout
- 22 axe-core scans (WCAG 2.1 A/AA) of 11 screens in both themes; any serious or critical violation fails the test

Run `npm run build` first. For the browser, run `npx playwright install chromium` once, or set `E2E_CHANNEL=chrome` (or
`msedge`) to use an installed one. The tests use the repository's `.venv` when it exists (override with `PYTHON=...`).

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

### Runs on the current code (`gemini-flash-lite-latest`, free tier, 2026-12-25)

| Run | Result | What happened |
|---|---|---|
| S1-S5 | 3 of 5 | S2 (8/8), S3 (6/6) and S4 (3/3) passed. **S1 5/6**: fixed the BOUNCED cause, missed the IST date cause; the outcome check against the ledger failed. **S5 4/5**: the case escalated through the platform's enforced escalation, but the model never called `escalate_to_engineering` itself. The check stays strict. |
| S1 with a fix preview and a hint | 0 of 1 (5/6) | Same partial fix. The agent opened the PR right after the tests passed and ignored the hint. Led to the hard gate (D21). |
| S1 with the hard gate | 0 of 1 (5/6) | The agent checked the outcome (dashboard 297,850 for 7 Dec), then compared it with its own UTC-dated query over the same payments table instead of the IST-dated ledger (316,720), called it a match and opened the PR. Led to naming an independent source of truth in the prompt, hint and refusal. |
| S1 with the independent-source wording | 0 of 1 (5/6) | This time it fixed the IST cause and compared with the finance ledger, but only for 10 Dec, a date with no BOUNCED payments. The second cause stayed hidden: 5 Dec was still off by 760. |
| S1 asking for every differing date | 0 of 1 (5/6) | Same partial fix. It checked one date again and called its own IST query "independent". Wording changes stopped here, to avoid tuning the prompt to one scenario. |
| E6-E11 | 6 of 6 | First live run of the unseen-style cases. |

Classification was correct in every run that grades it (9 of 9: five S1 runs, S2, S3, E6 and E7).

**What the S1 runs show:**
- The enforced gate guarantees that an outcome check happens, and that the reviewer sees what was compared. It
  cannot make a small model choose the right comparison.
- On `gemini-flash-lite-latest`, S1 is not solved autonomously (0 of 5 today). Each PR was a partial fix that an
  engineer would have to reject.
- A single 2026-12-13 run on `gemini-3.5-flash` found both causes and fixed them in one attempt. The bigger model's
  free quota (a few dozen requests a day) is too small to measure it properly.

### Development runs (Gemini free tier, 2026-12-13)

These were run while the guards were being built, so they describe earlier code (7 of 12 scenario runs passed).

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
| Wrong fix | tests in an isolated workspace; the fix's outcome must be checked against production data before a PR; PR needs engineer approval; nothing reaches prod otherwise | failing tests feed back into the next attempt; attempt budget -> escalation with full report; rejected PR comment -> agent revisits |
| Wrong "resolved" | resolve guard (no open work) | requester replies "still broken" -> agent reopens and re-investigates |
| Overwriting a requirement | impossible: agreed decisions are immutable | conflict record -> PM arbitration |
| Hallucinated / malformed tool call | validation errors returned to the model | it retries; repeated identical calls are cut off |
| Model unavailable | input preserved, user informed | automatic retry by the follow-up worker or the **Retry** button on the case |
| Low-confidence bug call | `propose_fix` refuses below `MIN_FIX_CONFIDENCE` (0.6) | agent gathers more evidence or asks, then re-classifies |
| Wrong claims about work | after fix work, a fact-check call compares the reply with recorded attempts, tests and PRs | contradicting claims are rewritten before sending; the draft is kept in the audit log |
| Wrong reply text | flagged by any user (**Teach the agent > Mark the last reply as wrong**) | stored as a lesson; agent responds to the correction |
