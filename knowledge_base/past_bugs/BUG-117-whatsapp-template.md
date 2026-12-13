---
id: BUG-117
kind: past_bug
updated: 2026-05-02
---
# BUG-117: Customers not receiving WhatsApp reminders (resolved - configuration)

**Symptom:** Reminder delivery dropped to zero on 2026-04-28.
**Root cause:** `whatsapp.template_name` was switched to a template still pending Meta approval;
the provider returned error 132001 for every message.
**Resolution:** Config reverted to the last approved template; no code change. Added the
`approved_templates` guard so the failure is explicit.
**Classification:** configuration / operational issue (initially mis-filed as a bug).
