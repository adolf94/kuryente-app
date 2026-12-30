# PLAN.md — Email Notifications (AWS SES via SMTP)

Status: Approved for implementation pending SES prerequisites (Section 7)
Scope locked: **Admin A1, A2, A4** + **User 1, 2, 3, 4, 6, 8**

## 1. Goal

Add email notifications via **AWS SES SMTP credentials**, configured entirely
through environment variables. Email supplements existing channels — admin SMS
(`backend-1/deps/textbee_sms.py`) and the Automate webhook
(`backend-1/deps/automate_notif.py`) are **not** removed or changed.

## 2. Configuration (env vars, no secrets in code)

Set in `backend-1/local.settings.json` (dev) and Azure Function App settings (prod).

| Var | Value | Default / fallback |
|---|---|---|
| `EMAIL_ENABLED` | `true` / `false`, mirrors `SMS_ENABLED` (`deps/textbee_sms.py:9`) | `false` |
| `SMTP_HOST` | `email-smtp.<region>.amazonaws.com` | — (required when enabled) |
| `SMTP_PORT` | STARTTLS port | `587` |
| `SMTP_USE_TLS` | `true` = STARTTLS (SES :587); `false` = plain (dev SMTP) | `true` |
| `SMTP_USERNAME` | SES SMTP username (from SES console, not IAM keys); empty = no auth (dev) | — |
| `SMTP_PASSWORD` | SES SMTP password | — |
| `EMAIL_FROM` | Verified SES sender identity, e.g. `noreply@adolfrey.com` | — |
| `EMAIL_FROM_NAME` | Display name for `EMAIL_FROM` | — |
| `ADMIN_NOTIFICATION_EMAIL` | Admin recipient for A1/A2/A4 | Falls back to `AUTOMATE_EMAIL` |
| `APP_BASE_URL` | Base URL for links in mail bodies | `https://kuryente.adolfrey.com` |
| `EMAIL_UNSUBSCRIBE_SECRET` | HMAC secret signing per-recipient unsubscribe tokens (§3.1) | — (required for unsubscribe links) |

No new Python dependencies: stdlib `smtplib` + `email.message`.
No `requirements.txt` change.

### Development SMTP (temporary, until SES credentials exist)

Local Mailpit container captures all mail — no real mail is ever sent in dev:

```bash
docker run -d --name kuryente-mailpit -p 1025:1025 -p 8025:8025 axllent/mailpit:latest
# SMTP: 127.0.0.1:1025 (plain, no auth)   UI: http://localhost:8025
docker stop kuryente-mailpit   # stop;  docker rm -f kuryente-mailpit  # remove
```

`backend-1/local.settings.json` (gitignored) is preconfigured for it:
`EMAIL_ENABLED=true`, `SMTP_HOST=127.0.0.1`, `SMTP_PORT=1025`,
`SMTP_USE_TLS=false`, empty credentials, `EMAIL_FROM=noreply@kuryente.local`.
**Switching to SES later is env-vars only**: point `SMTP_HOST`/`SMTP_PORT`/
`SMTP_USE_TLS=true` + SMTP credentials + verified `EMAIL_FROM` at SES.

## 3. Sender module — `backend-1/deps/email_notif.py` (new)

- `send_email(to, subject, body) -> bool`
  - Reads env **lazily inside the function** — never at import time (avoids the
    import-crash pattern in `deps/textbee_sms.py:6-9` when vars are absent).
  - If `EMAIL_ENABLED != true`: log and return `False` without touching SMTP.
  - `smtplib.SMTP(host, port, timeout=...)` → `starttls()` → `login()` → `send_message()`.
  - **Never raises**: logs exception, returns `False`. A mail failure must never
    fail a payment flow.
- `normalize_recipients(addresses) -> list[str]`: trim, lowercase, dedupe,
  basic email-shape validation, cap count.
- Template builders returning `(subject, text_body, html_body)` — multipart
  (plain-text fallback + HTML). HTML samples for review live in
  `email-templates/` (incl. `index.html` gallery); builders will generate
  from those designs with inline styles for email clients. Dates converted
  UTC → Asia/Manila for display (`pytz` already a dependency).
  One approved-template is shared by User 2 (auto) and User 3 (manual),
  parameterized by source.

### 3.1 Unsubscribe (user emails only)

