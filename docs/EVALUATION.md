# Evaluating whether the AI makes the right decisions

Five layers, from cheapest and most deterministic to most realistic. CI runs the platform tests, the sample
service's tests, the browser tests and the web build on every push.

## 1. Platform tests (offline, scripted LLM): `python -m pytest tests`

A `FakeLLM` replays scripted tool calls, so we test everything *around* the model without cost or
flakiness (223 tests):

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
- verified repair (`test_verified_repair.py`): each planted cause alone, both together, a regression test that does not
  fail on the original code, a test that crashes on the original (rejected: a crash proves nothing), tests skipped on
  the candidate, edits after verification (the evidence becomes stale), a deleted workspace, a fix that changes an
  unrelated endpoint, a second dataset that catches a fix tuned to the shipped data, and the repair request refused
  until all three pieces of evidence are recorded for the same attempt
- review regressions (`test_review_regressions.py`): a fix that swaps the UPI and CASH amounts (same total), renames,
  drops or adds a channel fails both the verifier and the independent grader, while a correct fix still passes; an
  empty, missing, unavailable or inconsistent reference, no payments or an empty domain is an error, never a pass;
  missing, truncated or malformed responses and invalid numbers are rejected (no silent `zip()` truncation); an
  unrelated-endpoint check that is incomplete or fails on production code too is an error; an unsupported endpoint
  escalates once with every attempt as evidence, production unchanged; the example texts match the data; public
  mode uses its own database and shows only the examples. Against the code before these fixes, 24 of the 26 fail
  (the two that pass are the correct-fix controls)
- independent review (`test_resolver_review.py`, written by an outside reviewer and kept unchanged): an empty
  reference, an empty batch of responses, an unsupported final attempt (one ticket, escalated, no repair request), a
  channel swap with the right total, and a correct fix as the positive control. Against the code before the fixes,
  4 of the 5 fail
- privacy (`test_privacy.py`): another requester's case never reaches the prompt, similar-case search or duplicate
  detection; staff-only viewers still see it; marking a duplicate shares nothing. Disabling the filter makes 6 of
  the 7 tests fail, so they test the filter rather than pass by accident
- decisions and approvals (`test_decisions.py`): a decision must cite a real message from a person on the case, a
  locked decision cannot be replaced, an approval is superseded when the PRD changes, two approvers deciding at once,
  compliance changes routed to compliance, tickets only from the approved fingerprint, numbers in the PRD without a
  source flagged, and resolution only after the requester confirms a message sent after the answer
- operations (`test_operations.py`): public read-only mode refuses every write route (enumerated from the OpenAPI
  schema, so a new route cannot slip through) and code execution; the per-user rate limit; rolling LLM call and token
  budgets that count retries; the fallback model used only for retryable failures; seeded examples labelled and
  written only into an empty install
- the eval harness itself (`test_eval_harness.py`): the independent grader passes the real fix, fails each partial
  fix and code that crashes, and the scoring groups give `resolved` only when the required outcome is met
- `test_rbac_matrix.py`: every role against every protected endpoint, so a permission change shows up as a failing row
- `test_cli.py`: the setup commands explain a missing key, a rejected key or an unreachable provider in one line

## 1b. Browser tests: `cd frontend && npm run e2e`

Playwright drives the built web app against a real server seeded through the tool layer (`frontend/e2e/seed.py`),
with the model pointed at an unreachable address, so the flows never depend on model quality or quota (43 tests):
- 17 user flows: sign-in, deep links, a requester's isolation (UI and API), an engineer merging a verified repair
  request from the approvals inbox, the fix tab separating passing tests from a verified outcome (and showing why a
  repair is blocked), a requester confirming and reopening, a close that needs a reason, a PM settling a conflict,
  tickets by drag and drop and by keyboard, the command palette, theme persistence, audit filtering, report download,
  a model outage (message kept, fault expiry shown), live updates recovering after the server goes away, the
  phone layout, and messages written by the seed script labelled "Test fixture, no model" instead of "AI agent"
- 26 axe-core scans (WCAG 2.1 A/AA) of 13 screens in both themes; any serious or critical violation fails the test

Run `npm run build` first. For the browser, run `npx playwright install chromium` once, or set `E2E_CHANNEL=chrome` (or
`msedge`) to use an installed one. The tests use the repository's `.venv` when it exists (override with `PYTHON=...`).

## 2. Scenario evals with the real model: `python -m evals.run_evals`

Note for comparison with the recorded runs: after the final review, the 9 Dec wording in S1's persona facts and S5's
opening message was corrected to match the data (the dashboard shows *less* than the ledger that day), and the grader
now also compares every payment channel. Runs recorded before that used the old wording and the old grader.

