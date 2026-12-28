---
id: DOC-REPORTS
kind: doc
updated: 2026-06-20
owner: Finance (Neha Verma)
final_authority: finance
controls: reports.export_allowed_roles
---
# Reports and exports

An export of collections (payments with loan, portfolio, amount, status, channel, timestamp)
already exists: **Reports > Exports > Download CSV**, backed by `GET /reports/export`.

Access is controlled by configuration `reports.export_allowed_roles`, currently
`manager` and `admin`. Ops executives are denied (`reports.export_denied` in the logs).
Granting access to another role is a configuration change that needs the data owner's
(Finance) approval because exports contain borrower-level payment data.
