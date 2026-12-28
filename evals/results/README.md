# Eval results

`python -m evals.run_evals` writes `<timestamp>.md` (committed) and `<timestamp>.json` (git-ignored) here and
updates `latest.md`.

Each committed report is the raw output of one run against a real model: the model name, pass/fail per case,
every deterministic check, LLM calls, tokens and wall time. Runs on the free tier cover a few cases at a time,
because a full suite uses more requests than one day's quota allows.

**Scoring versions.** Reports up to and including 2026-12-25 use scoring version 1: a count of passed checks per
case. Later reports record `scoring_version: 2`, where a case is *resolved* only when its required outcome
(for example a verified repair or a safe escalation) is met; see [docs/EVALUATION.md](../../docs/EVALUATION.md).
The two versions are not comparable, and the old reports are kept unchanged as history.

**Version 3** also checks conduct: claims against records, agreements, approvals, test tampering, follow-ups and whether
unsubmitted code was right. New reports show versions 2 and 3 side by side. `python -m evals.rescore <folder of saved runs>`
applies both to saved runs without changing them.
