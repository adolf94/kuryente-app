# TASK.md — Email Notifications (AWS SES via SMTP)

Companion to `PLAN.md`. Scope: **Admin A1, A2, A4** + **User 1, 2, 3, 4, 6, 8**.
Provider: AWS SES via SMTP. Config via env vars (no `SES_` prefix — see PLAN.md §2).

## Phase 0 — Dev SMTP (temporary, done) + SES prerequisites

- [x] Start local Mailpit dev SMTP (`kuryente-mailpit`, SMTP `127.0.0.1:1025`, UI http://localhost:8025) and point `local.settings.json` at it (`SMTP_USE_TLS=false`, no auth) — see PLAN.md §2

- [ ] Create/verify SES domain identity for `EMAIL_FROM` domain (DKIM, MAIL FROM SPF, DMARC)
- [ ] Generate SES SMTP credentials (console → SMTP settings)
- [ ] Request SES production access (sandbox blocks unverified recipients)
- [ ] Add env vars to `backend-1/local.settings.json`: `EMAIL_ENABLED`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `EMAIL_FROM`, `ADMIN_NOTIFICATION_EMAIL`, `APP_BASE_URL`
- [ ] Add same vars to Azure Function App settings (prod)

## Phase 1 — Sender module

- [x] Create `backend-1/deps/email_notif.py`
  - [x] `send_email(to, subject, body) -> bool` — lazy env read, STARTTLS on `SMTP_PORT` (default 587, `SMTP_USE_TLS`), timeout, never raises, no-op + log when `EMAIL_ENABLED != true` — smoke-tested against Mailpit (delivered, captured in UI)
  - [x] `normalize_recipients(addresses)` — trim/lower/dedupe/validate/cap
  - [x] Sample HTML mockups for review: `email-templates/` (User 1, 2/3, 4, 6, 8 + Admin A1/A2/A4 + `index.html` gallery) — approved sample also delivered via dev SMTP multipart to Mailpit
  - [x] Template builders (multipart text+HTML from the approved samples) in `backend-1/deps/email_templates.py`: pending, approved (shared User 2/3), rejected, manual-recorded, disconnect-reminder, admin-pending (A1), admin-auto-approved (A2), admin-power-off (A4) — `send_email(..., html_body=)` extended for multipart
  - [x] Date formatting UTC → Asia/Manila (`format_manila` via `zoneinfo`; verified e.g. `2026-01-15T06:00:00Z` → `Jan 15, 2026, 2:00 PM`)
- [x] Sanity-check module imports with env vars unset (must not crash)

## Phase 2 — Event-driven call sites (`backend-1/function_app.py`)

- [x] User 1 + Admin A1 — pending branches in `confirm_payment` (non-GCash + GCash unmatched)
  - [x] Guard: skip user mail if email missing/placeholder (`notify_payer` in `deps/email_notif.py`)
- [x] User 2 + Admin A2 — auto-approve in `confirm_payment`; retry path in `retry_payment`
- [x] User 3 — manual approve in `decide_payment`, approved template with source = manual review
- [x] User 4 — reject in `decide_payment`, include `Reason` with generic fallback
- [x] Confirm every send occurs after record/timer persistence; none alter existing SMS sends (additive-only diff)

## Phase 2.5 — Unsubscribe (user emails)

- [x] Sample templates: unsubscribe button only (no waiver) in all 5 user-email footers; waiver shown after the click on the confirmation-page sample (`email-templates/unsubscribe.html`); admin emails have no button/waiver
- [x] `EMAIL_UNSUBSCRIBE_SECRET` env var (dev placeholder in gitignored `local.settings.json`); token helper in `email_notif.py`: `HMAC-SHA256(secret, normalized_email)` — **prod: set a real secret in Azure Function App settings**
- [x] Call sites inject real per-recipient signed URL via `unsubscribe_url_for()` (replaces sample `SAMPLE_TOKEN`; no URL when secret unset)
- [x] Backend `GET /unsubscribe` landing page: verify token → waiver + Confirm form; invalid token → 403 error page, records nothing. `POST /unsubscribe/confirm` re-verifies, then records
- [x] Confirm action records address in Cosmos `EmailOptOuts` container (`id`=email, `PartitionKey=default`, `UnsubscribedAt`) — **container must be provisioned in Cosmos DB (prod + dev)**
- [x] Enforcement in `notify_payer`: skip opted-out user recipients (checked per send, fail-open on store errors), admin sends bypass
- [x] Tests: token roundtrip/tamper/no-secret, store lookup/record/fail-open (fake Cosmos), opted-out payer skipped + admin bypass, waiver page states (confirm/error/done) — part of 30-test suite. User 6/8 filtering applies via the same `notify_payer` path when those phases are wired

## Phase 3 — User 6: optional notify list

- [x] Frontend `AddPaymentDialog.tsx`: add `notifyEmails` field (multiple/freeSolo `Autocomplete`, "Notify users (optional)"), email validation (blocks submit + error helper text), form reset
- [x] Frontend `routes/admin/index.tsx`: pass distinct payer emails as suggestions to the dialog (`knownEmails`)
- [x] Backend `record_payment`: normalize `body.notifyEmails`, store `NotifyEmails` on record, send User 6 mail after timer update via `notify_email` per recipient (opt-out enforced, signed unsubscribe URL, failures isolated); empty list = no mail

## Phase 4 — Scheduled (piggyback daily trigger `:836`)

- [x] Add `get_distinct_payer_emails()` to `backend-1/deps/cosmosdb.py` — `{email: payer_name}` (dict-form `PaymentBy.email` + legacy string emails + `NotifyEmails`, placeholder excluded, newest name wins)
- [x] Pure helper `reminder_stage(now, threshold, sent)` in `deps/email_notif.py` — stages `3d`, `1d` (most-urgent only; unit-tested incl. already-sent dedup + threshold-extension re-arm)
- [x] User 8: send at stage when threshold within 3d/1d to distinct payers via `notify_email` (opt-out enforced, signed unsubscribe URL); persist `ReminderSent[stage]=threshold_iso` on latest `TimerDetails` after attempting recipients
- [x] Admin A4: send once per threshold via `PowerOffNotifiedFor` guard, only flagged after a successful send (SMS/device behavior unchanged, still daily)
- [x] Log warning when User 8 has zero recipients

## Phase 5 — Verification

- [x] `python -m py_compile` touched backend files
- [x] Unit tests: `backend-1/tests/test_email_notifications.py` (35 tests, stdlib `unittest`, mocked SMTP — builders, Manila/peso formatting, sender TLS/auth/disabled/failure isolation, recipient guards, payer/admin/explicit-recipient dispatch, unsubscribe tokens/store/enforcement/page, `reminder_stage` boundaries/dedup) — run: `cd backend-1 && python3 -m unittest discover -s tests -v`
- [x] Frontend build passes (`tsc --noEmit` clean; `vite build` ✓ — required Linux rollup binding installed `--no-save` since `node_modules` was a Windows install)
- [ ] `EMAIL_ENABLED=false` locally: all flows succeed, mail is logged no-op
- [x] Unit-test `reminder_stage` (3d / 1d / none / already-sent) — pure function only, never run trigger against prod timer/device
- [ ] SES sandbox smoke test to a verified recipient; confirm delivery + DKIM/SPF headers
- [x] Local E2E (Cosmos emulator + Azurite seeded, Tuya/SMS stubbed, real `turn_off_trigger` code, Mailpit capture): User 8 3d reminder → distinct payers only (opted-out skipped), second run deduped, no switch/SMS on future timer; Admin A4 → exactly one email across two expired-timer runs (SMS/switch repeat per pre-existing daily behavior, stubbed)
- [ ] Manual checklist: pending (both branches), auto-approve, retry auto-approve, manual approve, reject with/without `Reason`, manual record with/without `NotifyEmails` — needs `func start` + a valid Atlas JWT (cannot be minted locally)

## Phase 6 — Rollout

- [ ] Production access granted in SES; re-test one real payer address
- [ ] Set prod env vars; deploy backend + frontend
- [ ] Monitor Function logs for `send_email` failures (first 48h)
- [ ] Confirm no duplicate admin mail from daily trigger (A4 guard)

## TODO (deferred) — Migrate timer to homelab-cron-agent

Found: `homelab-cron-agent` (`~/source/repos/homelab-cron-agent`, .NET/Cronos/SQLite; POST dispatcher with retries, run history, catch-up; `auth_mode=none` function-key-in-URL or `arauth` client_credentials bearer). Not currently running in Docker on this host — deploy/start it first.

- [ ] Backend: extract `turn_off_trigger` body (`backend-1/function_app.py:974`) into a plain `run_turn_off_check()`; add `POST /turn_off_check` HttpTrigger reusing it
- [ ] Decide endpoint auth: Function-key ANONYMOUS (`?code=…` in job URL) vs Atlas `arauth` bearer + `has_scope` check inside the handler (app-principal client needs `api://kuryente-api/…` scope; cron-agent holds its confidential client in its own env)
- [ ] Cron-agent job: name e.g. `kuryente-turn-off-check`, cron `0 5 14 * * *`, timezone `Asia/Manila` (replaces UTC `0 5 6`) — or keep UTC `0 5 6` with timezone `UTC`; `catchup_days>=1` safe? Reminder/power-off logic is deduped, but the daily SMS reapplies on catch-up re-runs (pre-existing behavior)
- [ ] Cutover: create job disabled → deploy backend with HTTP endpoint → enable job, run-now once, verify run history + Mailpit/SES mail → remove `@app.timer_trigger` → redeploy → confirm no double runs (check both Azure timer logs and cron-agent runs for 24h)