Every user email footer carries an **"Unsubscribe from email notifications"
button only** — no waiver text in the email itself. Clicking the button opens
a confirmation page (sample: `email-templates/unsubscribe.html`) where the
**waiver is shown after the click**, before confirming: the recipient
acknowledges that opting out stops all email notifications (confirmations,
rejections, disconnect reminders), that they remain responsible for
monitoring timer/bills in the app, and that the app is not liable for
missed payments/disconnection caused by opted-out notifications.
Re-subscribe is via the admin/support chat.

Mechanism (implemented in `deps/email_notif.py` + `unsubscribe`/`unsubscribe/confirm`
routes in `function_app.py`; remaining: provision the `EmailOptOuts` Cosmos
container and set a real `EMAIL_UNSUBSCRIBE_SECRET` in prod):

- Button link: `{APP_BASE_URL}/unsubscribe?email=<addr>&token=<hmac>` where
  `token = HMAC-SHA256(EMAIL_UNSUBSCRIBE_SECRET, normalized_email)` —
  per-recipient, unguessable, no expiry. Sample files use `token=SAMPLE_TOKEN`.
- Landing page (after the click) shows the waiver + a **Confirm unsubscribe**
  button (no one-click accidental opt-out from mail-scanner link prefetch);
  "Keep receiving emails" closes with no change.
- Confirm records the address in a new Cosmos container `EmailOptOuts`
  (id = normalized email, `PartitionKey=default`, `UnsubscribedAt`).
- Enforcement: `send_email` filters opted-out recipients for **user** mail
  (admin A1/A2/A4 sends bypass — they go to the configured admin address and
  their samples have no unsubscribe button, since admin alerts are
  controlled by server config). This also filters User 8 broadcast and
  User 6 notify-list recipients.
- Invalid/missing token → confirmation page shows an error, records nothing.

## 4. Notification catalog

### Admin (recipient: `ADMIN_NOTIFICATION_EMAIL` → fallback `AUTOMATE_EMAIL`)

| ID | Notification | Trigger |
|---|---|---|
| A1 | Payment pending review — ACTION REQUIRED (amount, bank/method, payer name/email, payment ID) | `backend-1/function_app.py:705` (non-GCash pending), `:782` (GCash unmatched) |
| A2 | Payment auto-approved FYI (amount, days added, new `DisconnectTime`) | `backend-1/function_app.py:731` (`confirm_payment`), `:496` (`retry_payment`) |
| A4 | Power turned off — timer expired | Daily trigger `backend-1/function_app.py:836-854` |

### User (recipient: `PaymentBy.email` on the payment record)

| ID | Notification | Trigger |
|---|---|---|
| 1 | Payment received, pending review (amount, bank/method, estimated days; links to app) | `confirm_payment` pending branches (`:705`, `:782`) |
| 2 | Payment auto-approved (days added, new `DisconnectTime`, excess/credit) | `confirm_payment` GCash match (`:731`), `retry_payment` (`:496`) |
| 3 | Payment manually approved (same approved template, source = manual review) | `decide_payment` Approved branch (`:350-386`) |
| 4 | Payment rejected (amount + `Reason`, generic fallback text if empty) | `decide_payment` else branch (`:388-392`) |
| 6 | Manual payment recorded by admin (amount, method, days credited, new `DisconnectTime`) | `record_payment` (`:219-261`) → optional `NotifyEmails` list (Section 5) |
| 8 | Disconnect approaching — reminders at 3d and 1d before threshold | New check piggybacked on daily trigger (`:836`), see Section 6 |

Recipient guard for Users 1–4: skip + log when `PaymentBy.email` is missing or
the `no-email@kuryente.app` placeholder (`backend-1/function_app.py:662`).

### Explicitly out of scope

- Admin A3 (support escalation — stays on Automate webhook), A5–A8.
- User 5 (grace extension — fold note into User 1 if needed), User 7 (new bill),
  User 9 (power off to users), User 10 (rate change — fold into approved mails).
- In-app notification preference UI, user registry. (Email unsubscribe via
  signed link is in scope — see §3.1.)

## 5. User 6 — optional notify list

There is no user registry; manual payments store `PaymentBy` as free text
(`frontend/src/components/index/admin/AddPaymentDialog.tsx:108`,
`backend-1/function_app.py:237`). The admin optionally specifies recipients:

