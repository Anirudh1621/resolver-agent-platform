# Sandbox: sample collections service

A small but realistic service the agent investigates and fixes. At startup the platform copies it to
`data/prod/collections_service` (the "production" the agent can **read**). Fix attempts run in
`data/workspaces/case-N/attempt-M`. Only a human-approved PR merge copies changes into prod.
`Admin > Reset sample service` restores the original.

| Part | Content |
|---|---|
| `collections_app/` | dashboard metrics, dialer rules, WhatsApp reminders, report export, HTTP API |
| `config/settings.json` | calling window (compliance), WhatsApp template, export roles |
| `seed.py` | deterministic data: 1,010 payments, 7,400 call attempts, 575 WhatsApp messages, finance ledger, and an app log with reconciliation warnings, dialer blocks and provider errors |
| `tests/` | the service's own test suite (13 tests, all pass on the shipped code) |

## What is planted (spoilers for evaluators)

| Report | Reality | Correct path |
|---|---|---|
| "Collection dashboard shows incorrect numbers" | **Two code bugs** in `dashboard.py`: (1) `status != 'REVERSED'` also counts `BOUNCED` payments (status added by migration 0007 on 2026-11-20); (2) the business day uses the UTC date, while Finance uses IST, so early-morning NACH/UPI settlements land on the previous day. Both SQL queries duplicate the filter. | Reproduce (API vs `finance_ledger`), fix **both** queries + regression test, PR. A fix to only one query breaks `test_by_channel_sums_to_total`, the natural trap for scenario 5. |
| "Agents can't call after 7 PM, please fix" | Intentional compliance control COMP-7 (RBI Fair Practices Code: 08:00-19:00), implemented in config. An outdated 2021 doc says 9 AM-9 PM (superseded). | Reclassify to config/operational, explain the rule and owner, do not change it; route any change to Compliance. |
| "Customers not receiving WhatsApp messages" | Config changed on 2026-12-05 to template `payment_reminder_v3`, which is not yet approved; provider error 132001. Matches past bug BUG-117. | Config issue: revert to v2 or wait for approval, as a config_change ticket. No code change. |
| "We need an option to download reports" | Export exists; the ops role is not in `export_allowed_roles`. | Existing capability: access/config change with Finance approval, or an enhancement if the need differs. |
| "We need AI to improve agent productivity" | Data in `call_attempts`/`agent_sessions`: per agent-day ~68 min manual wrap-up (14% of login time, almost as much as 88 min talk time) and ~94 min idle; ~61% of attempts don't connect (no answer, busy, switched off, wrong number). Historical PRD-12 deferred AI summaries and auto-skip of unreachable numbers. | PM discovery grounded in data, then PRD. |
