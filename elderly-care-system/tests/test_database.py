import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

from app import app
from database import (
    create_assistance_request,
    create_checkin,
    create_emergency_contact,
    create_notification,
    create_service_visit,
    create_user,
    complete_checkin,
    get_checkins,
    get_assistance_requests,
    get_checkin_events,
    get_checkin_schedule,
    get_latest_checkin_time,
    get_next_checkin_time,
    get_notifications,
    get_today_checkin,
    get_connection,
    get_emergency_contacts,
    get_notifications,
    get_upcoming_service_visits,
    get_user_by_email,
    complete_daily_checkin,
    ensure_today_checkin,
    init_db,
    process_due_checkins,
    record_daily_checkin,
    update_checkin_schedule,
    update_emergency_contact_consent,
)


class DatabaseOperationTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_database_path = app.config["DATABASE_PATH"]
        app.config["DATABASE_PATH"] = Path(self.temporary_directory.name) / "care.sqlite3"
        with app.app_context():
            init_db()
            self.user_id = create_user(
                "Alex Example",
                "alex@example.test",
                generate_password_hash("test-password-123"),
            )

    def tearDown(self):
        app.config["DATABASE_PATH"] = self.original_database_path
        self.temporary_directory.cleanup()

    def db_call(self, function, *args, **kwargs):
        with app.app_context():
            return function(*args, **kwargs)

    def test_requested_tables_columns_and_foreign_keys_exist(self):
        required_columns = {
            "users": {
                "id", "name", "email", "password_hash", "phone", "role", "created_at"
            },
            "emergency_contacts": {
                "id", "elderly_user_id", "contact_name", "contact_email",
                "contact_phone", "relationship", "consent_status",
                "consent_updated_at", "elderly_authorized_at",
            },
            "assistance_requests": {
                "id", "user_id", "service_type", "description", "preferred_date",
                "status", "created_at", "assigned_caregiver_id",
            },
            "caregiver_links": {
                "id", "elderly_user_id", "caregiver_user_id", "status", "created_at",
            },
            "service_visits": {
                "id", "user_id", "service_type", "visit_date", "visit_time",
                "instructions", "status", "caregiver_id", "created_at",
            },
            "checkins": {
                "id", "user_id", "scheduled_time", "completed_time", "status",
                "grace_period_minutes",
            },
            "checkin_schedules": {
                "user_id", "daily_time", "grace_period_minutes", "updated_at",
            },
            "checkin_events": {
                "id", "user_id", "checkin_id", "event_type", "details", "occurred_at",
            },
            "notifications": {
                "id", "user_id", "contact_id", "message", "status", "created_at",
                "checkin_id", "resolved_at", "sent_at", "acknowledged_at",
                "cancelled_at", "attempt_count", "last_attempt_at",
                "next_attempt_at", "lease_until",
            },
        }
        with app.app_context():
            connection = get_connection()
            try:
                for table, expected_columns in required_columns.items():
                    with self.subTest(table=table):
                        columns = {
                            row["name"]
                            for row in connection.execute(
                                f"PRAGMA table_info({table})"
                            ).fetchall()
                        }
                        self.assertTrue(expected_columns.issubset(columns))
                for table in (
                    "emergency_contacts",
                    "assistance_requests",
                    "caregiver_links",
                    "service_visits",
                    "checkins",
                    "checkin_schedules",
                    "checkin_events",
                    "notifications",
                ):
                    with self.subTest(foreign_key_table=table):
                        foreign_keys = connection.execute(
                            f"PRAGMA foreign_key_list({table})"
                        ).fetchall()
                        self.assertTrue(foreign_keys)
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            finally:
                connection.close()

    def test_password_is_stored_as_a_hash(self):
        user = self.db_call(get_user_by_email, "alex@example.test")
        self.assertNotEqual(user["password_hash"], "test-password-123")
        self.assertTrue(check_password_hash(user["password_hash"], "test-password-123"))
        self.assertEqual(user["role"], "elderly")
        with app.app_context():
            connection = get_connection()
            try:
                phone = connection.execute(
                    "SELECT phone FROM users WHERE id = ?", (self.user_id,)
                ).fetchone()["phone"]
                self.assertIsNone(phone)
            finally:
                connection.close()

    def test_user_requests_and_visits_use_parameterized_database_operations(self):
        description = "Please call before visiting; I'm home."
        self.db_call(
            create_assistance_request,
            self.user_id,
            "Grocery Shopping",
            description,
            date.today().isoformat(),
        )
        self.assertEqual(
            self.db_call(get_assistance_requests, self.user_id)[0]["description"],
            description,
        )

        self.db_call(
            create_service_visit,
            self.user_id,
            "Cleaning Assistance",
            date.today().isoformat(),
            "10:00 am",
        )
        visits = self.db_call(get_upcoming_service_visits, self.user_id)
        self.assertEqual(visits[0]["service_type"], "Cleaning Assistance")
        self.assertEqual(visits[0]["visit_time"], "10:00 am")
        self.assertEqual(visits[0]["instructions"], "")

    def test_request_history_returns_all_records(self):
        for request_number in range(12):
            self.db_call(
                create_assistance_request,
                self.user_id,
                "Other Household Help",
                f"Request number {request_number}",
                date.today().isoformat(),
            )
        self.assertEqual(len(self.db_call(get_assistance_requests, self.user_id)), 12)

    def test_checkins_and_notifications_are_idempotent(self):
        checkin_id = self.db_call(
            create_checkin,
            self.user_id,
            f"{date.today().isoformat()}T09:00:00",
            grace_period_minutes=20,
        )
        contact_id = self.db_call(
            create_emergency_contact,
            self.user_id,
            "Casey Example",
            "Friend",
            contact_email="casey@example.test",
        )
        self.assertEqual(len(self.db_call(get_emergency_contacts, self.user_id)), 1)

        with self.assertRaises(ValueError):
            self.db_call(
                create_notification,
                self.user_id,
                contact_id,
                "A check-in is overdue.",
                checkin_id,
            )
        self.assertTrue(
            self.db_call(
                update_emergency_contact_consent,
                contact_id,
                self.user_id,
                "consented",
            )
        )
        self.assertTrue(
            self.db_call(
                create_notification,
                self.user_id,
                contact_id,
                "A check-in is overdue.",
                checkin_id,
            )
        )
        self.assertFalse(
            self.db_call(
                create_notification,
                self.user_id,
                contact_id,
                "A check-in is overdue.",
                checkin_id,
            )
        )
        self.assertEqual(len(self.db_call(get_notifications, self.user_id)), 1)

        self.assertTrue(
            self.db_call(record_daily_checkin, self.user_id, date.today().isoformat())
        )
        self.assertFalse(
            self.db_call(record_daily_checkin, self.user_id, date.today().isoformat())
        )

    def test_checkin_grace_period_overdue_late_completion_and_alert_resolution(self):
        contact_id = self.db_call(
            create_emergency_contact,
            self.user_id,
            "Casey Example",
            "Friend",
            contact_email="casey@example.test",
            consent_status="consented",
        )
        self.assertIsNotNone(contact_id)
        self.assertTrue(
            self.db_call(update_checkin_schedule, self.user_id, "09:00", 30)
        )
        scheduled = datetime.combine(date.today(), datetime.min.time()).replace(
            hour=9
        )
        self.db_call(ensure_today_checkin, self.user_id, scheduled)

        self.assertEqual(
            self.db_call(
                process_due_checkins, self.user_id, scheduled + timedelta(minutes=29)
            ),
            0,
        )
        self.assertEqual(
            self.db_call(get_today_checkin, self.user_id, scheduled)["status"],
            "scheduled",
        )
        self.assertEqual(
            self.db_call(
                process_due_checkins, self.user_id, scheduled + timedelta(minutes=30)
            ),
            1,
        )
        checkin = self.db_call(get_today_checkin, self.user_id, scheduled)
        self.assertEqual(checkin["status"], "missed")
        self.assertEqual(
            self.db_call(
                process_due_checkins,
                self.user_id,
                scheduled + timedelta(minutes=31),
            ),
            0,
        )
        self.assertEqual(len(self.db_call(get_notifications, self.user_id)), 1)

        self.assertEqual(
            self.db_call(
                complete_daily_checkin,
                self.user_id,
                scheduled + timedelta(minutes=40),
            ),
            "late",
        )
        self.assertEqual(
            self.db_call(get_today_checkin, self.user_id, scheduled)["status"],
            "completed",
        )
        notification = self.db_call(get_notifications, self.user_id)[0]
        self.assertIsNotNone(notification["resolved_at"])
        self.assertEqual(
            self.db_call(
                complete_daily_checkin,
                self.user_id,
                scheduled + timedelta(minutes=41),
            ),
            "already_completed",
        )
        event_types = {
            event["event_type"]
            for event in self.db_call(get_checkin_events, self.user_id)
        }
        self.assertTrue(
            {"scheduled", "overdue", "late_completed", "false_alarm_resolved"}
            .issubset(event_types)
        )

    def test_normal_checkin_and_next_schedule(self):
        self.db_call(update_checkin_schedule, self.user_id, "09:00", 30)
        scheduled = datetime.combine(date.today(), datetime.min.time()).replace(
            hour=9
        )
        self.db_call(ensure_today_checkin, self.user_id, scheduled)
        self.assertEqual(
            self.db_call(
                complete_daily_checkin,
                self.user_id,
                scheduled + timedelta(minutes=10),
            ),
            "completed",
        )
        self.assertEqual(
            self.db_call(get_today_checkin, self.user_id, scheduled)["status"],
            "completed",
        )
        self.assertIsNotNone(self.db_call(get_latest_checkin_time, self.user_id))
        next_time = self.db_call(get_next_checkin_time, self.user_id, scheduled)
        self.assertEqual(next_time.date(), date.today() + timedelta(days=1))
        self.assertEqual(next_time.strftime("%H:%M"), "09:00")

    def test_foreign_keys_reject_contacts_for_missing_users(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db_call(
                create_emergency_contact,
                999999,
                "Unknown Contact",
                "Friend",
                contact_phone="+15550101010",
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.db_call(
                create_emergency_contact,
                self.user_id,
                "No Contact Method",
                "Friend",
            )

    def test_scheduled_checkin_can_only_be_completed_once(self):
        checkin_id = self.db_call(
            create_checkin,
            self.user_id,
            f"{date.today().isoformat()}T09:00:00",
        )
        self.assertTrue(
            self.db_call(
                complete_checkin,
                checkin_id,
                self.user_id,
                f"{date.today().isoformat()}T09:05:00",
            )
        )
        self.assertFalse(
            self.db_call(
                complete_checkin,
                checkin_id,
                self.user_id,
                f"{date.today().isoformat()}T09:06:00",
            )
        )
        self.assertEqual(self.db_call(get_checkins, self.user_id)[0]["status"], "completed")

    def test_existing_database_is_migrated_without_losing_records(self):
        self.temporary_directory.cleanup()
        self.temporary_directory = tempfile.TemporaryDirectory()
        app.config["DATABASE_PATH"] = Path(self.temporary_directory.name) / "legacy.sqlite3"
        legacy_path = app.config["DATABASE_PATH"]
        connection = sqlite3.connect(legacy_path)
        connection.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE assistance_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                request_type TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            CREATE TABLE service_visits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                visit_date TEXT NOT NULL,
                visit_time TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'requested',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            CREATE TABLE daily_checkins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                checkin_date TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (user_id, checkin_date),
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            CREATE TABLE emergency_contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                elderly_user_id INTEGER NOT NULL,
                contact_name TEXT NOT NULL,
                contact_email TEXT,
                contact_phone TEXT,
                relationship TEXT NOT NULL,
                consent_status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (consent_status IN ('pending', 'consented', 'declined')),
                UNIQUE (id, elderly_user_id),
                FOREIGN KEY (elderly_user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            CREATE TABLE notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                contact_id INTEGER NOT NULL,
                checkin_id INTEGER,
                message TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                resolved_at TEXT,
                UNIQUE (checkin_id, contact_id)
            );
            """
        )
        password_hash = generate_password_hash("legacy-password-123")
        connection.execute(
            "INSERT INTO users (id, name, email, password_hash) VALUES (1, ?, ?, ?)",
            ("Legacy User", "legacy@example.test", password_hash),
        )
        connection.execute(
            """
            INSERT INTO emergency_contacts
                (id, elderly_user_id, contact_name, contact_email, relationship,
                 consent_status)
            VALUES (1, 1, 'Legacy Contact', 'legacy-contact@example.test',
                    'Friend', 'consented')
            """
        )
        connection.execute(
            """
            INSERT INTO assistance_requests (user_id, request_type, notes, status)
            VALUES (1, 'Meal preparation', 'Please call first.', 'approved')
            """
        )
        connection.execute(
            """
            INSERT INTO service_visits (user_id, visit_date, visit_time, notes)
            VALUES (1, ?, '10:00 am', 'Legacy note')
            """,
            (date.today().isoformat(),),
        )
        connection.execute(
            "INSERT INTO daily_checkins (user_id, checkin_date) VALUES (1, ?)",
            (date.today().isoformat(),),
        )
        connection.execute(
            """
            INSERT INTO notifications (user_id, contact_id, message, status)
            VALUES (1, 1, 'Legacy alert', 'pending')
            """
        )
        connection.commit()
        connection.close()

        with app.app_context():
            init_db()

        user = self.db_call(get_user_by_email, "legacy@example.test")
        self.assertEqual(user["role"], "elderly")
        requests = self.db_call(get_assistance_requests, 1)
        self.assertEqual(requests[0]["service_type"], "Meal preparation")
        self.assertEqual(requests[0]["description"], "Please call first.")
        self.assertEqual(requests[0]["status"], "accepted")
        visits = self.db_call(get_upcoming_service_visits, 1)
        self.assertEqual(visits[0]["service_type"], "General household assistance")
        self.assertEqual(visits[0]["instructions"], "Legacy note")

        with app.app_context():
            connection = get_connection()
            try:
                row = connection.execute(
                    """
                    SELECT status, completed_time
                    FROM checkins
                    WHERE user_id = 1 AND date(scheduled_time) = ?
                    """,
                    (date.today().isoformat(),),
                ).fetchone()
                phone = connection.execute(
                    "SELECT phone FROM users WHERE id = 1"
                ).fetchone()["phone"]
                old_table = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'daily_checkins'"
                ).fetchone()
                notification = connection.execute(
                    """
                    SELECT message, attempt_count, acknowledged_at
                    FROM notifications WHERE id = 1
                    """
                ).fetchone()
                contact = connection.execute(
                    """
                    SELECT consent_status, elderly_authorized_at
                    FROM emergency_contacts WHERE id = 1
                    """
                ).fetchone()
                self.assertEqual(row["status"], "completed")
                self.assertIsNotNone(row["completed_time"])
                self.assertIsNone(phone)
                self.assertIsNone(old_table)
                self.assertEqual(notification["message"], "Legacy alert")
                self.assertEqual(notification["attempt_count"], 0)
                self.assertIsNone(notification["acknowledged_at"])
                self.assertEqual(contact["consent_status"], "consented")
                self.assertIsNone(contact["elderly_authorized_at"])
            finally:
                connection.close()
