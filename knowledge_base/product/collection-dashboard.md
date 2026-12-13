---
id: DOC-DASHBOARD
kind: doc
updated: 2026-08-02
---
# Collection dashboard

The collection dashboard shows, per business day and optional portfolio (PL, BNPL, CC):
total collected, number of transactions, and a breakdown by payment channel
(UPI, NACH, CASH, PAYMENT_LINK).

- API: `GET /dashboard/summary?date=YYYY-MM-DD&portfolio=PL`
- Code: `collections_app/dashboard.py` (`collection_summary`)
- Data: `payments` joined with `loans` (portfolio). Results are cached for 15 minutes
  (`dashboard.cache_refresh` in logs), so very recent payments can take up to 15 minutes to appear.
- Users: collections managers, ops executives, finance.
- Known history: BUG-101 (stale cache after deploy) was fixed in 2026-07.
