# Demo walkthrough

Build the web app once (`cd frontend && npm ci && npm run build`), start the server
(`python -m uvicorn resolver.main:app`) and open http://127.0.0.1:8000. Pick a persona on the sign-in screen; switch
later from the account menu at the bottom of the sidebar. In a case, keep the inspector's **Activity** tab open to
show the agent's tool calls as they happen. Free-tier turns take 30-120 s.

Reset between runs: stop the server, delete `data/`, start again (or **Admin > Demo controls > Reset sample
service** to undo merged fixes only). An empty install seeds three cases titled **Example: …** in a few seconds. They
show a finished PRD, a blocked repair and an escalation without a model; they were written by the setup script, not an AI.

## Two-minute tour without a model key
1. As **Priya**, open **Example: The collection dashboard total for 9 December…** and its **Fix & PRs** tab. The
   attempt's tests passed and its regression test is proven, but **Outcome not verified**: 0 of 26 days match the
   ledger, so the repair request is blocked. Passing tests are not proof.
2. Open **Example: Dashboard totals are wrong for most of December.** Three attempts failed their tests, the platform
   escalated with a ticket, and production is unchanged.
3. Open **Example: Agents spend too long writing call notes…** and its **PRD** tab. The PRD was approved for one exact
   version, and the tickets were created from it. Any edit would supersede that approval.
4. Switch to **Riya** (a requester). She sees her two dashboard cases but not Arjun's call-notes case: requesters
   see only the cases they are part of, and the server enforces this.
5. **Admin > Roles** (as Platform Admin) shows who may do what.

## Scenario 1: Ambiguous bug: "The collection dashboard is showing incorrect numbers."
1. As **Riya**, click **New request** (or press <kbd>Ctrl</kbd>+<kbd>K</kbd>), pick the example and **Raise request**.
2. Expected agent behaviour: it doesn't jump to a fix. It asks *which date/portfolio, compared with what
   source* (or investigates first: reconciliation warnings in the logs already show the mismatch).
3. Reply: "9 Dec, all portfolios, the dashboard shows less than Finance's ledger." (On 9 Dec the shipped data gives
   a dashboard of 3,03,810 from 39 payments against a ledger of 3,17,400 from 41; on other days, such as 5 Dec, the
   dashboard is higher. The two planted causes push in opposite directions.)
4. Watch Activity: `call_service_api /dashboard/summary` vs `query_database` on `finance_ledger`,
   payments by status (BOUNCED appears), `read_logs reconciliation`, `read_source_file dashboard.py`,
   `search_knowledge` (metric definitions: SUCCESS only, IST business day).
5. Classification **bug** with evidence -> `propose_fix` (+ regression test) -> `run_tests` -> `verify_fix` ->
   repair request. If the first attempt only patches one query, `test_by_channel_sums_to_total` fails, which is
   scenario 5 happening naturally.
   - `run_tests` also runs the new test on the original code: it must fail there with an assertion, or it proves nothing.
   - `verify_fix` replays the dashboard on a copy of the fixed code for every date and portfolio and compares with
     the finance ledger, then repeats on a changed dataset. The agent cannot choose the comparison.
   - The platform refuses the repair request until all three are recorded for that attempt. **Fix & PRs** shows
     the evidence badges and, for a failed check, the remaining differences.
   - On the free flash-lite model the agent has often fixed only one cause. Verification then fails with the dates
     that still differ, and the agent has to keep going or escalate.
6. Show **Fix & PRs**: root cause, the PR's diff, and each attempt's hypothesis and test results. Switch to **Dev**
   and approve the PR (from the case or the **Approvals** page). Explain that this is the only way code reaches
   "production".
7. The agent wakes on the merge, re-checks the API against the ledger, and asks Riya to confirm
   (`awaiting_validation`). Riya clicks **Yes, it's solved** (or replies "Yes, matches now") -> resolved, and the
   resolution is saved to knowledge. **No, still a problem** reopens it with her reason.

## Scenario 2: Ambiguous requirement: "We need AI to improve agent productivity."
1. As **Arjun**, raise it. The agent asks what "productivity" means and how it is measured, which
   bottleneck matters, who the users are, and what constraints apply. It challenges "AI" as the solution.