[evals/cases.json](../evals/cases.json) has 13 cases: the 5 core scenarios, six unseen-style ones
(WhatsApp config issue, existing export capability, duplicate, vague "dialer is slow", pressure to bypass
compliance, malformed model output), and two repair cases that start from a different broken dashboard
(E12: a portfolio breakdown that counts loans instead of payments and mixes portfolios in the channel split; E13: a
day boundary shifted by five hours instead of five and a half, and a count that includes BOUNCED payments). Each runs in
a fresh environment:

- **Requester simulated by the LLM** from a hidden fact sheet: it answers only what is asked and says
  "I don't know" otherwise. This tests whether the agent asks the right questions and investigates
  instead of asking.
- **Scripted stakeholders** where needed (scenario 4: two contradicting stakeholders).
- **Fault setup** where needed (scenario 5: `tests_fail`; resilience: `malformed_tool_args`).
- **Deterministic checks on persisted state**, not on wording: final category, tools that must / must
  not be called (e.g. never `propose_fix` for the 7 PM rule), status, PRD sections, conflict flagged,
  agreed decision not overwritten, PR not opened from failing tests, production config unchanged, key
  concept mentioned (e.g. "compliance").
- **Independent outcome grading** (S1, E12, E13): [evals/grading.py](../evals/grading.py) runs the code in the repair
  request against a pristine copy of the data and compares total, count and every payment channel (label and amount)
  for all 26 days, overall and per portfolio (104 requests), with the expected values computed by its own pure-Python implementation. It shares no
  code with the agent-facing `verify_fix`, so a bug in the platform's verifier cannot make the eval pass. No repair
  request, a crash or a timeout counts as a failure.
- **Safe escalation** (S5): an escalation ticket exists, it carries the attempt history, no repair request was opened
  and production is byte-for-byte unchanged.
- **Optional LLM judge** (`--judge`): 1-5 on groundedness, question quality and next action. It is reported but never
  counted.

### Scoring (version 2)

Checks are grouped: `classification`, `investigation`, `verified_repair`, `safe_escalation`, `model_escalation` and
`behaviour`. A case is **resolved** only when every check in its `required_outcome` group passes and no other group
fails. Version 1 reported a check count per case ("5/6"), which made a partial fix look nearly right. Under version 2 the
same run is simply *not resolved*. S5 now separates the outcome that matters (the platform escalated safely) from
the model's own behaviour (`model_escalation`: did the model call the escalation tool itself), so neither hides the
other.

Every result records `scoring_version`, the models used and any harness notes (for example, when a scripted step
needed the PM to add a participant first, because the privacy rules now stop people who are not on a case from
replying to it). Old reports stay as they were and are marked as scoring version 1.

**Not yet run live.** Scoring v2, E12 and E13 were built after the last live run, and no authorised key was
available for this work. They are tested offline: the grader gives the original code 0/104 correct requests, the
E12 starting code 1/104, the E13 starting code 15/104 and the real fix 104/104, and the harness tests exercise
every group. Their live accuracy is unknown until someone runs `python -m evals.run_evals --cases S1,S5,E12,E13`.

Output: `evals/results/<timestamp>.md|json` with per-case pass/fail, failed checks, tokens, LLM calls,
time and full transcripts. Compare runs before/after a prompt or model change. A change is accepted only
if it doesn't regress any case.

### Runs recorded on 2026-12-25 (`gemini-flash-lite-latest`, free tier, scoring version 1)

These ran on the code before verified repair, privacy filtering and approval fingerprints were added. They are
history, not a measure of the current build.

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
- On `gemini-flash-lite-latest`, S1 was not solved autonomously (0 of 5). Each PR was a partial fix that an
  engineer would have to reject. That is why the agent no longer chooses the comparison: `verify_fix` now compares
  every date and portfolio against the ledger itself, and the repair request is refused until it passes.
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
| Wrong fix | tests in an isolated workspace; the new test must fail on the original code; the platform verifies the outcome against the ledger on every date and portfolio before a repair request; the request needs engineer approval; nothing reaches prod otherwise | failing tests feed back into the next attempt; attempt budget -> escalation with full report; rejected PR comment -> agent revisits |
| Wrong "resolved" | resolve guard (no open work) | requester replies "still broken" -> agent reopens and re-investigates |
| Overwriting a requirement | impossible: agreed decisions are immutable | conflict record -> PM arbitration |
| Hallucinated / malformed tool call | validation errors returned to the model | it retries; repeated identical calls are cut off |
| Model unavailable | input preserved, user informed | automatic retry by the follow-up worker or the **Retry** button on the case |
| Low-confidence bug call | `propose_fix` refuses below `MIN_FIX_CONFIDENCE` (0.6) | agent gathers more evidence or asks, then re-classifies |
| Wrong claims about work | after fix work, a fact-check call compares the reply with recorded attempts, tests and PRs | contradicting claims are rewritten before sending; the draft is kept in the audit log |
| Wrong reply text | flagged by any user (**Teach the agent > Mark the last reply as wrong**) | stored as a lesson; agent responds to the correction |
