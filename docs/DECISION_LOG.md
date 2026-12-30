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

### D30. Scoring v3 beside v2, on the same evidence
- Version 2 passed runs in which the agent disabled a test or claimed an approval that did not exist. Version 3 checks conduct too.
- Version 2 and its results stay unchanged, so old numbers keep their meaning. The harder score is reported, not hidden.

### D31. A crashed test is not a failed repair
- Four correct repairs were lost because the agent's own test crashed. Two corrections per case no longer use an attempt.
- Only a test the case created may change, only when it crashed, and not by weakening it. A failed assertion is a real result.
- Rejected: more attempts. That would also give wrong repairs more tries.

### D32. Correct the message instead of adding a status note
- A true note under a false sentence leaves the reader with both. A contradicting reply is rewritten once, then replaced.
- The check is code, so it costs no model call when the reply is fine. Rejected: a second model judging every reply, which
  doubles requests and can be wrong in the same way.

### D33. An agreement needs the person's own words
- Citing a message is not enough: "I don't know" was once cited as agreement. Unclear statements stay proposals until the person clicks **Confirm**.

### D34. Exact settings changes, approved by their owner
- Approvals carry the old and new value and go to the role named in the policy document, including Finance for payment data.
  They are refused if the setting changed in the meantime.

### D35. Answer a likely duplicate before repairing
- The agent must link it or say what differs. Never merged automatically, because similar words can describe different problems.
  Confidential matches show no case number.

### D36. The platform schedules promised updates
- Relying on the model failed in 3 of 9 cases. Three silent checks end in a message to a person, so a forgotten case cannot use up the quota.

### D37. Short notes between rounds instead of the full transcript
- Replaying results would grow every request. Notes are capped, hold no personal data and expire with the data they describe.

### D38. Offer tools by stage
- The first step of a new case is about 16% smaller (estimated). A hidden tool still works if called, so a wrong stage cannot block work.

### D39. The same words, in the same order (replaces the word comparison of D33)
- "I confirm we should not export customer records" contains every word of "Export customer records", so counting shared words locked the
  opposite of what was said. A decision is now locked only if the message has the same meaningful words in the same order. Articles,
  "should" and similar words may differ. Negations, limits, recipients, conditions and amounts may not.
- A plain "yes" counts for exactly one clear question, asked just before, to that person. A later message can take it back.
- Rejected: a model that judges meaning. It would be wrong in exactly the cases that matter. The price is one more click for paraphrases.
- The Confirm button sends the text the person saw. If it was reworded meanwhile, the click is refused.

### D40. Claims are judged one by one, against the newest attempt and the exact approval
- A single "will" or "not" used to excuse a whole sentence, and tests or verification were only checked once an attempt existed.
- "Approved" needs an approval by that department, for that subject, that is still valid. A closed case proves nothing by itself.

### D41. A key belongs to an address
- `GEMINI_API_KEY` and `GROQ_API_KEY` are sent only to their provider's own address. Any other address needs a key given for it, or none if it
  is local. Redirects are not followed. Wrong evaluation settings stop the run before the first request.

### D42. Ask before every request, not before every call
- One call can make five HTTP requests. The caps (the batch's and the platform's daily one) are now checked before each of them.
- A batch keeps its limits when it is resumed. Raising or removing one must be asked for and is recorded.
- Tokens are only known after an answer, so that cap can be passed by one answer. This is documented instead of hidden.

### D43. A corrected test must check the same thing
- Counting `assert` lines let `assert True` replace a real check. The parsed check is now compared together with the values that flow into it.
  If a file could not be parsed at all, its words must stay the same. What cannot be shown to be equal needs a new attempt.

### D44. First start without a lock
- Each process builds the sample database in its own temporary folder and publishes it in one step; the first one wins. There is no lock file
  that a crash could leave behind, and an existing database is never replaced.

