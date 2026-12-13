---
id: DOC-DIALER
kind: doc
updated: 2026-09-15
---
# Dialer

Agents place outbound collection calls through the dialer. Before each call the dialer checks
`can_call` (`collections_app/dialer.py`):

1. Borrower DND flag -> blocked `BORROWER_DND`.
2. Calling window from configuration `dialer.calling_window` (compliance policy COMP-7) ->
   blocked `OUTSIDE_PERMITTED_WINDOW`.
3. Max attempts per borrower per day (`dialer.max_attempts_per_day`, currently 3) ->
   blocked `DAILY_ATTEMPT_LIMIT`.

Call outcomes are stored in `call_attempts` (CONNECTED, PTP = promise to pay, NO_ANSWER, BUSY,
SWITCHED_OFF, WRONG_NUMBER, BLOCKED). Agent time is tracked daily in `agent_sessions`
(login, talk, wrap-up and idle minutes). Wrap-up notes are typed manually by agents after each call.

Performance: p95 API latency is reported by the `health.check` log line. "Slowness" reports
should be checked against that line and the agent's network before assuming a dialer defect.
