# Screenshots of the current build

Taken on 2026-12-25 from a fresh install, with the three seeded **Example** cases. A setup script
(`resolver/demo.py`) wrote those cases without a model, and the app labels them as examples. No live model ran for
these screenshots. The screenshots one folder up are older: they show real model output from development runs, captured
before verified repair, approval fingerprints and public mode existed.

| File | What it shows |
|---|---|
| `blocked-repair.png`, `blocked-repair-light.png` | A fix whose tests pass and whose regression test is proven, but whose outcome does not match the ledger (0 of 26 days), so the repair request is blocked. |
| `escalation.png` | Three failed attempts, then the platform escalated with a ticket and production is unchanged. |
| `approved-prd.png` | A PRD approved for one exact version, with the tickets created from it. |
| `activity.png` | The activity timeline, attributed to the example setup script rather than the agent. |
| `phone-case.png` | A case on a 390 px wide phone. |
| `public-demo.png`, `public-demo-case.png`, `public-demo-phone.png` | `PUBLIC_MODE=true`: the read-only banner, the reply box replaced by a note, and no way to create requests. |
