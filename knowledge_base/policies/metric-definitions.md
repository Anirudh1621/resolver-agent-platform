---
id: POL-FIN-METRICS
kind: policy
authority: 4
status: active
updated: 2026-11-21
owner: Finance (Neha Verma)
---
# Collection metric definitions (Finance-approved)

- **Collected amount** for a business day = sum of payments with status `SUCCESS` only.
  `REVERSED` and `BOUNCED` payments are never counted as collected.
- `BOUNCED` was introduced on 2026-11-20 (migration 0007) for NACH returns. Before that,
  bounced NACH presentations were not recorded at all.
- **Business day** = the IST (Asia/Kolkata) calendar day of the payment. Payment timestamps
  are stored in UTC, so a payment at 00:30 IST on 2 Dec is stored as 1 Dec 19:00 UTC and
  must count towards 2 Dec.
- The **finance ledger** (`finance_ledger` table) is the source of truth for settled amounts.
  The collection dashboard total must reconcile with the ledger for every business day and
  portfolio. The nightly reconciliation job logs any difference.
- The dashboard's channel breakdown must always sum to the dashboard total.
