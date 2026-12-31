"""Unit tests for email templates, sender, and Phase 2 dispatch helpers.

Run from backend-1/:  python3 -m unittest discover -s tests -v
SMTP is mocked; no network, Cosmos, or env secrets required.
"""

import os
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deps.email_notif import (admin_recipient, is_opted_out, is_unusable_email,
                              make_unsubscribe_token, normalize_recipients, notify_admin,
                              notify_email, notify_payer, payer_name_email, record_opt_out,
                              reminder_stage, send_email, unsubscribe_url_for,
                              verify_unsubscribe_token)
from deps import email_templates as et

USER_URL = "https://kuryente.adolfrey.com/user"
ADMIN_URL = "https://kuryente.adolfrey.com/admin"
UNSUB = "https://kuryente.adolfrey.com/unsubscribe?token=T"
UTC_DT = "2026-01-15T06:00:00Z"  # 2:00 PM Asia/Manila


class TestFormatting(unittest.TestCase):
    def test_manila_conversion(self):
        self.assertEqual(et.format_manila(UTC_DT), "Jan 15, 2026, 2:00 PM")

    def test_manila_year_rollover(self):
        self.assertEqual(et.format_manila("2026-12-31T16:30:00Z"), "Jan 01, 2027, 12:30 AM")

    def test_manila_invalid_and_none_never_raise(self):
        self.assertEqual(et.format_manila("not-a-date"), "not-a-date")
        self.assertEqual(et.format_manila(None), "")

    def test_peso(self):
        self.assertEqual(et.format_peso(1500), "₱1,500.00")
        self.assertEqual(et.format_peso("99.5"), "₱99.50")
        self.assertEqual(et.format_peso(None), "")
        self.assertEqual(et.format_peso("abc"), "")


class TestBuilders(unittest.TestCase):
    def assert_tpl(self, tpl, subject):
        s, t, h = tpl
        self.assertEqual(s, subject)
        self.assertTrue(t.strip())
        self.assertIn("<table", h)
        return s, t, h

    def test_pending(self):
        s, t, h = self.assert_tpl(
            et.payment_pending_user(payer_name="Juan", amount=1500, method="GCash",
                                    reference="123", estimated_days=10, submitted_at=UTC_DT,
                                    view_url=USER_URL, unsubscribe_url=UNSUB),
            "[Kuryente] Payment received — under review")
        self.assertIn("₱1,500.00", t)
        self.assertIn("Jan 15, 2026, 2:00 PM", t)
        self.assertIn("Unsubscribe from email notifications", h)
        self.assertNotIn("waiver", t.lower())
        self.assertNotIn("waiver", h.lower())

    def test_approved_shared_template(self):
        for source in ("Auto-verified (GCash match)", "Manual review"):
            s, t, h = self.assert_tpl(
                et.payment_approved_user(payer_name="Juan", amount=1500, method="GCash",
                                         source_label=source, days_added=10,
                                         coverage_start="2026-01-05T06:00:00Z",
                                         coverage_end=UTC_DT, excess=25,
                                         disconnect_at=UTC_DT, view_url=USER_URL),
                "[Kuryente] Payment approved — timer extended")
            self.assertIn(source, t)
            self.assertIn("₱25.00", t)

    def test_rejected_reason_and_fallback(self):
        _, t, _ = et.payment_rejected_user(payer_name="Juan", amount=100, method="GCash",
                                           reason="Blurry screenshot", resubmit_url=USER_URL)
        self.assertIn("Blurry screenshot", t)
        _, t2, _ = et.payment_rejected_user(payer_name="Juan", amount=100, method="GCash",
                                            reason=None, resubmit_url=USER_URL)
        self.assertIn("could not be verified", t2)

    def test_manual_recorded(self):
        self.assert_tpl(
            et.manual_recorded_user(amount=2000, method="Cash", recorded_for="Juan",
                                    days_credited=13, recorded_at=UTC_DT,
                                    disconnect_at=UTC_DT, view_url=USER_URL),
            "[Kuryente] Payment recorded — timer extended")

    def test_disconnect_reminder_estimates(self):
        s, t, _ = self.assert_tpl(
            et.disconnect_reminder_user(payer_name="Juan", days_left_label="3 days",
                                        disconnect_at=UTC_DT, daily_rate=150, pay_url=USER_URL),
            "[Kuryente] Reminder: service disconnects in 3 days")
        self.assertIn("₱1,500.00", t)  # 10-day estimate

    def test_admin_templates_have_no_unsubscribe(self):
        for tpl in (
            et.admin_payment_pending(payer_name="Juan", payer_email="j@x.com", amount=1,
                                     method="GCash", submitted_at=UTC_DT, payment_id="p1",
                                     flagged_reason="Found 0 matching", admin_url=ADMIN_URL),
            et.admin_payment_auto_approved(payer_name="Juan", payer_email="j@x.com", amount=1,
                                           method="GCash", disconnect_at=UTC_DT,
                                           payment_id="p2", admin_url=ADMIN_URL),
            et.admin_power_off(disconnect_at=UTC_DT, checked_at=UTC_DT, admin_url=ADMIN_URL),
        ):
            _, t, h = tpl
            self.assertNotIn("Unsubscribe", t)
            self.assertNotIn("Unsubscribe", h)