- **Frontend** (`AddPaymentDialog.tsx`): new optional `notifyEmails: string[]`
  form field — MUI `Autocomplete` (`multiple`, `freeSolo`) labeled
  "Notify users (optional)". Suggestions are distinct payer emails passed as a
  prop from `frontend/src/routes/admin/index.tsx` (payments already loaded at
  `:47`). Validate/dedupe before submit; reset with the form (`:58-66`).
  Existing free-text *Payment By* field unchanged.
- **Backend** (`record_payment`): normalize `body.notifyEmails` via
  `normalize_recipients`, store `NotifyEmails` on the payment record for audit,
  send after the timer update (`:251-261`), one send per recipient, each in
  try/except. Empty list = no email, payment unaffected. No fallback guessing
  from the free-text `PaymentBy`.

## 6. Scheduled logic — User 8 + Admin A4 (daily trigger, `function_app.py:836`)

The trigger runs daily at 06:05 UTC (14:05 PHT), just after the 2:00 PM PHT
disconnect time. Threshold = `max(DisconnectTime, ExtendedTimer)` (`:846-850`).

- **Reminder stage helper**: pure function
  `reminder_stage(now, threshold, sent) -> stage | None` for stages `3d`, `1d`,
  unit-testable without Cosmos DB or Tuya.
- **Dedup**: `ReminderSent` map keyed by threshold ISO string on the latest
  `TimerDetails` record, upserted via `add_to_app` (same pattern as
  `ExtendedTimer` at `:701`). Keying by threshold means an extension re-arms
  reminders correctly, and a new payment's fresh `TimerDetails` record resets
  them. Same mechanism with `PowerOffNotifiedFor` ensures **A4 emails once per
  threshold** — note the existing SMS at `:853` repeats daily; only the email
  gets the guard, SMS/device behavior is unchanged.
- **User 8 recipients**: new `get_distinct_payer_emails()` in
  `backend-1/deps/cosmosdb.py` — distinct dict-form `PaymentBy.email` values
  from `PaymentsUploads` plus any stored `NotifyEmails`; placeholder excluded.
  No recipients → log warning, no send.
- **User 8 content**: threshold date/time (Asia/Manila), days remaining,
  current daily rate from the timer record, link to pay.
- ⚠️ Do not test the trigger against the prod timer/device — stage logic is
  verified via the pure helper only.

## 7. SES prerequisites (block prod user mail until done)

1. Verify sender domain identity in SES: DKIM records, MAIL FROM SPF, DMARC.
2. **Request production access** — in SES sandbox, mail only delivers to
   verified recipient identities, so Users 1–4/6/8 will not reach payers
   until granted.
3. Generate SES SMTP credentials; store only `SMTP_USERNAME`/`SMTP_PASSWORD`
   (not IAM keys) in Function App settings.

## 8. Failure isolation & ordering

- All sends happen **after** the underlying record/timer write succeeds.
- `send_email` never raises; call sites do not add extra try/except except
  where looping over recipients (User 6, User 8).
- `decide_payment` already guards double-approval with 409 (`:347-348`), so
  User 3 cannot double-send from that path.

## 9. Verification

1. `python -m py_compile` on touched backend files; frontend build.
2. `EMAIL_ENABLED=false` locally: run every flow — payments succeed, mail is a
   logged no-op.
3. SES sandbox: send to a verified address only; confirm delivery + auth headers.
4. Manual checklist per trigger: pending (both branches), auto-approve,
   retry auto-approve, manual approve, reject with/without `Reason`,
   manual record with and without `NotifyEmails`.

## 10. Files touched

| File | Change |
|---|---|
| `backend-1/deps/email_notif.py` | New: SMTP sender, recipient normalization, templates |
| `backend-1/function_app.py` | Call sites for A1/A2/A4, Users 1–4/6/8; reminder stage helper |
| `backend-1/deps/cosmosdb.py` | `get_distinct_payer_emails()` |
| `frontend/src/components/index/admin/AddPaymentDialog.tsx` | Optional notify-emails Autocomplete |
| `frontend/src/routes/admin/index.tsx` | Pass known payer emails to the dialog |
| `backend-1/local.settings.json` | New env vars (dev values) |