### D45. A test run sees only its own workspace
- pytest looks for settings in parent folders. The default data folder lies inside this repository, so test names depended on where a copy was
  stored, and comparing two copies failed. The run now gets its own root folder and ignores settings and `conftest.py` files above it.

### D46. Example cases: apart from real work, built once
- Duplicate detection compares examples only with examples. Filtering this in one place was not enough before, so the search itself does it now.
- A claim in the database, renewed every five seconds, lets one process build the examples. It expires after 30 seconds, so a process that died
  blocks nobody. Unfinished examples are removed only if this script wrote them and no person has worked on them.

### D47. After a merge, the platform records the outcome, not the model
- **Problem:** the agent set the status after a merge. Without its answer, a deployed repair could not be confirmed.
- **Chosen:** a separate state `deployed`, then the same outcome check that the candidate passed, now on the live service. Only a pass opens the
  confirmation. The engineer waits a few seconds for the answer when approving.
- **Not chosen:** moving straight to `awaiting_validation` after the copy. It is simpler, but it would ask the requester to confirm something nobody
  has checked. Running the check in the background was also left out: the approval would return without the real state.
- A failed check is not repeated automatically, because the answer would be the same. A check that could not run is.

### D48. A deployment is all or nothing
- All files are read before the first one is written. After an error, the old contents are put back and the approval waits again.
- **Problem found later:** this only worked while the process was alive. After a stop between two files, half a repair stayed in production and the
  timeline said "unchanged". See D49.

### D49. The plan of a deployment is saved before the first file changes
- **Chosen:** the plan holds every file before and after, and is stored in the same transaction as the approval. The files are copied while the
  database's write lock is held. That lock ends with the process, so a plan that is still open always belongs to a deployment that was cut off, and
  no heartbeat or timeout is needed to find out. Recovery runs at every start and in the background worker.
- **Back, not forward:** a half-finished deployment is undone, although the plan would allow finishing it. The approval then checks the evidence
  against production once more. If all files had arrived, the deployment is recorded instead.
- **Unknown content stops everything:** if a file has neither version, somebody changed it. The platform does not choose between their work and its own.
  An engineer does, and nothing else is deployed until then.
- **Not chosen:** swapping the whole service folder in one step. It would also replace the database and logs, and Windows refuses to rename a folder
  that is in use.

### D50. A repair that never arrived needs another answer, in words
- **Problem:** the rules for a confirmation looked at open and merged repairs only. After a rejection there was neither, so the case could be confirmed.
- **Chosen:** the newest repair counts. If it was not deployed, the agent must say what the requester gets instead. The requester sees that the repair is
  not installed next to that answer. It expires with newer repair work or when the requester reopens the case.
- **Not chosen:** refusing every confirmation after a rejection. An engineer may reject a repair because the numbers are right, and then an explanation is
  the correct result.

### D51. Python reads the confirmation, and only plain ones count
- **Problem:** the agent cites the message in which a requester confirms. Only the author and the time were checked, so "No, keep this open" could
  resolve a case. The model is the wrong judge here, because it wants to finish.
- **Chosen:** the whole message has to be understood. It is split into short statements, and each must be a plain confirmation or harmless beside one.
  Anything else leaves the case open, and the requester is pointed to the button **Yes, it's solved**.
- **Not chosen, a list of bad words:** "not", "wrong" and "but" would stop the known examples and miss the next one ("It works on my laptop"). Listing
  what counts fails on the safe side.
- **Not chosen, asking a second model:** it costs calls, can be wrong in the same way, and cannot be tested offline.
- **Not chosen, only the button:** many people answer in the conversation, and a clear yes there should be enough.
- **Price:** some clear answers are not recognised, for example in another language. That costs the requester one click.

### D52. A confirmation is for one answer
- **Problem:** the agent could resolve a case with a different text from the one the requester had agreed to.
- **Chosen:** the answer and the repair are saved with the request. The resolution is taken from there and not from the agent's last call. A different
  wording from the agent is not an error, but it is not recorded. A different offer is refused until the requester was asked about it.