class TestRecipients(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_recipients([" A@X.com ", "bad", "a@x.com", "b@y.org"]),
                         ["a@x.com", "b@y.org"])
        self.assertEqual(normalize_recipients("solo@x.com"), ["solo@x.com"])
        self.assertEqual(len(normalize_recipients([f"u{i}@x.com" for i in range(30)])), 20)

    def test_payer_name_email(self):
        self.assertEqual(payer_name_email({"PaymentBy": {"name": "Juan", "email": "j@x.com"}}),
                         ("Juan", "j@x.com"))
        self.assertEqual(payer_name_email({"PaymentBy": "Juan"}), ("Juan", ""))
        self.assertEqual(payer_name_email({"PaymentBy": "j@x.com"}), ("j@x.com", "j@x.com"))
        self.assertEqual(payer_name_email({}), ("", ""))

    def test_unusable(self):
        self.assertTrue(is_unusable_email("no-email@kuryente.app"))
        self.assertTrue(is_unusable_email(""))
        self.assertTrue(is_unusable_email("nope"))
        self.assertFalse(is_unusable_email("j@x.com"))

    def test_admin_recipient_fallback(self):
        with mock.patch.dict(os.environ, {"AUTOMATE_EMAIL": "auto@x.com"}, clear=True):
            self.assertEqual(admin_recipient(), "auto@x.com")
        with mock.patch.dict(os.environ, {"ADMIN_NOTIFICATION_EMAIL": "adm@x.com",
                                          "AUTOMATE_EMAIL": "auto@x.com"}, clear=True):
            self.assertEqual(admin_recipient(), "adm@x.com")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(admin_recipient(), "")


def _smtp_env(**over):
    env = {"EMAIL_ENABLED": "true", "SMTP_HOST": "127.0.0.1", "SMTP_PORT": "1025",
           "SMTP_USE_TLS": "false", "SMTP_USERNAME": "", "SMTP_PASSWORD": "",
           "EMAIL_FROM": "noreply@kuryente.local", "EMAIL_FROM_NAME": ""}
    env.update(over)
    return env


class TestSendEmail(unittest.TestCase):
    def test_disabled_is_noop(self):
        with mock.patch.dict(os.environ, _smtp_env(EMAIL_ENABLED="false"), clear=True), \
             mock.patch("deps.email_notif.smtplib.SMTP") as smtp:
            self.assertFalse(send_email("j@x.com", "s", "b"))
            smtp.assert_not_called()

    def test_plain_send_no_auth_no_tls(self):
        with mock.patch.dict(os.environ, _smtp_env(), clear=True), \
             mock.patch("deps.email_notif.smtplib.SMTP") as smtp_cls:
            smtp = smtp_cls.return_value.__enter__.return_value
            self.assertTrue(send_email("j@x.com", "Subject", "Body"))
            smtp.starttls.assert_not_called()
            smtp.login.assert_not_called()
            smtp.send_message.assert_called_once()

    def test_tls_and_login_when_configured(self):
        with mock.patch.dict(os.environ, _smtp_env(SMTP_USE_TLS="true", SMTP_PORT="587",
                                                   SMTP_USERNAME="u", SMTP_PASSWORD="p"),
                             clear=True), \
             mock.patch("deps.email_notif.smtplib.SMTP") as smtp_cls:
            smtp = smtp_cls.return_value.__enter__.return_value
            self.assertTrue(send_email("j@x.com", "s", "b", "<p>html</p>"))
            smtp.starttls.assert_called_once()
            smtp.login.assert_called_once_with("u", "p")
            msg = smtp.send_message.call_args[0][0]
            self.assertEqual(msg["Subject"], "s")

    def test_smtp_failure_returns_false_never_raises(self):
        with mock.patch.dict(os.environ, _smtp_env(), clear=True), \
             mock.patch("deps.email_notif.smtplib.SMTP", side_effect=OSError("down")):
            self.assertFalse(send_email("j@x.com", "s", "b"))

    def test_invalid_recipient(self):
        with mock.patch.dict(os.environ, _smtp_env(), clear=True), \
             mock.patch("deps.email_notif.smtplib.SMTP") as smtp:
            self.assertFalse(send_email("not-an-email", "s", "b"))
            smtp.assert_not_called()


