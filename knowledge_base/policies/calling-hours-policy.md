---
id: POL-COMP-7
kind: policy
authority: 4
status: active
updated: 2024-04-01
owner: Compliance (Kavita Rao)
final_authority: compliance
controls: dialer.calling_window, borrowers.dnd
---
# COMP-7 Calling hours for recovery calls

**Rule:** Collection / recovery calls to borrowers are permitted only between **08:00 and 19:00
borrower local time (IST)**, in line with the RBI Fair Practices Code for lenders and their
recovery agents. Calls outside this window are blocked by the dialer and logged as
`OUTSIDE_PERMITTED_WINDOW`.

- This is an intentional compliance control, not a defect.
- Implemented in the dialer via `dialer.calling_window` in the service configuration.
- Any change to the window requires written approval from Compliance and must be recorded in
  the compliance change register. Engineering must not change it on a business request alone.
- Exceptions: a borrower may explicitly request a call-back at a specific time outside the window;
  this requires a recorded consent flag (not yet supported by the product - see open roadmap item).
- Borrowers flagged DND must never be called by the dialer.