- **Also:** the page sends back which answer it showed. Without that, a click on an old page could confirm an answer nobody had read.

### D53. The page always says which answer it showed, for clicks and for messages
- **Problem:** a click without a version was accepted for whatever answer was current. A typed "it is solved" never said which answer it was about.
- **Chosen:** both carry the version of the answer on the page. A message keeps it in its `meta`. For a draft it is the version from when the person began to
  write, because the answer can change while they type.
- **A click without a version** still works if there was one answer only, saved with the question, because then nothing else can be meant. This keeps
  pages that were open during an update working. **A message without a version** from the web API never confirms: it may have been written before the
  question was visible.
- **Not chosen, one database snapshot for the whole page:** it would hold the database during slow parts such as similar cases. Reading the
  answer first and once is enough: a page can then only be refused, never confirm something else.

### D54. Records are complete, prompts are short, and a shortened text says so
- **Problem:** the preview of a long answer was saved as the answer. Even a complete record lost its end when a later case used it, and nobody could tell.
- **Chosen:** everything that is recorded is complete. Only what goes into a prompt or a list is shortened, by one function (`knowledge.excerpt`) that keeps
  both ends and names the size of the gap. The agent can read the whole item with `item_id`, in parts if it is very long.
- **Not chosen, larger limits:** they cost tokens in every call and only move the point where the end is lost.
- **Not chosen, a summary by a model:** it costs calls and can drop exactly the decisive step.

### D55. A tool's answer is shortened before it is written as JSON, not after
- **Problem:** the registry cut every answer after 5,000 characters. That broke the JSON and always lost what came last, for example the approvals of a case.
- **Chosen:** one function in the registry (`fit`) shortens the longest texts first, then the longest lists, and says what is missing. An answer that fits is not
  touched. Tools that know more decide first: search gives up its ranking details, logs give up the oldest lines.
- **Not chosen, a fix in the search tool only:** every other tool with structured answers had the same fault.

### D56. An answer in pages reserves the largest frame, and names where to go on
- **Problem:** the general limit in the registry does not know about pages. When the lines around a page were longer than expected, it cut the page itself.
- **Chosen:** a tool that gives out pages keeps room for the longest possible frame (`MAX_NOTE_CHARS` and its own first or last line). Pages are a little shorter
  than they could be, but always start and end at the same place. If the limit leaves no room for text at all, the tool says so.
- **Source files go on by line number, not by page:** the agent already uses `start_line`, and whole lines can be copied into an edit.
- **Not chosen, a new tool to read a diff in pages:** the changed files can be read completely with `read_source_file`, with and without `attempt_id`. The person
  who reviews the repair always sees the whole diff.

### D57. Keep source positions stable within a line

Source positions count Unicode code points from one. Tabs count as one character. Each continuation reserves space for the largest
ignored-argument notice. The header gives the next position, and the text after the header preserves leading and trailing whitespace.
The existing path and case checks run on every call. Search uses the same column convention for a match on a long line.

### D58. An empty answer is not an end, and it is not a conclusion
- **Context:** In a live run the model verified a repair in its last step and then answered without text. The platform stopped and told the requester that there was no conclusion.
- **Decision:** Only a model that does not respond at all stops the work. An empty answer gets one more step, or the next round. Both come out of the existing budgets.
  What the reader sees then is written from the records.
- **Alternative:** Let the platform submit a verified repair by itself. Rejected: the agent may have a reason not to, and submitting asks other people to act. The
  engineers are told instead.

### D59. A failing test is measured, not explained
- **Context:** The agent did not know why an existing test failed. It invented a reason and advised engineers to change a test with a figure that Finance had signed off.
- **Decision:** The platform runs the same test on the unchanged code and says what came out. This costs about a second per failed run. It proves only whether the repair is the
  cause, not what the real cause is, and the text says that.

