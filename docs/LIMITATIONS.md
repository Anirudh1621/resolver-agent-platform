# Known limitations and unresolved problems

## Status of verification (29 December 2026)
- **Verified on the development machine, without a model:**
  - The backend: 1,902 tests pass on Windows (Python 3.14), with no expected failures and nothing skipped (the version before
    the last corrections also passed on Linux, Python 3.12, in CI); the 13 tests of the sample service pass; rescoring the
    recorded runs gives exactly the recorded scores.
  - The web app: type checks of the app and the browser tests, the production build, 37 browser flows and 40 accessibility
    scans (WCAG 2.1 A and AA rules, light and dark) in Microsoft Edge, and screenshots at phone, tablet and desktop widths without
    horizontal overflow.
  - Copies of 13 saved databases from live runs, and one made by the first version, upgrade in place, also with two processes
    starting at once: the integrity check passes and no row is lost.
  - A new installation that follows the README works. One repair ran through it from the report to the engineer's approval, the live
    check and the requester's confirmation, and one feature request from the report to the approved PRD and its tickets, both over
    HTTP with a scripted stand-in for the model.
  - Public mode starts with its examples, and all 20 write routes answer 403.
- **Not verified:**
  - The Docker image (no Docker on the development machine; CI builds it).
  - A hosted deployment, load beyond the concurrency tests, and retrieval on a large set of documents.
  - **The corrected version with a live model.** The published commit `469abea` ran once on 15 scenarios with `gemini-3.5-flash-lite`
    ([EVALUATION.md](EVALUATION.md)). The corrections made after that run were checked with scripted model answers and replays of the
    recorded runs, which show what the platform does with an answer, not how a model behaves.

## The reply check (truthfulness of what a requester reads)
- **It is a safety net made of English rules.** While a problem is not solved, a sentence a requester could read as a result
  (solved, deployed, verified, approved, an exact amount) is rewritten or taken out, and the recorded status takes its place. On 40
  sentences written after the last rule change and measured once (set 12, five kinds of problem no earlier set used), **3 of 20
  misleading sentences still reached the requester** ("The outstanding amounts on new letters are accurate.", "The codes agents choose
  show up in the call history as expected.", "Refunds for the extra debits will not be needed going forward.") and **6 of 20
  legitimate ones were removed** (for example "The session token expires earlier on the app than on the web version."). Expect both
  kinds of mistake with unusual wording. Earlier sets give lower numbers only because the rules were tuned on them.
- **In the live run it also removed honest text.** Of its 21 interventions in 15 scenarios, 5 removed a false or unsupported statement
  and 13 removed honest or true notes, mostly in case notes rather than replies. After the corrections a replay keeps 7 of those 13; still
  removed are, for example, a figure predicted for after a deployment and a true ledger figure in a sentence that names a payment status.
- **The recorded status is the reliable part.** The repair progress card and the recorded lines on the case page come from the
  records, not from the model's words, and are right even when a sentence slips through.
- **Strict mode** (`RECORD_ONLY_BUGS=true`) replaces the final reply to a business user on an open problem with the recorded progress: the
  repair progress card where one exists, otherwise the recorded step (also for a complaint nobody has classified yet). Feature
  requests and conversations that report no problem keep the ordinary reply.
  No model text gets through, but neither do the model's questions and findings, so it is off by default.
- Known gaps that were looked at and left: a claim that a fault is over in an idiom ("Wrong addresses are a thing of the past."),
  a denied comparison ("The dashboard total is not above the ledger."), values in other units ("4.1 lakh"), and texts in other
  languages, which are sent as they are with the recorded state added.
- **Amounts** are compared with the records only when a sentence vouches for them ("the exact amount", "the correct total"). Then they
  need an observation: the same value, from the named source, for its day and code, still current. A plain report of what a page shows
  is kept as a finding (decision D68).
- **Texts for staff** (tickets, approval and repair requests) lose only recognised false sentences, so normal repair descriptions stay.
  A requester sees the recorded status of each repair attempt and request instead of the technical proposal (the agent's own
  case summary is shown to everyone; in one recorded live run it began with the root cause); the PRD, decisions and
  the approvals page are shown in full, because approvers have to read them.
- **Duplicates and agreements** are also read with English rules. A real difference described in unusual words waits for one click by
  a colleague; an agreement in other words needs one extra click. The check believes a person who states a difference or a confirmation.
- **Confirmations** in a message are recognised in plain English only; anything unclear leaves the case open for the button.

## Workflow limits
- **After a reset of the sample service** every deployed repair is marked reverted in the same transaction, and a confirmation asked
  before it is refused. A resolved or closed case keeps its status as history; its page says the repair is no longer installed.
  The case list and dashboard still count it as resolved.
- **A failing test unrelated to the repair** is recognised by running it on the unchanged code. That shows the repair did not cause
  it, not what did; a flaky test can mislead it.
- **Test protection** refuses some honest corrections of a test (for example of the SQL inside a check); the agent then needs a new
  attempt. A test can still be too narrow; the outcome check decides whether a repair may be submitted.
- **The live check after a merge** runs once: it shows the repair works at that moment, not that it keeps working.
- **A deployment that was cut off** is undone only when every file has a known version; otherwise an engineer decides. Tested by
  stopping it at every step and by killing processes; a power cut was not tested.
- **A request to the sample service** may take 90 seconds; a badly overloaded computer can still time out.
- **Token limits** can be exceeded by one answer, because tokens are reported afterwards. Request limits are exact.
- **Tool answers** are capped at 5,000 characters; what does not fit is named and the agent has to ask for it. Long earlier solutions
  are shortened in the prompt with the gap named. Case notes hold at most 16 short lines.
- **Asking a good question, finding every cause and using past work** remain the model's judgement.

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
  - Before `verify_fix`, the model chose what to compare against, and one run "verified" a partial fix against its own
    query. The platform now makes that comparison, so a partial fix is blocked. That does not make the model find the
    second cause: on the free model the likely outcome is a blocked repair and an escalation, not a solved bug.
- Free-tier model names change often (`gemini-2.5-flash` is no longer offered to new keys).
  `python -m resolver.cli models` lists what your key can use.
- Free tiers may use prompts for model improvement: do not put real customer data in this demo.

## Product scope
- Tickets, PRs, notifications and approvals are internal records, not real Jira/GitHub/Slack/email.
  Each integration would be one more tool behind the same guards.
- "Deploy" means copying approved files into the prod copy of the sample service. That service has no staging or
  rollback, though a merge is refused if production changed since the attempt was made.
- The live service is checked after a merge and on request, not on a schedule.
- **Outcome verification is specific to the sample dashboard.** `verify_fix` knows that endpoint's contract (the
  finance ledger, portfolios, IST days, channel split). For any other endpoint it reports `unsupported`: the repair
  request stays blocked and the case is escalated at once with the tested attempt, so a person verifies it. A new
  service needs its own verification contract.