def _tpl(subject="s"):
    return (subject, "text", "<p>html</p>")


class TestDispatch(unittest.TestCase):
    def test_notify_payer_sends_to_payer_email(self):
        payment = {"id": "p1", "PaymentBy": {"name": "Juan", "email": "j@x.com"}}
        with mock.patch.dict(os.environ, _smtp_env(), clear=True), \
             mock.patch("deps.email_notif.smtplib.SMTP") as smtp_cls:
            self.assertTrue(notify_payer(payment, lambda: _tpl()))
            smtp = smtp_cls.return_value.__enter__.return_value
            self.assertEqual(smtp.send_message.call_args[0][0]["To"], "j@x.com")

    def test_notify_payer_skips_placeholder(self):
        payment = {"PaymentBy": {"name": "Anon", "email": "no-email@kuryente.app"}}
        with mock.patch("deps.email_notif.smtplib.SMTP") as smtp:
            self.assertFalse(notify_payer(payment, lambda: _tpl()))
            smtp.assert_not_called()

    def test_notify_email_explicit_recipient(self):
        with mock.patch.dict(os.environ, _smtp_env(), clear=True), \
             mock.patch("deps.email_notif.is_opted_out", return_value=False), \
             mock.patch("deps.email_notif.smtplib.SMTP") as smtp_cls:
            self.assertTrue(notify_email("listed@x.com", lambda: _tpl()))
            smtp = smtp_cls.return_value.__enter__.return_value
            self.assertEqual(smtp.send_message.call_args[0][0]["To"], "listed@x.com")

    def test_notify_email_skips_opted_out_and_invalid(self):
        with mock.patch("deps.email_notif.is_opted_out", return_value=True), \
             mock.patch("deps.email_notif.smtplib.SMTP") as smtp:
            self.assertFalse(notify_email("listed@x.com", lambda: _tpl()))
            self.assertFalse(notify_email("not-an-email", lambda: _tpl()))
            smtp.assert_not_called()

    def test_notify_payer_builder_failure_isolated(self):
        payment = {"PaymentBy": {"name": "Juan", "email": "j@x.com"}}
        def boom():
            raise RuntimeError("bad data")
        self.assertFalse(notify_payer(payment, boom))

    def test_notify_admin_uses_fallback_and_skip_when_unset(self):
        with mock.patch.dict(os.environ, _smtp_env(AUTOMATE_EMAIL="auto@x.com"), clear=True), \
             mock.patch("deps.email_notif.smtplib.SMTP"):
            self.assertTrue(notify_admin(lambda: _tpl()))
        with mock.patch.dict(os.environ, _smtp_env(), clear=True), \
             mock.patch("deps.email_notif.smtplib.SMTP") as smtp:
            self.assertFalse(notify_admin(lambda: _tpl()))
            smtp.assert_not_called()