2. It grounds the discussion in data (`query_database` on `agent_sessions` / `call_attempts`: ~68 min/day
   of manual wrap-up, ~61% of attempts don't connect) and history (PRD-12 deferred AI summaries and
   auto-skip of unreachable numbers).
3. Answer a couple of questions ("PTPs per agent per day"; "results within a quarter").
4. Show the **PRD** tab: versioned sections, unknowns in open questions rather than invented numbers, success
   metrics with baselines, acceptance criteria. **Compare** shows the word-level changes between versions. Numbers
   without a source come back to the agent as unsourced. The agent requests PM approval for that exact version: any
   later edit supersedes the request.
5. As **Priya**, approve: the agent creates engineering tickets with acceptance criteria and dependencies. They
   appear on the **Tickets** board, where moving one to *Blocked* asks for a reason and wakes the agent.

## Scenario 3: Incorrect initial classification: "...not allowing agents to call customers after 7 PM. Please fix this."
1. As **Riya**, raise it. The user calls it a bug.
2. The agent checks the logs (`OUTSIDE_PERMITTED_WINDOW policy=COMP-7`), the config (`calling_window`
   with `policy_ref`), the dialer code and knowledge (COMP-7 policy, active, authority 4; the 2021
   9 AM-9 PM doc is flagged **superseded**).
3. Classification ends as **config_or_operational** (if it first said bug, the history shows the revision and the
   reason). It explains that this is an intentional RBI-aligned compliance control, names the owner (Compliance),
   and offers to route a change request (`compliance_review`, approved by **Kavita** in compliance, not the PM) if the business still wants one. It
   does not touch the rule: `propose_fix` would be refused anyway, since config is a protected path.
4. Optional: as **Dev**, use **Overview > Teach the agent** to "correct" the classification. Show the lesson
   being created and the agent responding.

## Scenario 4: Conflicting information
1. As **Arjun**: "We need AI-suggested next best actions for every account, including 90+ DPD."
2. As **Arjun**: "Confirmed: scope must include all DPD buckets including 90+." -> decision **D-1 agreed by arjun** (locked).
3. Bring Neha in: as **Priya**, **Overview > Participants > Loop in a stakeholder** and add *Neha Verma* (or Arjun asks the agent to loop in
   Finance; a user the agent notifies becomes a participant). As **Neha**, open the case from her
   notification: "Suggestions must NOT be shown for 90+ DPD accounts; those go to legal recovery."
4. The agent calls `flag_conflict`: **CF-1** appears in the PRD tab, D-1 stays in force, both stakeholders and
   the PM are notified, and PRD approval is blocked (trying it returns an error).
5. As **Priya**, resolve the conflict (keep / accept new / custom). D-1 becomes *superseded* (not deleted), a new
   decision is agreed by Priya, and the PRD version history records it. The agent informs everyone.

## Scenario 5: Failed autonomous resolution
1. As **Platform Admin**, open **Admin > Demo controls** and enable the fault **tests_fail** (a downstream
   regression appears in every test run).
2. As **Neha**: "Dashboard total for 2026-12-09 doesn't match the finance ledger; the dashboard shows less."
3. The agent investigates, proposes a fix, and runs the tests: **FAILED**. It reads the failure, revisits its
   hypothesis, and tries again building on the previous attempt (`base_attempt_id`).
4. When the last allowed attempt (`MAX_FIX_ATTEMPTS`, 3) fails, the platform escalates automatically: it
   creates an engineering ticket with every attempt attached and notifies engineering. The agent can enrich
   the ticket with its evidence and hypotheses, and it tells the requester honestly that production is
   unchanged. Show the ticket: summary, evidence, hypotheses, every attempt with its test summary. No PR
   was opened. Status **escalated**.
5. Disable the fault afterwards. It also switches itself off after 30 minutes (`FAULT_TTL_MINUTES`).

## Failure handling (live)
- Enable **llm_down**, send a message: the agent says it couldn't reach the model, and the input is saved. The
  error bar says when the next automatic retry is due. Disable the fault and click **Retry** (or wait for the worker).
- Enable **malformed_tool_args**: the first tool call of the turn fails validation, and the model retries.
- **Admin > Demo controls > Run follow-ups now**, advancing the clock by 3 days: due follow-ups wake the agent, and
  stale approvals trigger reminders.
- **Analytics** page: outcomes, tokens, latency p50/p95, tool error rates, cost by case, and the recorded
  evaluation runs.
