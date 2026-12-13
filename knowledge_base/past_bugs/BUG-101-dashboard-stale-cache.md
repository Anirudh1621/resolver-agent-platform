---
id: BUG-101
kind: past_bug
updated: 2026-07-18
---
# BUG-101: Dashboard showed stale numbers after deploy (resolved)

**Symptom:** Dashboard numbers did not change for ~2 hours after a deploy.
**Root cause:** Cache key did not include the build version, so old cached summaries were served.
**Fix:** Cache key includes build version; TTL 15 minutes. Verified via `dashboard.cache_refresh` logs.
**Lesson:** When numbers look "wrong", first check whether they are stale (cache) or
incorrect (calculation) by comparing the API output with a direct database query.
