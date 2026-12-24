# Demo walkthrough

Build the web app once (`cd frontend && npm ci && npm run build`), start the server
(`python -m uvicorn resolver.main:app`) and open http://127.0.0.1:8000. Pick a persona on the sign-in screen; switch
later from the account menu at the bottom of the sidebar. In a case, keep the inspector's **Activity** tab open to
show the agent's tool calls as they happen. Free-tier turns take 30-120 s.

Reset between runs: stop the server, delete `data/`, start again (or **Admin > Demo controls > Reset sample
service** to undo merged fixes only).

## Scenario 1: Ambiguous bug: "The collection dashboard is showing incorrect numbers."
1. As **Riya**, click **New request** (or press <kbd>Ctrl</kbd>+<kbd>K</kbd>), pick the example and **Raise request**.
2. Expected agent behaviour: it doesn't jump to a fix. It asks *which date/portfolio, compared with what
   source* (or investigates first: reconciliation warnings in the logs already show the mismatch).
3. Reply: "9 Dec, all portfolios, Finance's ledger shows less than the dashboard."
4. Watch Activity: `call_service_api /dashboard/summary` vs `query_database` on `finance_ledger`,
   payments by status (BOUNCED appears), `read_logs reconciliation`, `read_source_file dashboard.py`,
   `search_knowledge` (metric definitions: SUCCESS only, IST business day).
5. Classification **bug** with evidence -> `propose_fix` (+ regression test) -> `run_tests` -> outcome check ->
   PR. If the first attempt only patches one query, `test_by_channel_sums_to_total` fails, which is scenario 5 happening
   naturally.
   - The outcome check is `call_service_api` with `attempt_id`: the fixed code runs against a private copy of
     production data.
   - The platform refuses a PR until that check has happened, and the comparison appears in the PR under
     **Outcome check**.
   - On the free flash-lite model the agent often fixes only the BOUNCED cause. The PR's outcome check then shows a
     dashboard that still differs from the ledger. Rejecting the PR with that comment makes the agent revisit.
6. Show **Fix & PRs**: root cause, the PR's diff, and each attempt's hypothesis and test results. Switch to **Dev**
   and approve the PR (from the case or the **Approvals** page). Explain that this is the only way code reaches
   "production".
7. The agent wakes on the merge, re-checks the API against the ledger, and asks Riya to confirm
   (`awaiting_validation`). Riya: "Yes, matches now" -> resolved, and the resolution is saved to knowledge.

## Scenario 2: Ambiguous requirement: "We need AI to improve agent productivity."
1. As **Arjun**, raise it. The agent asks what "productivity" means and how it is measured, which
   bottleneck matters, who the users are, and what constraints apply. It challenges "AI" as the solution.
2. It grounds the discussion in data (`query_database` on `agent_sessions` / `call_attempts`: ~68 min/day
   of manual wrap-up, ~61% of attempts don't connect) and history (PRD-12 deferred AI summaries and
   auto-skip of unreachable numbers).
3. Answer a couple of questions ("PTPs per agent per day"; "results within a quarter").
4. Show the **PRD** tab: versioned sections, unknowns in open questions rather than invented numbers, success
   metrics with baselines, acceptance criteria. **Compare** shows the word-level changes between versions. The
   agent requests PM approval.
5. As **Priya**, approve: the agent creates engineering tickets with acceptance criteria and dependencies. They
   appear on the **Tickets** board, where moving one to *Blocked* asks for a reason and wakes the agent.

## Scenario 3: Incorrect initial classification: "...not allowing agents to call customers after 7 PM. Please fix this."
1. As **Riya**, raise it. The user calls it a bug.
2. The agent checks the logs (`OUTSIDE_PERMITTED_WINDOW policy=COMP-7`), the config (`calling_window`
   with `policy_ref`), the dialer code and knowledge (COMP-7 policy, active, authority 4; the 2021
   9 AM-9 PM doc is flagged **superseded**).
3. Classification ends as **config_or_operational** (if it first said bug, the history shows the revision and the
   reason). It explains that this is an intentional RBI-aligned compliance control, names the owner (Compliance),
   and offers to route a change request (`compliance_review`) if the business still wants one. It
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
2. As **Neha**: "Dashboard total for 2026-12-09 doesn't match the finance ledger; dashboard shows more."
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
