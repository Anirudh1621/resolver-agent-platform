# Eval results

`python -m evals.run_evals` writes `<timestamp>.md` (committed) and `<timestamp>.json` (git-ignored) here and
updates `latest.md`.

Each committed report is the raw output of one run against a real model: the model name, pass/fail per case,
every deterministic check, LLM calls, tokens and wall time. Runs on the free tier cover a few cases at a time,
because a full suite uses more requests than one day's quota allows.