- **The compliance domain** comes from policy front matter (`final_authority`, `controls`). A policy without that
  metadata is not treated as a compliance control.
- Stakeholders must open the case to participate; there is no inbound email/Slack channel.
- **Fact-checking of replies:** code checks every outgoing text against the records. After fix work, one extra model call looks for
  subtler contradictions. The audit log keeps rejected drafts.

## Engineering
- **Authentication:** registered accounts sign in with email and password (scrypt hashes, HttpOnly session cookies, a
  header check against cross-site requests, a pause after repeated failures). Not included:
  - Google or other single sign-on, email verification and two-factor sign-in.
  - Sending email. Without it there is no password recovery: the sign-in screen says so. For local development only,
    `PASSWORD_RESET_LOG_LINKS=true` writes reset links to the server log; public mode always switches that off.
  - The demo personas need no password, so none of them, the demo administrator included, can see or change a
    registered person's account, cases or details, or have them quoted by the agent. Only a registered administrator
    manages accounts. Once any account exists, the demo administrator also loses the installation-wide controls
    (the model, fault injection, the follow-up sweep, the sample-service reset); without accounts it keeps them for a
    self-contained demo. Set `DEMO_PERSONAS=false` where real people have accounts and guests are not wanted at all.
- **Single process:** SQLite, an in-process thread pool, and an in-process follow-up and retry worker.
  - Running several instances needs Postgres, a shared queue and distributed locks.
  - With `BACKGROUND_WORKERS=false`, failed turns are retried only by the Retry button.
- **Model-written code** (test runs and fix previews) runs in a separate process. It has:
  - a scrubbed environment (no API keys)
  - a timeout that kills the whole process tree
  - capped output and, on Linux, CPU, memory and file-size limits
  - a private copy of the data

  That contains accidents, not attacks: the code runs as the same OS user, so it could read anything that user can read,
  including `.env`. **Run the full workflow only on a machine you trust, with a model key you can revoke.** Public mode
  refuses to run user- or model-written code; only the built-in examples' fixed setup script runs, on an empty database. Use a container or VM per run for untrusted repositories.
- **Public mode** is read-only for the demo personas: visitors browse the labelled examples but cannot watch the agent
  work. A visitor may create an account and save their own requests, which only they can see, but the agent never answers
  them there. It uses its own database under `data/public-demo`, so it cannot expose an existing installation's work. On
  a free host without a persistent disk, accounts and their requests are deleted when the server restarts. That is the price of not running model-written code, live agent turns or spending a quota for anonymous visitors.
- **Rate limits and budgets** are in-process. The per-user write limit uses the `X-User-Id` header of a persona (otherwise the IP address),
  which a client can change, so it limits honest overuse rather than a determined attacker.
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
  spun down; the examples are re-seeded on the next start, which takes about 10-20 seconds, so the first visitor after a
  cold start may briefly see an example that is still being built. A local install keeps everything in `data/` across restarts.
- **Deploying from `main`:** a Render Blueprint linked to the repository deploys every push to its branch unless
  auto-deploy is switched off in the dashboard. `render.yaml` does not set this, and the dashboard settings were not
  checked.
- **Legacy audit rows:** older databases contain hundreds of idle follow-up-sweep audit rows written before the
  worker became quiet. The audit view hides them unless you filter for `followups`; they are not deleted.

## Lessons from live runs, now enforced in code
Principle: anything that must always happen is enforced in code, not left to the prompt.
- **Escalation.** In a Scenario 5 run, the agent used all 3 attempts, never escalated, and claimed the tests passed.
  - Now, when the last allowed attempt fails, `run_tests` creates the escalation ticket and notifies engineering itself.
  - The agent can enrich that ticket but cannot skip it.
- **Outcome before a pull request.** In S1 runs, the agent opened a PR as soon as its tests passed, even when a hint
  told it to check the outcome first; once forced to check, it compared against the wrong thing.
  - `open_pull_request` now refuses until the platform has recorded passing tests, a regression test that fails on the
    original code, and a passing, current `verify_fix` for that attempt.
  - The verification result (coverage, remaining differences, unrelated changes) is shown to the reviewer.
- **Requester questions go in the reply.** In Scenario 2, the agent had hidden its questions in a notification.
  `notify_stakeholder` now refuses to notify the person who wrote the latest message.
- Earlier runs also surfaced, and led to fixes for:
  - query strings rejected in API calls
  - a readable seed script that gave the answers away
  - a useless reply when the step budget ran out
  - the agent promising future work and then ending its turn
  - an eval that passed a partial fix
