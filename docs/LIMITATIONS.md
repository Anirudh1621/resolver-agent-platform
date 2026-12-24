# Known limitations and unresolved problems

## Status of verification
- **The 60 platform tests and the sample service's 13 tests pass.** Together they cover all guards, flows, failure
  paths, the adapter (mocked HTTP), the API's permission scoping, the event stream and hybrid retrieval.
- **The web app type-checks and builds.** Every page was driven in headless Edge at desktop (1440 px), tablet
  (820 px) and phone (390 px) widths, in light and dark themes, with no console errors. There are no automated
  browser tests in the suite yet.
- **Not verified here:** the Docker image was not built on this machine (no Docker available), and semantic
  retrieval was tested with a deterministic fake embedder, not against a live embeddings endpoint.
- **Live-model runs (Gemini free tier) so far:**
  - Scenarios 2, 3, 4 and 5 pass on `gemini-flash-lite-latest`. Scenario 3 also passes on `gemini-flash-latest`.
    See docs/EVALUATION.md for the table.
  - Scenario 1 (dashboard bug) on `gemini-3.5-flash`: the agent found both root causes, fixed them in one attempt,
    passed the tests and opened a PR, and the outcome check confirmed that the fixed dashboard matches the ledger.
    The run was marked FAIL only because the daily quota ran out on its final reply.
  - On flash-lite, Scenario 1 is flaky. It sometimes fixes only the timezone cause, which the outcome check now
    catches, or it stops before opening a PR.
- The live runs surfaced real defects, and these were fixed:
  - query strings were rejected in API calls
  - the agent could read the seed script, which gives the answers away
  - the reply was useless when the step budget ran out
  - the agent promised future work and then ended its turn
  - an eval that passed a partial fix

## Model / provider
- **Free-tier quotas are the binding constraint.** Gemini's free tier allows about 20 requests/day per model on
  the Flash models. A hard scenario uses 15-25 calls, so one Scenario 1 run can use up a day's quota. Each model
  has its own quota. When the daily quota is exhausted, the adapter fails fast with a clear message instead of
  retrying.
- Latency on the free tier varies widely by model:
  - `gemini-flash-latest`: 40-60 s per call (queued)
  - `gemini-flash-lite-latest` and `gemini-3.5-flash`: about 1-2 s

  The default is flash-lite, for speed and quota. Use `LLM_MODEL=gemini-3.5-flash` for the best quality on
  hard bug runs, or Groq's free tier for more daily headroom.
- Small/free models are weaker at long tool chains: they may stop early, re-ask, or produce partial fixes.
  Guards contain the damage, and the eval suite measures it: the outcome check re-runs the PR'd code against the
  ledger.
- Free-tier model names change often (`gemini-2.5-flash` is no longer offered to new keys).
  `python -m resolver.cli models` lists what your key can use.
- Free tiers may use prompts for model improvement: do not put real customer data in this demo.

## Product scope
- Tickets, PRs, notifications and approvals are internal records, not real Jira/GitHub/Slack/email.
  Each integration would be one more tool behind the same guards.
- "Deploy" is copying approved files into the prod copy of the sample service. There is no CI, staging or rollback.
- Production verification after merge is done by the agent through the API/DB when it next runs, not by a
  scheduled synthetic check.
- Stakeholders must open the case to participate; there is no inbound email/Slack channel.
- The agent's replies are not automatically fact-checked against its tool results. Claims about actions are
  constrained by the prompt, and the audit log makes them verifiable.

## Engineering
- Authentication is a user picker (`X-User-Id` header). Authorisation is enforced, but anyone can impersonate a user.
  Replace `auth.current_user` with SSO/JWT for real use.
- Single process: SQLite, in-process thread pool, in-process follow-up worker. Running several instances needs
  Postgres, a shared queue and distributed locks.
- Retrieval is keyword-based (BM25) unless `EMBEDDINGS_ENABLED=true`. Without embeddings, paraphrases with no shared
  words may be missed; with them, every search spends extra free-tier quota.
- Workspaces are full directory copies (fine for a small service, not for a large monorepo, where git worktrees would be used).
- Test runs execute model-written code in a subprocess on the host without OS-level sandboxing. A container or
  VM per run is needed for untrusted repositories.
- Conflict *detection* relies on the model noticing contradictions. Only the *overwrite* is impossible
  (enforced in code). A contradiction phrased under a different topic key could be recorded as a separate decision.
- Live updates use an in-process event bus. Several API replicas would need a shared channel (Postgres
  LISTEN/NOTIFY or Redis) so every browser gets every change notice.
- Agent replies arrive whole when a turn ends, not token by token. Progress while the agent works shows which tools
  it is running, not partial text.
- The web app shell is about 190 KB gzipped. Pages load on demand; the pages with charts add about 140 KB.
- On Render's free tier the filesystem is ephemeral: data resets on redeploy or sleep.
