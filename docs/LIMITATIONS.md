# Known limitations and unresolved problems

## Status of verification (2026-12-25)
- **Verified on the development machine:**
  - The 130 platform tests and the sample service's 13 tests pass, also from a fresh clone that follows the README.
  - The web app type-checks and builds.
  - 35 Playwright tests pass in Edge against a seeded server: 13 user flows and 22 axe-core WCAG 2.1 AA scans
    (11 screens in both themes).
  - Every screen was also reviewed by screenshot at desktop, tablet and phone widths in both themes.
  - The live Gemini key, tool calling and the embeddings endpoint work.
- **Verified only in CI:** the Docker image. There is no Docker on the development machine, so the CI job builds the
  image and smoke-tests it: health check, web routes, authentication, uid 1000, data surviving a container restart,
  and the image's HEALTHCHECK.
- **Not verified:**
  - an actual deployment to Render or Hugging Face
  - load beyond the concurrency tests
  - retrieval quality on a corpus larger than the few dozen bundled documents
- **Live-model runs on the current code** (`gemini-flash-lite-latest`, free tier):
  - S2, S3, S4 and the six unseen-style cases E6-E11 pass.
  - S5 ends escalated, but only through the platform's enforced escalation: the model did not call the
    escalation tool itself.
  - **S1 (dashboard bug) failed all 5 runs today.**
    - Each run fixed one of the two causes (BOUNCED in three runs, the timezone in two) and opened a PR with a partial
      fix.
    - Nothing reaches production without an engineer's merge, and after a merge the requester is asked to confirm.
    - Even so, the agent does not finish this bug on its own on the free default model.
    - A single run with `gemini-3.5-flash` on 2026-12-13 found and fixed both causes.
  - See [EVALUATION.md](EVALUATION.md) for every run.

## Model / provider
- **Free-tier quotas are the binding constraint.**
  - Each model has its own daily quota. The bigger Flash models allow only a few dozen requests a day; flash-lite
    allows more.
  - A hard scenario uses 15-60 calls, so a public demo can exhaust a day's quota quickly.
  - When the quota is exhausted, the adapter fails fast with a clear message. The case keeps the input and retries
    later with back-off.
- Latency on the free tier varies widely by model:
  - `gemini-flash-latest`: 40-60 s per call (queued)
  - `gemini-flash-lite-latest` and `gemini-3.5-flash`: about 1-2 s
- **Default model `gemini-flash-lite-latest`.** It is fast and has the most free headroom.
  - Use `LLM_MODEL=gemini-3.5-flash` for the best quality on hard bugs, at a much smaller daily quota.
  - Groq's free tier gives more daily headroom.
- Small models are weaker at long tool chains: they may stop early, re-ask, or produce partial fixes.
  - The guards contain the damage, and the evals measure it.
  - The outcome check is enforced, but the model still chooses what to compare against. One run "verified" a partial fix
    against its own query instead of the ledger.
- Free-tier model names change often (`gemini-2.5-flash` is no longer offered to new keys).
  `python -m resolver.cli models` lists what your key can use.
- Free tiers may use prompts for model improvement: do not put real customer data in this demo.

## Product scope
- Tickets, PRs, notifications and approvals are internal records, not real Jira/GitHub/Slack/email.
  Each integration would be one more tool behind the same guards.
- "Deploy" means copying approved files into the prod copy of the sample service. That service has no staging or
  rollback, though a merge is refused if production changed since the attempt was made.
- Production verification after a merge is done by the agent through the API/DB on its next turn, not by a
  scheduled synthetic check.
- Stakeholders must open the case to participate; there is no inbound email/Slack channel.
- **Fact-checking of replies:**
  - After fix work, one extra model call compares the reply with what the platform recorded (attempts, test results,
    PRs, escalations) and corrects contradicting claims.
  - It is a model-based check, and other replies are constrained by the prompt only.
  - The audit log makes every claim verifiable.

## Engineering
- **Authentication** is a persona picker (the `X-User-Id` header).
  - Authorisation is enforced on every request and covered for every role by tests, but anyone can claim to be any user.
  - Replace `auth.current_user` with SSO/JWT before real use.
- **Single process:** SQLite, an in-process thread pool, and an in-process follow-up and retry worker.
  - Running several instances needs Postgres, a shared queue and distributed locks.
  - With `BACKGROUND_WORKERS=false`, failed turns are retried only by the Retry button.
- **Model-written code** (test runs and fix previews) runs in a separate process. It has:
  - a scrubbed environment (no API keys)
  - a timeout that kills the whole process tree
  - capped output and, on Linux, CPU, memory and file-size limits
  - a private copy of the data

  That contains accidents, not attacks: the code can still read files the server user can read. Use a container or VM
  per run for untrusted repositories.
- **Retrieval** is keyword-based (BM25) unless `EMBEDDINGS_ENABLED=true`.
  - Without embeddings, paraphrases that share no words may be missed.
  - With them, every search spends extra free-tier quota.
- Workspaces are full directory copies: fine for a small service, not for a large monorepo, where git worktrees
  would be used.
- **Conflict detection** relies on the model noticing contradictions. Only the *overwrite* is impossible (enforced
  in code). A contradiction phrased under a different topic key could be recorded as a separate decision.
- **Live updates** use an in-process event bus. Several API replicas would need a shared channel (Postgres
  LISTEN/NOTIFY or Redis) so every browser gets every change notice.
- **No token streaming:** agent replies arrive whole when a turn ends. While the agent works, the case shows which
  tools it is running, not partial text.
- **Bundle size:** the web app shell is about 190 KB gzipped. Pages load on demand; the pages with charts add about
  140 KB.
- **Render's free tier** has no persistent disk: data resets on every redeploy and whenever the idle instance is
  spun down.
- **Legacy audit rows:** older databases contain hundreds of idle follow-up-sweep audit rows written before the
  worker became quiet. The audit view hides them unless you filter for `followups`; they are not deleted.

## Lessons from live runs, now enforced in code
Principle: anything that must always happen is enforced in code, not left to the prompt.
- **Escalation.** In a Scenario 5 run, the agent used all 3 attempts, never escalated, and claimed the tests passed.
  - Now, when the last allowed attempt fails, `run_tests` creates the escalation ticket and notifies engineering itself.
  - The agent can enrich that ticket but cannot skip it.
- **Outcome before a pull request.** In S1 runs, the agent opened a PR as soon as its tests passed, even when a hint
  told it to check the outcome first.
  - `open_pull_request` now refuses until the agent has replayed the request against that attempt's code and stated
    what it compared.
  - The comparison is shown to the reviewer.
- **Requester questions go in the reply.** In Scenario 2, the agent had hidden its questions in a notification.
  `notify_stakeholder` now refuses to notify the person who wrote the latest message.
- Earlier runs also surfaced, and led to fixes for:
  - query strings rejected in API calls
  - a readable seed script that gave the answers away
  - a useless reply when the step budget ran out
  - the agent promising future work and then ending its turn
  - an eval that passed a partial fix
