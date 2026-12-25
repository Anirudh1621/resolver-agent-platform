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
- **Why:** it must stay free to run; one protocol covers three free options; frameworks add abstraction that makes live modification and debugging harder, and the interesting part is the control flow, not the plumbing. Provider extras (Gemini thought signatures) are passed back verbatim.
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
- **Later revised:** see D18 (BM25 plus optional embeddings, fused by rank).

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

### D16. Web app: React + TypeScript instead of the single-file UI
- **Considered:** (a) keep extending the vanilla-JS page; (b) server-rendered templates with htmx; (c) a React + TypeScript single-page app built with Vite and served by the same FastAPI process.
- **Chosen:** (c), with Tailwind CSS and Radix primitives (the shadcn/ui approach: own the components, no heavy UI kit).
- **Why:** the original page had grown to one large script with hand-written DOM updates. A three-panel resizable workspace, diff viewer, kanban, charts and a command palette would multiply that. Typed API shapes (`frontend/src/lib/types.ts`) catch contract drift at build time. TanStack Query gives one cache that the event stream can invalidate precisely. One process still serves everything, so deployment is unchanged apart from a Node build stage.
- **Trade-off:** a Node toolchain for contributors and a bigger download than the old page. Pages are code-split, so charting code loads only where charts are drawn.

### D17. Live updates: server-sent events carrying change notices, not data
- **Considered:** (a) keep polling every 2.5 s; (b) WebSockets pushing full objects; (c) SSE pushing only `{kind, case_id}`, after which the client re-fetches through the normal endpoints.
- **Chosen:** (c). `db.audit`, `add_message`, `update_case` and `notify` publish to an in-process bus (`resolver/events.py`). `/api/events` filters events by what the user may see, batches them for 150 ms, sends heartbeats, and sends `resync` if a client falls behind.
- **Why:** SSE is one-way, works through proxies and needs no extra dependency. Sending only notices means the stream cannot leak data: every byte of case data still goes through a permission-checked endpoint. Polling was wasteful while idle and slow while the agent worked.
- **Trade-off:** in-process only; several replicas would need a shared channel such as Postgres LISTEN/NOTIFY or Redis. The client falls back to polling every 20 s when the stream is down.

### D18. Retrieval revisited: BM25 plus optional embeddings, fused by rank
- **Considered:** (a) keep TF-IDF; (b) replace it with a vector database; (c) BM25 for keywords plus optional embeddings from the same OpenAI-compatible provider, combined with reciprocal rank fusion (k = 60).
- **Chosen:** (c). Embeddings are off by default (`EMBEDDINGS_ENABLED`), cached in SQLite by content hash, and any failure falls back to keywords with a cooldown. Results expose their signals (keyword rank, BM25, semantic rank and similarity, matched terms), and the Knowledge page shows them.
- **Why:** RRF needs no score calibration between methods, so turning embeddings on cannot break keyword ranking. TF-IDF cosine is still reported as `score`, because the lesson threshold in the case file was tuned on it. A vector database would be an extra service for a corpus of a few dozen documents.
- **Trade-off:** semantic search uses extra free-tier quota, so it stays opt-in. It is tested with a deterministic fake embedder, not against the live endpoint.

### D19. API split into routers, strict identity header, scoped analytics
- `resolver/main.py` had become a single file of every endpoint. It is now `resolver/api/{cases,hitl,insights,knowledge_api,admin,stream}.py` plus shared schemas. A missing or unknown `X-User-Id` now returns 401 instead of silently acting as a default user. Analytics and metrics are computed only over the cases the caller may see, so a requester's numbers cannot reveal other cases. Every response carries a request id and basic security headers.

### D20. More rules moved from the prompt into code
- **Confidence before code:** `propose_fix` refuses when the bug classification is below `MIN_FIX_CONFIDENCE` (0.6), so the agent has to gather more evidence first.
- **Follow-ups:** at most 5 pending per case, at most 14 days ahead, and identical reasons are merged. Free-tier runs had produced follow-up spam.
- **Loop detection:** tool arguments are compared in canonical form, so reordered JSON keys no longer evade the repeated-call check.
- **Quiet worker:** the follow-up sweep writes an audit entry only when it did something, which stopped hundreds of empty audit rows.

### D21. Outcome check before a pull request, enforced in code
- **Problem:** in live S1 runs, the agent fixed one of two causes, its tests passed, and it opened a PR. In the next run
  it ignored a `next_step` hint telling it to check the outcome first.
- **Considered:**
  - (a) a stronger prompt
  - (b) a platform-side comparison with the ledger
  - (c) a fix preview tool plus a hard gate
- **Chosen:** (c).
  - `call_service_api(attempt_id=...)` runs the attempt's code against a private snapshot of production data.
  - `open_pull_request` refuses until that has happened for the same attempt.
  - It also requires a `verification` statement, which goes into the PR description for the reviewer.
- **Why not (b):** the platform would need to know each service's source of truth. That knowledge belongs to the
  eval, not the product.
- **Result so far:**
  - The gate works mechanically.
  - In the next run, the agent compared the preview with its own query over the same table, which shared the
    undiscovered timezone bug, and opened the PR anyway.
  - The prompt, hint and refusal now name an *independent* source of truth.
  - In two more runs, the agent compared with the ledger once, but only on a date the second cause does not affect,
    and again fixed only one cause.
  - Wording changes stopped there, to avoid tuning the prompt to one scenario.
  - Judgement stays model-dependent, and human review of the PR is the backstop.

