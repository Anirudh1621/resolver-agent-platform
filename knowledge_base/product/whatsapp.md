---
id: DOC-WHATSAPP
kind: doc
updated: 2026-10-01
---
# WhatsApp reminders

Payment reminders are sent through the WhatsApp Business API using pre-approved message
templates. The active template is configured in `whatsapp.template_name`; only templates in
`whatsapp.approved_templates` (approved by Meta) can be sent.

Common provider error codes:
- `132001` - template name does not exist / not approved for the language. Usually a
  configuration problem: the configured template is not approved yet. Fix by reverting the
  configuration to an approved template or waiting for Meta approval. Not a code defect.
- `131026` - receiver incapable of receiving the message (no WhatsApp on that number).
- Borrowers without WhatsApp opt-in must not be messaged.

Configuration changes to templates are an operational change owned by Collections Ops and
should be approved by an engineer on call before being applied.
