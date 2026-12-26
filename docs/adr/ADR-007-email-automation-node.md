# ADR-007

## Title

Email Automation Node with Template Rendering and Configurable Delivery

## Status

Accepted - implemented on 2026-12-19 (first end-user automation feature after the MVP).

Builds on:

- [ADR-005 - MVP Execution Engine and SPA Frontend Integration](ADR-005-mvp-execution-engine-and-spa.md)
- [ADR-006 - Bespoke UI Design System and Editor Interaction Model](ADR-006-bespoke-ui-design-system.md)

## Context

The MVP could call APIs and branch on conditions, but an end user still could
not complete a common automation: "when this happens, send a person an email."
Requiring a custom HTTP node plus an external mail service was too technical,
and the editor had no way to interpolate run data into a message.

The requirement was to make email feel like a first-class node while keeping
delivery configurable: zero-setup for local development, and straightforward
SMTP configuration for real deployments. No new frontend dependency, queue, or
third-party service was introduced for this feature.

## Decision

1. **Add an `email_send` node type to the synchronous engine.**
   - Config fields: `to`, `subject`, `body`, optional `from_email`, `cc`, `bcc`,
     and `content_type` (`plain` or `html`).
   - Recipients may be a string, comma/semicolon/newline separated list, or a
     JSON list. Each address is validated with Django's validator.
   - Delivery uses `django.core.mail.EmailMultiAlternatives`, so the existing
     Django email backend abstraction remains the only delivery path.

2. **Render `{{path}}` placeholders against the execution context.**
   - A string consisting of exactly one placeholder preserves the resolved
     value's type; embedded placeholders are interpolated as text.
   - Available roots are `input`, `last`, and `nodes.<node-uuid>`.
   - Existing value specs (`{"from": ...}`, `{"path": ...}`, `{"literal": ...}`)
     are rendered too, and condition fields now accept the same syntax.

3. **Return a safe, inspectable node output.**
   - The run detail shows recipient lists, subject, sender, content type, send
     count, and a bounded body preview.
   - SMTP credentials are never stored in the graph or returned in run output.
   - Missing recipients, subjects, bodies, invalid addresses, invalid content
     types, and delivery failures become explicit `NodeExecutionError`s.

4. **Configure delivery through Django settings and environment variables.**
   - Shared `email_settings()` in `config.settings.base` supplies safe defaults.
   - Local and production settings re-resolve them after reading `.env`.
   - The default backend is console; local `.env` uses the file-based backend so
     developers can open captured messages in `backend/.emails/`.
   - Real deployments switch to `smtp.EmailBackend` with standard Django
     `EMAIL_*` variables; no code change is required.

5. **Expose the node in the editor as a normal palette item.**
   - `WorkflowNodeCard` registers `email_send` with a mail icon and emerald tone.
   - The palette, empty-state shortcut, inspector node-type select, and minimap
     all include it.
   - Inspector presets provide "Welcome email" and "Notification" configs, with
     hints showing the supported fields and placeholder syntax.
   - The default run payload now contains `name` and `email`, so a fresh
     trigger-to-email workflow runs successfully without editing JSON first.

## Alternatives considered

- **Use an HTTP node to call SendGrid/Mailgun directly:** rejected because it
  would force every user to own provider credentials in node config and would
  leak secrets through graph JSON and run history.
- **Create a separate `EmailTemplate` model:** rejected for this increment; JSON
  config plus snapshots already versions the message with the graph. A template
  library can be added later without changing the node contract.
- **Require Celery/Redis before email works:** rejected for this feature. Django's
  email backend is synchronous but adequate for the MVP, and this keeps the
  release independently shippable. Async delivery remains the next ADR-sized
  change.
- **Store raw HTML/plain text in a Django template file:** rejected because the
  editor would no longer be self-contained and workflow snapshots would not
  capture the message body.

## Consequences

- A non-technical user can now build a complete "trigger → send email" workflow
  in the visual editor and inspect the result in the Runs tab.
- Local development produces real, inspectable email files without external
  credentials, while production SMTP is a configuration-only change.
- The engine now has a small templating layer. New node types should reuse
  `resolve_value`/`render_template` rather than parse context values themselves.
- Sending remains synchronous, so a slow SMTP server still blocks a run. This is
  acceptable for the MVP; the next feature should move execution to a queue.
- Email body length is capped at 20,000 characters to keep run records and
  output previews bounded.
