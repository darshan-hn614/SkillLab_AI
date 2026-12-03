import smtplib
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app import app
from database import (
    CHECKIN_NOTIFICATION_MESSAGE,
    claim_pending_notifications,
    create_checkin,
    create_emergency_contact,
    create_user,
    get_connection,
    get_notifications,
    init_db,
    process_due_checkins,
    record_notification_failure,
)
from notification_service import (
    process_due_checkins_once,
    send_pending_notifications,
    validate_smtp_configuration,
)
from werkzeug.security import generate_password_hash


class NotificationDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_config = {
            key: app.config[key]
            for key in (
                "DATABASE_PATH",
                "SECRET_KEY",
                "SMTP_HOST",
                "SMTP_PORT",
                "SMTP_USERNAME",
                "SMTP_PASSWORD",
                "SMTP_FROM_EMAIL",
                "SMTP_USE_TLS",
                "SMTP_TIMEOUT_SECONDS",
                "PUBLIC_BASE_URL",
            )
        }
        app.config.update(
            DATABASE_PATH=Path(self.temporary_directory.name) / "notifications.sqlite3",
            SECRET_KEY="notification-test-secret",
            SMTP_HOST="smtp.example.test",
            SMTP_PORT=587,
            SMTP_USERNAME="test-account",
            SMTP_PASSWORD="test-password",
            SMTP_FROM_EMAIL="care@example.test",
            SMTP_USE_TLS=True,
            SMTP_TIMEOUT_SECONDS=5,
            PUBLIC_BASE_URL="https://care.example.test",
        )
        with app.app_context():
            init_db()
            self.user_id = create_user(
                "Alex Example",
                "alex@example.test",
                generate_password_hash("test-password-123"),
            )
            self.contact_id = create_emergency_contact(
                self.user_id,
                "Casey Example",
                "Friend",
                contact_email="casey@example.test",
                consent_status="consented",
            )
            scheduled = datetime(2026, 11, 26, 9, 0)
            self.checkin_id = create_checkin(
                self.user_id,
                scheduled.isoformat(timespec="seconds"),
                grace_period_minutes=30,
            )
            process_due_checkins(self.user_id, scheduled + timedelta(minutes=30))
            self.now = scheduled + timedelta(minutes=31)

    def tearDown(self):
        app.config.update(self.original_config)
        self.temporary_directory.cleanup()

    def db_call(self, function, *args, **kwargs):
        with app.app_context():
            return function(*args, **kwargs)

    def test_sends_consent_authorized_email_with_acknowledgement_link(self):
        with patch("notification_service.smtplib.SMTP") as smtp:
            smtp_connection = smtp.return_value.__enter__.return_value
            with app.app_context():
                sent_count = send_pending_notifications(now=self.now)

        self.assertEqual(sent_count, 1)
        smtp.assert_called_once_with("smtp.example.test", 587, timeout=5)
        smtp_connection.starttls.assert_called_once()
        smtp_connection.login.assert_called_once_with("test-account", "test-password")
        smtp_connection.send_message.assert_called_once()
        message = smtp_connection.send_message.call_args.args[0]
        self.assertEqual(message["Subject"], "Check-in Reminder")
        self.assertEqual(message["To"], "casey@example.test")
        body = message.get_content()
        self.assertIn(CHECKIN_NOTIFICATION_MESSAGE, body)
        self.assertIn(
            f"/notifications/{self.db_call(get_notifications, self.user_id)[0]['id']}"
            f"/acknowledge/{self.contact_id}/",
            body,
        )
        notification = self.db_call(get_notifications, self.user_id)[0]
        self.assertEqual(notification["status"], "sent")
        self.assertIsNotNone(notification["sent_at"])
        self.assertEqual(
            self.db_call(claim_pending_notifications, now=self.now),
            [],
        )

    def test_smtp_failure_is_recorded_for_retry(self):
        with self.assertLogs("notification_service", level="WARNING"):
            with patch("notification_service.smtplib.SMTP") as smtp:
                smtp_connection = smtp.return_value.__enter__.return_value
                smtp_connection.send_message.side_effect = (
                    smtplib.SMTPServerDisconnected("test connection failure")
                )
                with app.app_context():
                    sent_count = send_pending_notifications(now=self.now)

        self.assertEqual(sent_count, 0)
        notification = self.db_call(get_notifications, self.user_id)[0]
        self.assertEqual(notification["status"], "pending")
        self.assertEqual(notification["attempt_count"], 1)
        with app.app_context():
            connection = get_connection()
            try:
                next_attempt = connection.execute(
                    "SELECT next_attempt_at FROM notifications WHERE id = ?",
                    (notification["id"],),
                ).fetchone()["next_attempt_at"]
                self.assertIsNotNone(next_attempt)
            finally:
                connection.close()
        self.assertEqual(
            self.db_call(
                claim_pending_notifications,
                now=self.now + timedelta(seconds=30),
            ),
            [],
        )

    def test_delivery_failures_retry_and_eventually_stop(self):
        notification = self.db_call(get_notifications, self.user_id)[0]
        notification_id = notification["id"]
        attempt_time = self.now

        for expected_attempt in range(1, 6):
            claimed = self.db_call(
                claim_pending_notifications,
                now=attempt_time,
            )
            self.assertEqual([item["id"] for item in claimed], [notification_id])
            self.assertTrue(
                self.db_call(
                    record_notification_failure,
                    notification_id,
                    now=attempt_time,
                    retry_after_seconds=60,
                )
            )
            current = self.db_call(get_notifications, self.user_id)[0]
            self.assertEqual(current["attempt_count"], expected_attempt)
            attempt_time += timedelta(seconds=60)

        self.assertEqual(
            self.db_call(get_notifications, self.user_id)[0]["status"],
            "failed",
        )
        self.assertEqual(
            self.db_call(claim_pending_notifications, now=attempt_time),
            [],
        )

    def test_claim_lease_prevents_parallel_duplicate_email_sends(self):
        first_claim = self.db_call(
            claim_pending_notifications,
            now=self.now,
        )
        second_claim = self.db_call(
            claim_pending_notifications,
            now=self.now + timedelta(seconds=1),
        )
        self.assertEqual(len(first_claim), 1)
        self.assertEqual(second_claim, [])
        self.assertEqual(
            self.db_call(get_notifications, self.user_id)[0]["status"],
            "pending",
        )

    def test_smtp_credentials_require_tls(self):
        with app.app_context():
            app.config["SMTP_USE_TLS"] = False
            with self.assertRaisesRegex(RuntimeError, "Enable SMTP_USE_TLS"):
                validate_smtp_configuration()

    def test_overdue_checkin_does_not_notify_without_consent(self):
        other_user_id = self.db_call(
            create_user,
            "Jordan Example",
            "jordan@example.test",
            generate_password_hash("test-password-123"),
        )
        declined_contact_id = self.db_call(
            create_emergency_contact,
            other_user_id,
            "Taylor Example",
            "Neighbor",
            contact_email="taylor@example.test",
            consent_status="declined",
        )
        other_checkin_id = self.db_call(
            create_checkin,
            other_user_id,
            self.now.replace(hour=9, minute=0).isoformat(timespec="seconds"),
            grace_period_minutes=30,
        )
        self.assertIsNotNone(declined_contact_id)
        self.assertIsNotNone(other_checkin_id)
        self.assertEqual(
            self.db_call(process_due_checkins, other_user_id, self.now),
            1,
        )
        self.assertEqual(
            self.db_call(get_notifications, other_user_id),
            [],
        )

    def test_background_cycle_creates_daily_checkins_and_marks_overdue(self):
        user_without_checkin = self.db_call(
            create_user,
            "Morgan Example",
            "morgan@example.test",
            generate_password_hash("test-password-123"),
        )
        with app.app_context():
            overdue_count = process_due_checkins_once(now=self.now)

        self.assertEqual(overdue_count, 1)
        with app.app_context():
            connection = get_connection()
            try:
                status = connection.execute(
                    """
                    SELECT status FROM checkins
                    WHERE user_id = ? AND date(scheduled_time) = ?
                    """,
                    (user_without_checkin, self.now.date().isoformat()),
                ).fetchone()["status"]
                self.assertEqual(status, "missed")
            finally:
                connection.close()


if __name__ == "__main__":
    unittest.main()
