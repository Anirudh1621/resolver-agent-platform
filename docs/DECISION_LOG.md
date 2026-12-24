# Decision log

Each entry: the question, the options considered, what was chosen, and why. Rejected options are kept
because the reasoning matters as much as the result.

---

### D1. Agent architecture: one tool-using agent + code guardrails
- **Considered:** (a) fixed state machine with LLM calls at each step (classify -> ask -> ...); (b) multi-agent system (triage agent, investigator, PM agent, reviewer); (c) one agent that chooses its own tool calls, with guardrails in code.
- **Chosen:** (c).
- **Why:** The agent must make dynamic decisions rather than follow a hard-coded workflow, and the real cases don't follow one path: the 7 PM case starts as "bug" and becomes compliance, and a dashboard report can turn out to be a duplicate. A state machine would encode a questionnaire. Multi-agent adds hand-off failures, duplicated context and cost, and is harder to explain and debug. Safety comes from **code-level guards on the tools**, which hold whatever the model decides.
- **Trade-off:** behaviour depends more on model quality; mitigated by guards, step budgets and the eval suite.

### D2. Context: structured case file, not transcript replay
- **Considered:** (a) replay the full message + tool transcript every turn; (b) rolling LLM summary; (c) structured state rebuilt each turn + last N messages.
- **Chosen:** (c).
- **Why:** (a) grows without bound and costs the most; (b) loses details silently, which is fatal for "don't lose agreed decisions". With (c), facts, decisions, conflicts, PRD, attempts and approvals live in tables, so nothing agreed can be summarised away, and the context size stays roughly constant. The agent records facts explicitly with sources, so "don't re-ask" is visible and checkable.
- **Trade-off:** the agent must remember to record facts. Visible messages are still included as a fallback.

### D3. LLM provider: free, OpenAI-compatible adapter, no framework
- **Considered:** paid frontier model via vendor SDK; LangChain/LangGraph; a thin adapter over the OpenAI-compatible `/chat/completions` protocol.
- **Chosen:** thin adapter (~150 lines) usable with Gemini (default), Groq, Ollama or any compatible endpoint.
- **Why:** zero cost requirement; one protocol covers three free options; frameworks add abstraction that makes live modification and debugging harder ("we are interested in how you solve the problem, not how many frameworks you use"). Provider extras (Gemini thought signatures) are passed back verbatim.
- **Trade-off:** free tiers are rate-limited (slow turns) and weaker at long tool chains than frontier models. Swapping to a paid model is a config change.

### D4. Guardrails in code, explanation in the prompt
- Every rule that matters (read-only DB, PR only after passing tests, locked decisions, approval prerequisites, protected config, attempt limits) is enforced in the tool, and the error message tells the model what to do instead. The prompt says *why*. Prompt-only rules fail silently when the model misbehaves; code rules fail loudly and recoverably.

### D5. How the agent edits code: exact find/replace
- **Considered:** whole-file rewrites; unified diffs; find/replace.
- **Chosen:** find/replace where `find` must occur exactly once; new files allowed; attempts can build on a previous attempt.
- **Why:** whole-file rewrites from small models drop code; unified diffs are frequently malformed. Find/replace is easy to validate, and a failed edit costs no attempt.

### D6. Isolation: workspace copies, human merge
- **Considered:** git branches in a sandbox repo; containers per attempt; directory copies.
- **Chosen:** directory copies per attempt (`data/workspaces/case-N/attempt-M`), prod copy read-only to the agent, merge = copy approved files into prod after engineer approval.
- **Why:** simplest thing that gives real isolation and real test runs on Windows/macOS/Linux without Docker. The "PR" is an internal record with the diff and test output. A GitHub integration would be another tool with the same guard.

### D7. Retrieval: TF-IDF, not embeddings
- **Why:** free, no extra service, deterministic, explainable scores; the corpus is small. The interface (`knowledge.search`) is what the agent uses, so embeddings can replace it without touching the agent.
- **Trade-off:** misses paraphrases with no word overlap. Noted in limitations.

### D8. Conflicting stakeholder input: locked decisions + PM arbitration
- **Considered:** last-writer-wins PRD; agent decides; humans arbitrate.
- **Chosen:** decisions are first-class records. `agreed` requires a named stakeholder and is immutable. A contradiction creates a `conflict`, the agreed decision stays in force, PRD approval is blocked, and the PM (or Compliance on compliance topics) chooses keep / accept / custom. The old decision is marked superseded, never deleted, and every PRD change is versioned with a decision snapshot.
- **Why:** requirements must evolve without silently overwriting what was previously agreed. The agent is not the right authority to pick between two stakeholders.