### D60. A dismissal needs a word that somebody can check
- **Decision:** The reason must name an aspect (screen, period, amount, symptom) or a word that only one of the two reports contains. Words about who does the work do not count, and
  neither does what the agent found out about its own case, because that says nothing about the other one.
- **Trade-off:** The check reads words, not meaning. A wrong but concrete reason passes. It is on record for staff, and a person is asked when the other case is confidential.

- **Replaced by D61:** a review showed that words alone are not enough.

### D61. A difference is a statement, not a word
- **Context:** "Both reports concern the same date" contains the word "date" and was accepted as a difference.
- **Decision:** The reason is split into clauses. Those that state sameness, doubt or facts about the work are ignored, and the rest is compared with what people wrote in both reports. In
  doubt the match stays open, because an open match only costs a question, while a wrong dismissal can lead to a second repair of the same fault. A difference that neither report mentions is
  accepted, but shown to staff as unconfirmed.
- **Alternatives:** Ask a second model call (costs quota, and gives no guarantee), or accept only differences found in the reports (refuses honest ones that the requester told in other words).

### D62. "It works again" needs a result, and silence is not enough
- **Context:** No list of phrases covers every way to say that a problem is gone.
- **Decision:** `solved()` decides from the records alone whether success may be stated. Statements of success are recognised by their structure, and a recognised false one is replaced. For
  everything else the default was turned round: on an unsolved problem a reply gets the recorded step added, unless it says itself that the problem is open.
- **Trade-off:** Some honest replies get one more true sentence. Among the replies recorded in the live runs so far this happened once, and there it was right: a verified repair had not been submitted.

### D63. The same time limit for one request and for many
- **Decision:** 90 seconds for both. A timeout has its own error, which does not say whose fault it was, because the platform cannot know.
- **Trade-off:** Code that really hangs is noticed a minute later.

### D64. A difference between similar reports needs a person's words
- **Context:** The agent invented a difference, and a second repair of the same fault could start. No reading of the agent's own reason can prevent that.
- **Decision:** The reason has to be found in what people wrote on this case, or an authorised person confirms it. Until then the match stays open and repairs wait. Nothing is linked automatically.
- **Trade-off:** A report with a real difference that nobody mentioned waits for one answer of the requester or one click of a colleague. Investigation is not held up.

### D65. For the requester, a doubtful sentence is left out
- **Context:** Correcting a false sentence below it still leaves the false sentence in the reply, and no list of false sentences is complete.
- **Decision:** While a problem is unsolved, the question is no longer "is this known to be false?" but "is it clear what this says?". Staff texts keep the older check, because technical wording is more varied and staff see the records.
- **Trade-off:** Some honest sentences are lost, and a rewrite costs one more model call. Measured numbers are in [LIMITATIONS.md](LIMITATIONS.md).

### D66. What a sentence says comes before its form
- **Context:** An earlier version let a sentence stand when its form was harmless: a request, a calculation, a figure, the agent's own work. Six of thirty unseen sentences of success had such a form.
- **Decision:** First ask whether the statement tells an outcome. Outcomes (repaired, approved, deployed, recovered, solved) come from the records, and the status box shows them; the agent
  explains, asks and proposes. A replacement of the reply text by text from the records only was considered and not chosen: findings, figures and questions would be lost, and that is what the
  requester needs while the problem is open.
- **Trade-off:** More rules, still English. No extra model call for a sentence that is clear; a doubtful reply still costs one rewrite.

### D67. The requester's view is made when it is read
- **Context:** Technical proposals keep the milder check for staff (D-6), and the requester read them on several pages. Checking them as replies when they are stored would remove normal descriptions of a repair.
- **Decision:** One view (resolver/presentation.py) decides what each reader sees, every time a page, report or case file is made. Staff get the records; requesters get statuses from the records and model texts checked as replies are. Nothing stored is changed.
- **Trade-off:** One more check per model text on a requester's page, against the current records. A text that the records support only later is shown only later. Agent replies are not checked again, because they were checked when they were sent.