class TestUnsubscribe(unittest.TestCase):
    SECRET = {"EMAIL_UNSUBSCRIBE_SECRET": "test-secret"}

    def test_token_roundtrip_and_tamper(self):
        with mock.patch.dict(os.environ, self.SECRET, clear=True):
            tok = make_unsubscribe_token("Juan@X.com")
            self.assertEqual(tok, make_unsubscribe_token("juan@x.com"))
            self.assertTrue(verify_unsubscribe_token("juan@x.com", tok))
            self.assertFalse(verify_unsubscribe_token("juan@x.com", tok[:-1] + "0"))
            self.assertFalse(verify_unsubscribe_token("other@x.com", tok))
            self.assertFalse(verify_unsubscribe_token("juan@x.com", ""))

    def test_no_secret_no_url(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(make_unsubscribe_token("j@x.com"), "")
            self.assertFalse(verify_unsubscribe_token("j@x.com", "anything"))
            self.assertIsNone(unsubscribe_url_for("j@x.com", "https://kuryente.adolfrey.com"))

    def test_url_format(self):
        with mock.patch.dict(os.environ, self.SECRET, clear=True):
            url = unsubscribe_url_for("Juan@X.com", "https://kuryente.adolfrey.com/")
            self.assertIn("/unsubscribe?email=juan%40x.com&token=", url)
            self.assertIn(make_unsubscribe_token("juan@x.com"), url)
            self.assertIsNone(unsubscribe_url_for("no-email@kuryente.app", "https://x"))

    def _fake_cosmos(self, found):
        fake = types.ModuleType("deps.cosmosdb")
        fake.get_item_by_id = lambda container, id_: found
        captured = {}
        fake.add_to_app = lambda container, record: captured.update(container=container, record=record)
        return fake, captured

    def test_store_lookup_and_record(self):
        fake, captured = self._fake_cosmos({"id": "j@x.com"})
        with mock.patch.dict(sys.modules, {"deps.cosmosdb": fake}):
            self.assertTrue(is_opted_out("J@x.com"))
            self.assertTrue(record_opt_out("j@x.com"))
        self.assertEqual(captured["container"], "EmailOptOuts")
        self.assertEqual(captured["record"]["id"], "j@x.com")
        self.assertEqual(captured["record"]["PartitionKey"], "default")
        self.assertIn("UnsubscribedAt", captured["record"])

    def test_store_not_found_and_failure_failopen(self):
        fake, _ = self._fake_cosmos(None)
        with mock.patch.dict(sys.modules, {"deps.cosmosdb": fake}):
            self.assertFalse(is_opted_out("j@x.com"))
        def boom(container, id_):
            raise RuntimeError("cosmos down")
        fake.get_item_by_id = boom
        with mock.patch.dict(sys.modules, {"deps.cosmosdb": fake}):
            self.assertFalse(is_opted_out("j@x.com"))  # fail-open

    def test_notify_payer_skips_opted_out_but_admin_bypasses(self):
        payment = {"PaymentBy": {"name": "Juan", "email": "j@x.com"}}
        with mock.patch.dict(os.environ, _smtp_env(AUTOMATE_EMAIL="a@x.com"), clear=True), \
             mock.patch("deps.email_notif.is_opted_out", return_value=True), \
             mock.patch("deps.email_notif.smtplib.SMTP") as smtp:
            self.assertFalse(notify_payer(payment, lambda: _tpl()))
            smtp.assert_not_called()
            self.assertTrue(notify_admin(lambda: _tpl()))

    def test_page_states(self):
        confirm = et.unsubscribe_page_html(email="j@x.com", token="T", cancel_url=USER_URL)
        self.assertIn("Waiver", confirm)
        self.assertIn("Confirm unsubscribe", confirm)
        self.assertIn('action="/unsubscribe/confirm"', confirm)
        self.assertIn('name="token" value="T"', confirm)

        error = et.unsubscribe_page_html(state="error")
        self.assertIn("invalid", error)
        self.assertNotIn("Confirm unsubscribe", error)

        done = et.unsubscribe_page_html(email="j@x.com", state="done")
        self.assertIn("been unsubscribed", done)
        self.assertIn("j@x.com", done)


class TestReminderStage(unittest.TestCase):
    NOW = datetime(2026, 1, 10, 6, 0, tzinfo=timezone.utc)

    def _stage(self, days, sent=None):
        return reminder_stage(self.NOW, self.NOW + timedelta(days=days), sent)

    def test_stage_boundaries(self):
        self.assertIsNone(self._stage(4))
        self.assertEqual(self._stage(3), "3d")
        self.assertEqual(self._stage(2.5), "3d")
        self.assertEqual(self._stage(1), "1d")
        self.assertEqual(self._stage(0.1), "1d")
        self.assertIsNone(self._stage(0))
        self.assertIsNone(self._stage(-1))

    def test_already_sent_for_this_threshold(self):
        threshold = self.NOW + timedelta(days=2)
        iso = threshold.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertIsNone(reminder_stage(self.NOW, threshold, {"3d": iso}))
        # different threshold (timer extended) re-arms the stage
        self.assertEqual(reminder_stage(self.NOW, threshold, {"3d": "2026-01-01T00:00:00Z"}), "3d")
        self.assertEqual(self._stage(2, None), "3d")
        self.assertEqual(self._stage(2, {}), "3d")

    def test_reminder_heading_without_name(self):
        _, t, _ = et.disconnect_reminder_user(
            payer_name="", days_left_label="1 day", disconnect_at=UTC_DT,
            daily_rate=150, pay_url=USER_URL)
        self.assertIn("Your timer expires soon\n", t + "\n")  # no trailing comma name
        self.assertNotIn("soon,", t)


class TestCronMigrationSource(unittest.TestCase):
    """Static guards on function_app.py wiring (function_app itself needs
    Azure env to import, so assert on source instead)."""

    @classmethod
    def setUpClass(cls):
        src = Path(__file__).resolve().parents[1] / "function_app.py"
        cls.text = src.read_text()

    def test_http_endpoint_exists_with_arauth_scope_check(self):
        self.assertIn('route="turn_off_check"', self.text)
        self.assertIn('has_scope(user, "cron")', self.text)
        self.assertIn("verify_custom_jwt(req.headers.get(", self.text)

    def test_core_extracted_and_shared(self):
        self.assertIn("def run_turn_off_check() -> dict:", self.text)
        # endpoint delegates to the shared core
        self.assertGreaterEqual(self.text.count("run_turn_off_check()"), 2)

    def test_azure_timer_removed(self):
        self.assertNotIn("timer_trigger", self.text)
        self.assertNotIn("def turn_off_trigger", self.text)


if __name__ == "__main__":
    unittest.main()