### D9. Execution model: background turns, per-case lock
- API calls return immediately; turns run in a small thread pool; the UI polls. Per-case lock serialises turns; input that arrives mid-turn is processed right after. Crash recovery: cases marked `busy` at startup are flagged for retry.
- **Rejected:** a task queue (Celery/Redis) is overkill for one process and adds infrastructure to deploy.

### D10. Follow-ups: deterministic scheduler, LLM for judgement
- Reminders for stale approvals and retries of failed turns are plain code (cheap, predictable). Due follow-ups the agent scheduled for itself, and human events, wake the agent, because deciding what to say or do next needs judgement. `run-followups?advance_hours=N` simulates time passing for demos.

### D11. Evaluation: simulated requesters + deterministic checks (+ optional judge)
- **Considered:** fully scripted conversations; only LLM-as-judge; human review only.
- **Chosen:** an LLM plays the requester from a hidden fact sheet (so the agent's questions are tested, not a script), multi-stakeholder steps are scripted, and grading uses deterministic checks on persisted state (category, tools called / **not** called, status, PRD sections, conflicts, PRs, prod config unchanged). An LLM judge scores conversation quality optionally. The grader itself is unit-tested to catch bad behaviour.
- **Why:** state-based checks are objective and cheap; judge scores are noisy, so they are kept separate.

### D12. Fault injection as a first-class feature
- Real systems fail, and recovery paths must be testable on demand. Admin toggles simulate LLM outage, malformed tool arguments, failing tests, DB timeouts and knowledge-store outage, so recovery paths can be shown on demand and are covered by tests.

### D13. Authentication simplified, authorisation real
- Users are selected in the UI (header `X-User-Id`). All permission checks are real, audited and tested. SSO/JWT would replace `current_user` only.

### D14. Model temperature left at provider default
- Gemini 3 models are tuned for their default temperature, and lower values can cause looping. Configurable via `LLM_TEMPERATURE`.

### D15. Changes made after the first live-model runs
- **Step budget: warn, then wrap up.** A turn that ran out of steps used to end with nothing useful. Now:
  - With 3 steps left, the agent is told to record its findings.
  - If the budget still runs out, one final call is made without tools so the agent must summarise.
  - Only if that summary fails is the case flagged for a human.
  - The default budget went from 16 to 24 steps: a real bug investigation took about 20.
- **"Don't promise, do".** The agent only runs when an event happens, so a promise like "I'll fix it next" never
  gets carried out. The prompt now tells it to do the next step now, or to schedule a follow-up.
- **Outcome-based eval check.** One run passed with a fix that handled only the timezone cause. The eval now runs
  the PR'd code against the prod DB and compares it with the finance ledger, so the eval grades the result rather
  than the process.
- **Seed script removed from the prod copy.** The agent read the data generator and "found" the bugs from it,
  which is cheating. The prod copy now contains only what a real service would.
- **Fail fast on daily quota.** A per-day 429 is not transient, so retrying only wastes time. The adapter now
  raises an error that names the model and says how to switch.
- **Automatic continuation, and summaries grounded in facts.** In a live demo run, a network drop cost the agent
  its first round. On the retry it used up its steps between preparing a fix and testing it. Its wrap-up then
  claimed "tests pass", and the case waited for a human nudge.
  - Now a round that runs out of steps continues automatically, for up to 2 more rounds.
  - The wrap-up prompt now includes the platform's own record of test results and PRs, so the model reports
    those instead of guessing.
- **An approved PRD is locked.** In a live run, the agent made cosmetic edits right after the PM approved the
  PRD ("refining the version number"). Each edit sent the PRD back to draft, so the PM had to approve four
  times.
  - `update_prd` now refuses to change an approved PRD unless it passes `reopen=true` with a reason: a real
    scope change requested by a stakeholder.
  - The approval event tells the agent that the next step is creating the tickets.
- **Escalation enforced in code.** In a live Scenario 5 run, the agent used all 3 attempts, never escalated,
  and claimed the tests passed. When the last allowed attempt fails, `run_tests` now creates the escalation
  ticket and notifies engineering itself. The agent can enrich that ticket but cannot skip it.
  Principle: anything that must always happen is enforced in code, not left to the prompt.
- **Requester questions go in the reply.** `notify_stakeholder` refuses to notify the person who wrote the
  latest message. In Scenario 2, the agent had hidden its questions in a notification.
- **Default model `gemini-flash-lite-latest`.** It is about 30x faster than `gemini-flash-latest` on the free tier
  and has its own quota. `gemini-3.5-flash` is better on hard bugs but is capped at about 20 requests/day.

### Not built (deliberately, to keep the scope small)
- Real Jira/GitHub/Slack/WhatsApp integrations: internal equivalents with the same guards; adding one = one tool.
- Streaming responses, websockets: polling is enough for the demo.
- Embeddings/vector DB, Postgres, multi-instance deployment: see limitations.