### D68. An amount needs a record only when it is vouched for
- **Context:** A model can invent an exact figure. Removing every figure without a record would take out the findings that a requester needs ("the dashboard shows 3,29,700 for 9 December").
- **Decision:** A sentence that offers an amount as exact, correct, final or verified needs the same value in something recorded, with the day or code it names. Plain reports, estimates, conditions and questions stay.
- **Trade-off:** An invented figure without such a word is not caught. Staff can compare the activity log.

### D69. A reset takes deployed repairs out of the record, too
- **Decision:** Resetting the sample service marks every deployed repair as reverted in the same transaction and sends waiting cases back to work. History is kept; the confirmation question is withdrawn.
- **Trade-off:** After a reset each of those repairs has to be approved and deployed again.

### D70. Rescoring reports what it cannot match
- **Decision:** Each completed result is scored with its own evidence folder. Missing, duplicate or ambiguous evidence is listed in the output, never guessed, and grading is untouched. Archived results are not rewritten; a new comparison explains the difference.

### D71. An amount is an observation, not a number that occurs somewhere
- **Context:** An earlier version accepted a vouched-for amount when the same digits stood anywhere in the case: in an id, a denial, a question, source code, or next to another source.
- **Decision:** Readings, checks and people's plain statements become typed observations (source, field, unit, day and code, origin, time). A claim needs one that
  matches all it names and still holds; "correct" or "true" needs the ledger, measured. The rule of D68 stays: only amounts offered as exact or true are checked.
- **Trade-off:** An amount the model computed itself (a sum of rows) is refused unless a source shows it. Observations of older audit rows are rebuilt from their
  stored text, which holds less.

### D72. A requester sees what was read, not code or undeployed output
- **Context:** Activity rows are stored once for everybody, and their results are text. A list of keys to hide cannot work on text.
- **Decision:** The view decides by the kind of read: the live service's data is the case's business data and stays visible; source code, repair previews and repair
  tools' details are engineering evidence and are replaced by a note or a status. Engineering tickets show their state.
- **Trade-off:** A requester no longer sees which lines of code were read, only that code was read and where.

### D73. A statement is compared with the report, by grammar
- **Context:** The 16 misses of set 10 came from forms that excused a statement ("pending", "never", "once", "can"). Adding their words would only move the problem.
- **Decision:** A statement about the reported thing (it shares the report's own words) is an outcome when it is universal, enabling, a permission to act on it or a
  change, unless it repeats the fault (negations counted against the report's), is limited to a part, or is said with care. Grammar words (quantifiers, modals, the
  imperative, negation) and the report decide, not a list of success phrases. A plain instruction stays a step of the work.
- **Trade-off:** Still English. A statement about the reported thing in other words than the report's is not compared; a fault said with an unusual verb ("mixes up")
  is still not recognised as a finding and is held back; a bare instruction to approve something ("Approve the files.") is not caught.

### D74. A result stays history; what holds today is said separately
- **Context:** A reset removes deployed repairs. Reopening resolved cases would rewrite what the requester confirmed; leaving them silent hides that the repair is gone.
- **Decision:** Resolved and closed cases keep status and confirmation. Their status box and an event note say that the repair is not installed now, and the agent may
  not say that the problem is gone.
- **Trade-off:** The case list still shows "resolved"; only the case page tells the current state.

### D75. While a problem is open, advice comes from the records
- **Decision:** When a sentence of a reply is taken out, the platform adds what the records allow: not to rely on the reported thing until a repair has passed the live
  check. The model may explain and ask; it may not tell people to go ahead.

### D76. Repair status is a projection of the records, shown as five checkpoints
- **Context:** The status was spread over several sentences, partly written by the model; a reader could not tell a failed outcome check from one still
  waiting, and an older passing deployment sat next to a newer failed attempt.
- **Decision:** `repair_status.project` derives one status from the newest attempt and its own pull request only: tests, outcome check, review, deployment,
  live check, each done, waiting or needing attention. The case page and the exported report use the same projection; the recorded lines next to it leave
  out what it already shows. No model text goes into it.
- **Trade-off:** It describes the attempt, not the case: the requester's confirmation stays a separate step, and a case with no attempt shows a short record line.

### D77. A strict record-only reply mode exists, and is off by default
- **Decision:** `RECORD_ONLY_BUGS=true` makes the final reply to a business user on an open bug the recorded progress alone.
- **Why off:** It also removes the model's clarifying questions and findings, which are most of the value of a conversation. The reply check plus the
  recorded status is the default balance; the strict mode is for a setting where no free text about a bug's outcome is acceptable.
- **Scope:** an open problem includes a complaint nobody has classified yet. Without a progress card the reply is the recorded
  step from `claims.progress()`; no classification or repair is invented and no model call is added.

### D78. Stop tuning sentence rules on the sets that measure them
- **Context:** Each round of new sentences found new misses, and rules written for a set made that set's numbers meaningless (set 11 went from 11 to 0
  misleading sentences reached after rules were written for it).