### D22. Concurrency and failure handling hardened
- Compare-and-set claims for approvals, conflicts and follow-ups, so two clicks cannot both win.
- An optimistic merge check.
- Exponential retry back-off stored on the case.
- Non-retryable model errors (bad key, unknown model) stop automatic retries and notify an admin.
- A wall-clock turn budget.
- Additive schema migrations.
- Demo faults switch themselves off after 30 minutes.
- A reply fact-check after fix work.

Each has a regression test in `tests/test_hardening.py`, and `tests/test_rbac_matrix.py` checks every role against
every protected endpoint.

### D23. Browser tests, accessibility scans and CI in the repository
- **Considered:**
  - keep ad-hoc screenshot scripts outside the repo
  - Playwright tests that drive a live model
  - Playwright tests against seeded data
- **Chosen:** Playwright against a server seeded through the tool layer (`frontend/e2e/seed.py`), with the model
  pointed at an unreachable address.
  - The flows do not depend on model quality or quota, so they are deterministic and can run in CI.
  - axe-core scans every main screen in both themes and fails on serious or critical violations.
  - It found real contrast, labelling and keyboard-access problems, which were fixed in the design tokens and
    components.
- **CI (GitHub Actions):** backend tests on Python 3.12 and 3.14, the web build, the browser tests, and a Docker
  build with a smoke test.

### D24. Re-evaluated and kept: persona sign-in and whole replies
- **Persona sign-in:**
  - Real authentication (OAuth/OIDC) would add an external dependency, plus a sign-up step that makes the demo harder
    to try.
  - The authorisation it would feed is already enforced and tested for every role.
  - `auth.current_user` is the single seam to replace.
- **Token streaming:**
  - Turns spend most of their time in tool calls, not in writing text, and the live tool progress already shows what
    the agent is doing.
  - Streaming the final reply would complicate the adapter, the event stream and the fact check, which may rewrite the
    reply before it is sent.

### D25. The platform verifies repairs; the model does not report its own results
- **Problem:** every recorded S1 run on the free model opened a pull request for a partial fix. The D21 gate forced an
  outcome check, but the model chose what to compare against (its own query, or a single unaffected date).
- **Decision:** a repair needs three pieces of evidence that the platform produces itself: the suite passes, the new
  test fails on the original code with an assertion and passes on the fix, and `verify_fix` matches every date and
  portfolio against the ledger, on a second dataset as well, without changing unrelated endpoints. The evidence is
  tied to hashes of the candidate and the snapshot, so it goes stale when either changes.
- **Considered:** more prompt wording (tried four times in D21, then stopped to avoid tuning the prompt to one
  scenario); an LLM judge for fixes (it would be a model grading a model).
- **Trade-off:** `verify_fix` knows the sample dashboard's contract (endpoint, ledger, portfolios). Another service
  would need its own verification contract; it reports `unsupported` instead of passing, and the case is escalated
  at once, because no further attempt could produce a verifiable repair.
- **Correction after the final review:** the first version checked only that the channel split summed to the total,
  so a candidate that swapped UPI and CASH amounts passed both the verifier and the grader. It also treated "nothing
  compared" as "nothing wrong". Both checks now compare every channel by label and amount against values computed
  from trusted data, and insufficient evidence is an error, never a pass.

### D26. Privacy: filter what other cases contribute before ranking
- Similar cases, retrieved knowledge and duplicate detection used to search every case. A requester's prompt could
  therefore contain another requester's case.
- Now material from another case is used only if every non-staff viewer of the current case could open it. The
  filter runs before ranking, so hidden cases cannot change the order. Duplicate detection sees redacted entries
  (id, status, score) so staff still learn a duplicate exists.

### D27. Approvals bound to a PRD fingerprint; decisions cite their source
- An approval used to cover "the PRD", so edits after approval could reach tickets unreviewed. Approvals now store a
  fingerprint of the sections and agreed decisions. Any change supersedes them, and tickets need an approval for
  the current fingerprint.
- Decisions must cite a real message from a person on the case. A locked decision is checked before anything else,
  so an attempt to replace it always gets the "flag a conflict" answer.
- Compliance-controlled settings are declared in policy front matter, not hardcoded, and route approvals and
  conflicts to compliance.

### D28. Scoring v2: resolved or not, with an independent grader
- Version 1 counted checks ("5/6"), which made a partial fix look nearly right. Version 2 groups checks and marks a
  case resolved only when its required outcome is met.
- The grader recomputes the expected dashboard in plain Python from a pristine copy of the data and shares no code with
  `verify_fix`, so a verifier bug cannot pass the eval.
- Old reports are kept unchanged and marked as version 1; no historical number is presented as current accuracy.

### D29. A read-only public mode instead of a public agent
- A public demo with a live agent would spend a free quota in minutes and run model-written code for anonymous
  visitors on a shared machine. `PUBLIC_MODE` serves the labelled examples and refuses every write, agent turn and
  code execution, both in middleware and in the services, so a missed route still cannot run code.
- For shared private installs there are a per-user write rate limit, an agent concurrency cap, rolling call and
  token budgets that count retries, and an optional same-provider fallback model.

### Not built (deliberately, to keep the scope small)
- Real Jira/GitHub/Slack/WhatsApp integrations: internal equivalents with the same guards; adding one = one tool.
- Token-by-token streaming of agent replies: turns are short on free tiers, and live tool progress already shows what the agent is doing.
- A vector database, Postgres, multi-instance deployment: see limitations.