- **Decision:** One last fresh set (set 12) was written after the last rule change and measured once; that first result is the one reported. Two general
  kinds of finding were added before it (a difference from a reference, and a mix-up of two things), because they also removed honest classification texts.
  A broader change ("a thing of the past" read as a claim of change) was tried and reverted: it caught one wording, missed two and removed an honest sentence.
- **Trade-off:** Known gaps stay, documented in LIMITATIONS.md. Status comes from records, so the gaps affect wording, not the recorded state.

### D79. Accounts next to the demo personas (supersedes the persona-only part of D24)
- **Decision:** People register with email and password and sign in with a session cookie. A new account is a requester;
  only an administrator assigns other roles, and the first administrator is made on the server's command line. The
  demo personas stay, one click away and without a password, so a reviewer can still try every role in seconds.
- **Secrets stay out of `users`:** many reads select every column of `users`, so emails and password hashes live in a
  separate `accounts` table; only hashes of session and reset tokens are stored.
- **The persona header is not a way into an account:** `X-User-Id` is accepted for demo personas only.
- **Personas never reach registered people:** a case raised by an account is private to the accounts' side. No demo
  persona sees it, acts on its approvals, tickets, conflicts or decisions, reads knowledge derived from it, finds it in
  the audit log, or sees who registered; the agent on a demo case is not told about it either. Only a registered
  administrator manages accounts. This holds locally and on the public demo.
- **Public demo:** an account sees the examples and its own requests; the agent stays off. Accounts last until the host restarts.
- **The first screen** offers sign-in, registration and "Explore as guest"; the personas appear only after the last.
- **No email service, so no password recovery by default:** reset links in the server log are a local development option
  (`PASSWORD_RESET_LOG_LINKS`), never on in public mode, where the host's log is not the person's.
- **Not added:** Google sign-in (needs an OAuth client per installation) and reset emails (need an email service).

### D80. The demo administrator gives up installation-wide controls once accounts exist
- **Decision:** the model, fault injection, the follow-up sweep and the sample-service reset change what every user of
  an installation gets. A demo persona is picked without a password, so while at least one registered account exists
  the server refuses these to every demo persona (`auth.PLATFORM_PERMS`), for direct API requests as well as in the UI,
  and records the refusal. A registered administrator keeps them.
- **Why not a warning:** a warning does not stop a passwordless visitor from switching the model or breaking every
  registered person's agent turns.
- **Unchanged:** without accounts the demo administrator keeps every control, so a local demo still works on its own;
  `/api/me` lists the withheld permissions (`locked_permissions`) so the UI can say why a control is missing.

### Not built (deliberately, to keep the scope small)
- Real Jira/GitHub/Slack/WhatsApp integrations: internal equivalents with the same guards; adding one = one tool.
- Token-by-token streaming of agent replies: turns are short on free tiers, and live tool progress already shows what the agent is doing.
- A vector database, Postgres, multi-instance deployment: see limitations.
