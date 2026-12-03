import re
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from app import app
from database import (
    acknowledge_notification,
    complete_daily_checkin,
    create_assistance_request,
    create_emergency_contact,
    create_notification,
    create_service_visit,
    create_user,
    ensure_today_checkin,
    get_emergency_contacts,
    get_notification_for_acknowledgement,
    get_notifications,
    get_connection,
    get_user_by_email,
    init_db,
    mark_notification_sent,
    process_due_checkins,
    update_assistance_request_status,
)
from notification_service import create_acknowledgement_token
from werkzeug.security import check_password_hash, generate_password_hash


class ElderlyCareRouteTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_app_config = {
            key: app.config[key]
            for key in (
                "DATABASE_PATH",
                "SECRET_KEY",
                "TESTING",
                "SESSION_COOKIE_SECURE",
            )
        }
        app.config.update(
            TESTING=True,
            SECRET_KEY="test-secret-key",
            SESSION_COOKIE_SECURE=False,
            DATABASE_PATH=Path(self.temporary_directory.name) / "test.sqlite3",
        )
        with app.app_context():
            init_db()
        self.client = app.test_client()

    def tearDown(self):
        app.config.update(self.original_app_config)
        self.temporary_directory.cleanup()

    def post_form(self, path, data, **kwargs):
        with self.client.session_transaction() as browser_session:
            csrf_token = browser_session.get("_csrf_token")
        if csrf_token is None:
            self.client.get("/")
            with self.client.session_transaction() as browser_session:
                csrf_token = browser_session["_csrf_token"]
        form_data = dict(data)
        form_data["_csrf_token"] = csrf_token
        return self.client.post(path, data=form_data, **kwargs)

    def register_and_login(
        self, email="ada@example.com", role="elderly", name="Ada Johnson"
    ):
        response = self.post_form(
            "/register",
            data={
                "name": name,
                "email": email,
                "phone": "+1 (555) 010-1234",
                "password": "securepass123",
                "role": role,
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Your account has been created", response.data)
        with app.app_context():
            saved_user = get_user_by_email(email.lower())
            connection = get_connection()
            try:
                phone = connection.execute(
                    "SELECT phone FROM users WHERE id = ?", (saved_user["id"],)
                ).fetchone()["phone"]
            finally:
                connection.close()
        self.assertEqual(phone, "+1 (555) 010-1234")
        self.assertEqual(saved_user["role"], role)
        self.assertTrue(check_password_hash(saved_user["password_hash"], "securepass123"))
        return self.post_form(
            "/login",
            data={"email": email, "password": "securepass123"},
            follow_redirects=True,
        )

    def test_homepage_and_auth_pages_render(self):
        for path, expected_text in (
            ("/", b"Welcome to Neighbourly Care"),
            ("/login", b"Log in"),
            ("/register", b"Create an account"),
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(expected_text, response.data)

    def test_designated_contacts_require_explicit_elderly_user_consent(self):
        response = self.register_and_login()
        self.assertIn(b"Designated email contacts", response.data)

        response = self.post_form(
            "/designated-contacts",
            data={
                "contact_name": "Casey Example",
                "contact_email": "casey@example.test",
                "relationship": "Friend",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Confirm your consent", response.data)
        with app.app_context():
            user_id = get_user_by_email("ada@example.com")["id"]
            self.assertEqual(get_emergency_contacts(user_id), [])

        response = self.post_form(
            "/designated-contacts",
            data={
                "contact_name": "Casey Example",
                "contact_email": "casey@example.test",
                "relationship": "Friend",
                "email_consent": "yes",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Designated contact added", response.data)
        self.assertIn(b"casey@example.test", response.data)
        with app.app_context():
            user_id = get_user_by_email("ada@example.com")["id"]
            contact = get_emergency_contacts(user_id)[0]
            self.assertEqual(contact["consent_status"], "consented")
            self.assertIsNotNone(contact["consent_updated_at"])
            self.assertIsNotNone(contact["elderly_authorized_at"])
            checkin = ensure_today_checkin(user_id)
            create_notification(
                user_id,
                contact["id"],
                "Check-in notification",
                checkin["id"],
            )
            notification_id = get_notifications(user_id)[0]["id"]

        response = self.post_form(
            f"/designated-contacts/{contact['id']}/consent",
            data={"consent_status": "declined"},
            follow_redirects=True,
        )
        self.assertIn(b"Email alerts are disabled", response.data)
        self.assertIn(b"Not sent; authorization withdrawn", response.data)
        with app.app_context():
            notification = get_notifications(user_id)[0]
            self.assertIsNotNone(notification["cancelled_at"])
            contact = get_emergency_contacts(user_id)[0]
            self.assertIsNone(contact["elderly_authorized_at"])

    def test_contact_acknowledgement_requires_signed_link_and_records_receipt(self):
        self.register_and_login()
        with app.app_context():
            user_id = get_user_by_email("ada@example.com")["id"]
            contact_id = create_emergency_contact(
                user_id,
                "Casey Example",
                "Friend",
                contact_email="casey@example.test",
                consent_status="consented",
            )
            checkin = ensure_today_checkin(user_id)
            create_notification(
                user_id,
                contact_id,
                "Check-in notification",
                checkin["id"],
            )
            notification_id = get_notifications(user_id)[0]["id"]
            self.assertTrue(mark_notification_sent(notification_id))
            token = create_acknowledgement_token(notification_id, contact_id)

        base_url = (
            f"/notifications/{notification_id}/acknowledge/{contact_id}"
        )
        invalid_response = self.client.get(f"{base_url}/invalid-token")
        self.assertEqual(invalid_response.status_code, 404)

        response = self.client.get(f"{base_url}/{token}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Acknowledge receiving this alert", response.data)
        response = self.client.post(f"{base_url}/{token}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"You acknowledged receiving this alert", response.data)
        with app.app_context():
            notification = get_notification_for_acknowledgement(
                notification_id,
                contact_id,
            )
            self.assertIsNotNone(notification["acknowledged_at"])

    def test_action_routes_accept_post_only(self):
        for path in (
            "/assistance-requests",
            "/service-visits",
            "/service-visits/1/status",
            "/designated-contacts",
            "/designated-contacts/1/consent",
            "/daily-check-in",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 405)

    def test_registration_validates_and_rejects_duplicate_email(self):
        valid_form = {
            "name": "Ada",
            "email": "ada@example.com",
            "phone": "+1 (555) 010-1234",
            "password": "securepass123",
            "role": "elderly",
        }
        invalid_cases = (
            ({"password": "short"}, b"Password must be between 8 and 128 characters"),
            ({"email": "bad-address"}, b"Enter a valid email address"),
            ({"phone": "not a phone"}, b"Enter a valid phone number"),
            ({"role": "admin"}, b"Choose Elderly User or Caregiver"),
        )
        for changes, message in invalid_cases:
            response = self.post_form(
                "/register", data={**valid_form, **changes}
            )
            self.assertIn(message, response.data)

        response = self.post_form(
            "/register",
            data={
                **valid_form,
                "name": "Ada Johnson",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your account has been created", response.data)
        response = self.post_form(
            "/register",
            data={
                "name": "Another Ada",
                "email": "ADA@example.com",
                "phone": "+1 (555) 010-5678",
                "password": "anotherpass123",
                "role": "caregiver",
            },
        )
        self.assertIn(b"already exists", response.data)

    def test_login_rejects_wrong_password_and_dashboard_requires_login(self):
        self.post_form(
            "/register",
            data={
                "name": "Ada",
                "email": "ada@example.com",
                "phone": "+1 (555) 010-1234",
                "password": "securepass123",
                "role": "elderly",
            },
        )
        response = self.post_form(
            "/login",
            data={"email": "ada@example.com", "password": "incorrect"},
        )
        self.assertIn(b"Email or password is incorrect", response.data)
        self.assertEqual(self.client.get("/dashboard").status_code, 302)

        response = self.post_form(
            "/login",
            data={"email": "ada@example.com", "password": "securepass123"},
            follow_redirects=True,
        )
        self.assertIn(b"Welcome back, Ada", response.data)

    def test_assistance_request_requires_login_and_is_persisted(self):
        response = self.post_form(
            "/assistance-requests", data={"type": "Grocery Shopping"}
        )
        self.assertEqual(response.status_code, 302)

        self.register_and_login()
        response = self.post_form(
            "/assistance-requests",
            data={
                "type": "Not a valid service",
                "description": "",
                "preferred_date": (date.today() + timedelta(days=1)).isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Choose a valid type", response.data)

        response = self.post_form(
            "/assistance-requests",
            data={
                "type": "Grocery Shopping",
                "description": "",
                "preferred_date": (date.today() + timedelta(days=1)).isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Description is required", response.data)

        response = self.post_form(
            "/assistance-requests",
            data={
                "type": "Grocery Shopping",
                "description": "Please bring my groceries.",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Choose a preferred date", response.data)

        response = self.post_form(
            "/assistance-requests",
            data={
                "type": "Grocery Shopping",
                "description": "No",
                "preferred_date": (date.today() + timedelta(days=1)).isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Description must be at least 5 characters", response.data)

        response = self.post_form(
            "/assistance-requests",
            data={
                "type": "Grocery Shopping",
                "description": "Please bring my groceries.",
                "preferred_date": (date.today() - timedelta(days=1)).isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Preferred date cannot be in the past", response.data)

        response = self.post_form(
            "/assistance-requests",
            data={
                "type": "Medicine Pickup",
                "description": "Please call first.",
                "preferred_date": (date.today() + timedelta(days=1)).isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Medicine Pickup", response.data)
        self.assertIn(b"Your assistance request has been submitted", response.data)

    def test_service_visit_validates_and_is_persisted(self):
        self.register_and_login()
        response = self.post_form(
            "/service-visits",
            data={
                "date": "invalid",
                "time": "10:00 am",
                "service_type": "Grocery Shopping",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Choose a valid visit date", response.data)

        response = self.post_form(
            "/service-visits",
            data={
                "date": (date.today() - timedelta(days=1)).isoformat(),
                "time": "10:00 am",
                "service_type": "Grocery Shopping",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Visit date cannot be in the past", response.data)

        future_date = (date.today() + timedelta(days=1)).isoformat()
        for invalid_fields, message in (
            ({"service_type": "Unknown service"}, b"Choose a valid service type"),
            ({"time": "5:00 pm"}, b"Choose a valid visit time"),
        ):
            response = self.post_form(
                "/service-visits",
                data={
                    "date": future_date,
                    "time": "10:00 am",
                    "service_type": "Grocery Shopping",
                    **invalid_fields,
                },
                follow_redirects=True,
            )
            self.assertIn(message, response.data)

        past_times = [
            visit_time
            for visit_time in (
                "9:00 am",
                "10:00 am",
                "11:00 am",
                "1:00 pm",
                "2:00 pm",
                "3:00 pm",
            )
            if datetime.strptime(visit_time.upper(), "%I:%M %p").time()
            <= datetime.now().time()
        ]
        if past_times:
            response = self.post_form(
                "/service-visits",
                data={
                    "date": date.today().isoformat(),
                    "time": past_times[-1],
                    "service_type": "Grocery Shopping",
                },
                follow_redirects=True,
            )
            self.assertIn(b"Visit date and time must be in the future", response.data)

        response = self.post_form(
            "/service-visits",
            data={
                "date": future_date,
                "time": "10:00 am",
                "service_type": "Grocery Shopping",
                "instructions": "Please ring the bell.",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your visit request has been saved", response.data)
        self.assertIn(b"Grocery Shopping", response.data)
        self.assertIn(b"Please ring the bell.", response.data)
        self.assertIn(b"Requested", response.data)
        response = self.post_form(
            "/service-visits",
            data={
                "date": (date.today() + timedelta(days=2)).isoformat(),
                "time": "11:00 am",
                "service_type": "Cleaning Assistance",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your visit request has been saved", response.data)

    def test_daily_checkin_is_recorded_once_per_day(self):
        self.register_and_login()
        with app.app_context():
            user_id = get_user_by_email("ada@example.com")["id"]
            connection = get_connection()
            try:
                connection.execute(
                    """
                    UPDATE checkins
                    SET scheduled_time = ?, status = 'scheduled',
                        completed_time = NULL, grace_period_minutes = 240
                    WHERE user_id = ? AND date(scheduled_time) = ?
                    """,
                    (
                        datetime.now().replace(microsecond=0).isoformat(),
                        user_id,
                        date.today().isoformat(),
                    ),
                )
                connection.commit()
            finally:
                connection.close()

        response = self.post_form("/daily-check-in", {}, follow_redirects=True)
        self.assertIn(b"Your daily check-in has been recorded", response.data)
        self.assertIn(b"Status: Completed", response.data)
        self.assertIn(b"Latest check-in", response.data)

        response = self.post_form("/daily-check-in", {}, follow_redirects=True)
        self.assertIn(b"already recorded", response.data)

    def test_checkin_schedule_validates_and_saves(self):
        self.register_and_login()
        response = self.post_form(
            "/checkin-schedule",
            data={"daily_time": "25:00", "grace_period_minutes": "30"},
            follow_redirects=True,
        )
        self.assertIn(b"Choose a valid daily check-in time", response.data)

        response = self.post_form(
            "/checkin-schedule",
            data={"daily_time": "08:30", "grace_period_minutes": "4"},
            follow_redirects=True,
        )
        self.assertIn(b"grace period from 5 to 240 minutes", response.data)

        response = self.post_form(
            "/checkin-schedule",
            data={"daily_time": "08:30", "grace_period_minutes": "45"},
            follow_redirects=True,
        )
        self.assertIn(b"Your check-in schedule is saved", response.data)
        self.assertIn(b'value="08:30"', response.data)
        self.assertIn(b'value="45"', response.data)

    def test_logout_clears_session_and_cookie_settings_are_secure(self):
        self.post_form(
            "/register",
            data={
                "name": "Ada Johnson",
                "email": "ada@example.com",
                "phone": "+1 (555) 010-1234",
                "password": "securepass123",
                "role": "elderly",
            },
            follow_redirects=True,
        )
        response = self.post_form(
            "/login",
            data={"email": "ada@example.com", "password": "securepass123"},
        )
        cookie = response.headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        with self.client.session_transaction() as browser_session:
            self.assertTrue(browser_session.permanent)

        response = self.post_form("/logout", {}, follow_redirects=True)
        self.assertIn(b"You have been logged out", response.data)
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("user_id", browser_session)
        self.assertEqual(self.client.get("/dashboard").status_code, 302)

    def test_csrf_token_is_required_for_post_requests(self):
        response = self.client.post(
            "/register",
            data={
                "name": "Ada",
                "email": "ada@example.com",
                "phone": "+1 (555) 010-1234",
                "password": "securepass123",
                "role": "elderly",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"reload the page", response.data)

    def test_caregiver_role_is_limited_to_own_dashboard_and_cannot_check_in(self):
        response = self.register_and_login(
            email="caregiver@example.com",
            role="caregiver",
            name="Casey Caregiver",
        )
        self.assertIn(b"Caregiver tools", response.data)
        self.assertIn(b"Caregiver dashboard sections", response.data)
        self.assertNotIn(b"Not checked in yet", response.data)

        response = self.post_form(
            "/daily-check-in", {}, follow_redirects=False
        )
        self.assertEqual(response.status_code, 403)
        response = self.post_form(
            "/designated-contacts",
            data={
                "contact_name": "Casey Example",
                "contact_email": "casey@example.test",
                "relationship": "Friend",
                "email_consent": "yes",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn(b"not available for your account", response.data)
        response = self.post_form(
            "/service-visits",
            data={
                "date": (date.today() + timedelta(days=1)).isoformat(),
                "time": "10:00 am",
                "service_type": "Grocery Shopping",
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_caregiver_dashboard_uses_only_accepted_links_and_live_data(self):
        self.register_and_login()
        with app.app_context():
            ada_id = get_user_by_email("ada@example.com")["id"]
            caregiver_id = create_user(
                "Casey Caregiver",
                "caregiver@example.com",
                generate_password_hash("securepass123"),
                role="caregiver",
            )
            eve_id = create_user(
                "Eve Linked",
                "eve@example.com",
                generate_password_hash("securepass123"),
            )
            unlinked_id = create_user(
                "Morgan Unlinked",
                "morgan@example.com",
                generate_password_hash("securepass123"),
            )
            connection = get_connection()
            try:
                connection.executemany(
                    """
                    INSERT INTO caregiver_links
                        (elderly_user_id, caregiver_user_id, status)
                    VALUES (?, ?, 'accepted')
                    """,
                    ((ada_id, caregiver_id), (eve_id, caregiver_id)),
                )
                connection.commit()
            finally:
                connection.close()

            create_assistance_request(
                ada_id,
                "Grocery Shopping",
                "Please pick up groceries.",
                date.today().isoformat(),
            )
            create_assistance_request(
                eve_id,
                "Medicine Pickup",
                "Please collect the refill.",
                date.today().isoformat(),
            )
            connection = get_connection()
            try:
                assigned_request_id = connection.execute(
                    """
                    SELECT id
                    FROM assistance_requests
                    WHERE user_id = ? AND service_type = ?
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (eve_id, "Medicine Pickup"),
                ).fetchone()["id"]
            finally:
                connection.close()
            self.assertTrue(
                update_assistance_request_status(
                    assigned_request_id,
                    caregiver_id,
                    "caregiver",
                    "accepted",
                )
            )
            create_assistance_request(
                unlinked_id,
                "Cleaning Assistance",
                "Private unlinked request.",
                date.today().isoformat(),
            )
            create_service_visit(
                ada_id,
                "Cleaning Assistance",
                (date.today() + timedelta(days=2)).isoformat(),
                "10:00 am",
            )
            create_service_visit(
                unlinked_id,
                "Grocery Shopping",
                (date.today() + timedelta(days=2)).isoformat(),
                "11:00 am",
            )

            ensure_today_checkin(ada_id)
            connection = get_connection()
            try:
                connection.execute(
                    """
                    UPDATE checkins
                    SET scheduled_time = ?, status = 'scheduled',
                        grace_period_minutes = 0
                    WHERE user_id = ? AND date(scheduled_time) = ?
                    """,
                    (
                        f"{date.today().isoformat()}T00:00:00",
                        ada_id,
                        date.today().isoformat(),
                    ),
                )
                connection.commit()
            finally:
                connection.close()
            ensure_today_checkin(eve_id)
            self.assertEqual(complete_daily_checkin(eve_id), "completed")
            create_emergency_contact(
                ada_id,
                "Designated Contact",
                "Friend",
                contact_email="contact@example.test",
                consent_status="consented",
            )
            self.assertEqual(process_due_checkins(ada_id), 1)
            notification_id = get_notifications(ada_id)[0]["id"]
            self.assertTrue(mark_notification_sent(notification_id))
            self.assertTrue(
                acknowledge_notification(notification_id, 1)
            )

        self.post_form("/logout", {}, follow_redirects=True)
        response = self.post_form(
            "/login",
            data={
                "email": "caregiver@example.com",
                "password": "securepass123",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("Assistance management", page)
        self.assertIn("Service visit management", page)
        self.assertIn("Check-in monitoring", page)
        self.assertIn("Notification history", page)
        self.assertIn("Ada Johnson", page)
        self.assertIn("Eve Linked", page)
        self.assertNotIn("Morgan Unlinked", page)
        self.assertNotIn("Private unlinked request.", page)
        self.assertNotIn("ada@example.com", page)
        for value, label in (
            ("2", "Elderly users assigned"),
            ("1", "Pending assistance requests"),
            ("1", "Upcoming service visits"),
            ("1", "Completed check-ins today"),
            ("1", "Overdue check-ins today"),
        ):
            with self.subTest(summary=label):
                self.assertRegex(
                    page,
                    rf'<span class="summary-value">{value}</span>\s*'
                    rf'<span class="summary-label">{re.escape(label)}</span>',
                )
        self.assertIn("Overdue", page)
        self.assertIn("Acknowledged by contact", page)

    def test_caregiver_cannot_view_another_users_records(self):
        self.register_and_login()
        response = self.post_form(
            "/assistance-requests",
            data={
                "type": "Cleaning Assistance",
                "description": "Private elderly-user request",
                "preferred_date": (date.today() + timedelta(days=2)).isoformat(),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Private elderly-user request", response.data)
        self.post_form("/logout", {}, follow_redirects=True)
        response = self.register_and_login(
            email="caregiver@example.com",
            role="caregiver",
            name="Casey Caregiver",
        )
        self.assertIn(b"Casey Caregiver", response.data)
        self.assertNotIn(b"Private elderly-user request", response.data)

    def test_linked_caregiver_can_manage_only_authorized_requests(self):
        self.register_and_login()
        with app.app_context():
            elderly_id = get_user_by_email("ada@example.com")["id"]
            caregiver_id = create_user(
                "Casey Caregiver",
                "caregiver@example.com",
                generate_password_hash("securepass123"),
                role="caregiver",
            )
            create_user(
                "Other Caregiver",
                "other-caregiver@example.com",
                generate_password_hash("securepass123"),
                role="caregiver",
            )

        future_date = (date.today() + timedelta(days=2)).isoformat()
        response = self.post_form(
            "/assistance-requests",
            data={
                "type": "Grocery Shopping",
                "description": "Please pick up groceries.",
                "preferred_date": future_date,
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your assistance request has been submitted", response.data)
        response = self.post_form(
            "/caregiver-invitations",
            data={"caregiver_email": "missing@example.com"},
            follow_redirects=True,
        )
        self.assertIn(b"No caregiver account was found", response.data)
        response = self.post_form(
            "/caregiver-invitations",
            data={"caregiver_email": "caregiver@example.com"},
            follow_redirects=True,
        )
        self.assertIn(b"Caregiver invitation sent", response.data)

        self.post_form("/logout", {}, follow_redirects=True)
        response = self.post_form(
            "/login",
            data={
                "email": "caregiver@example.com",
                "password": "securepass123",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Ada Johnson", response.data)
        self.assertNotIn(b"Please pick up groceries.", response.data)
        invitation_id = self._get_caregiver_invitation_id(caregiver_id)
        response = self.post_form(
            f"/caregiver-invitations/{invitation_id}/respond",
            data={"response": "accept"},
            follow_redirects=True,
        )
        self.assertIn(b"invitation has been accepted", response.data)
        self.assertIn(b"Please pick up groceries.", response.data)

        request_id = self._get_assistance_request_id(elderly_id)
        response = self.post_form(
            f"/assistance-requests/{request_id}/status",
            data={"status": "accepted"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)
        response = self.post_form(
            f"/assistance-requests/{request_id}/status",
            data={"status": "in_progress"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)
        response = self.post_form(
            f"/assistance-requests/{request_id}/status",
            data={"status": "completed"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)

        self.post_form("/logout", {}, follow_redirects=True)
        self.post_form(
            "/login",
            data={"email": "ada@example.com", "password": "securepass123"},
            follow_redirects=True,
        )
        response = self.post_form(
            "/assistance-requests",
            data={
                "type": "Bill Payment Assistance",
                "description": "Help me pay the electricity bill.",
                "preferred_date": future_date,
            },
            follow_redirects=True,
        )
        self.assertIn(b"Bill Payment Assistance", response.data)
        second_request_id = self._get_assistance_request_id(elderly_id)
        self.assertNotEqual(request_id, second_request_id)

        self.post_form("/logout", {}, follow_redirects=True)
        self.post_form(
            "/login",
            data={
                "email": "other-caregiver@example.com",
                "password": "securepass123",
            },
            follow_redirects=True,
        )
        response = self.client.get("/dashboard")
        self.assertNotIn(b"Help me pay the electricity bill.", response.data)
        response = self.post_form(
            f"/assistance-requests/{second_request_id}/status",
            data={"status": "accepted"},
        )
        self.assertEqual(response.status_code, 403)

        self.post_form("/logout", {}, follow_redirects=True)
        self.post_form(
            "/login",
            data={
                "email": "caregiver@example.com",
                "password": "securepass123",
            },
            follow_redirects=True,
        )
        response = self.post_form(
            f"/assistance-requests/{second_request_id}/status",
            data={"status": "cancelled"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)

        self.post_form("/logout", {}, follow_redirects=True)
        response = self.post_form(
            "/login",
            data={"email": "ada@example.com", "password": "securepass123"},
            follow_redirects=True,
        )
        self.assertIn(b"Cancelled", response.data)

    def _get_caregiver_invitation_id(self, caregiver_id):
        with app.app_context():
            connection = get_connection()
            try:
                row = connection.execute(
                    """
                    SELECT id FROM caregiver_links
                    WHERE caregiver_user_id = ? AND status = 'pending'
                    """,
                    (caregiver_id,),
                ).fetchone()
                return row["id"]
            finally:
                connection.close()

    def _get_assistance_request_id(self, elderly_id):
        with app.app_context():
            connection = get_connection()
            try:
                row = connection.execute(
                    """
                    SELECT id FROM assistance_requests
                    WHERE user_id = ? ORDER BY id DESC LIMIT 1
                    """,
                    (elderly_id,),
                ).fetchone()
                return row["id"]
            finally:
                connection.close()

    def test_linked_caregiver_manages_visits_and_same_slot_conflicts(self):
        self.register_and_login()
        with app.app_context():
            elderly_id = get_user_by_email("ada@example.com")["id"]
            caregiver_id = create_user(
                "Casey Caregiver",
                "caregiver@example.com",
                generate_password_hash("securepass123"),
                role="caregiver",
            )
            create_user(
                "Other Caregiver",
                "other-caregiver@example.com",
                generate_password_hash("securepass123"),
                role="caregiver",
            )

        visit_date = (date.today() + timedelta(days=3)).isoformat()
        visit_requests = (
            ("Grocery Shopping", "10:00 am", "Please call before arriving."),
            ("Medicine Pickup", "10:00 am", "Please use the side door."),
            ("Cleaning Assistance", "11:00 am", "Use the front entrance."),
            ("Bill Payment Assistance", "1:00 pm", "Bring the payment form."),
        )
        for service_type, visit_time, instructions in visit_requests:
            response = self.post_form(
                "/service-visits",
                data={
                    "date": visit_date,
                    "time": visit_time,
                    "service_type": service_type,
                    "instructions": instructions,
                },
                follow_redirects=True,
            )
            self.assertIn(b"Your visit request has been saved", response.data)

        visit_ids = self._get_service_visit_ids(elderly_id)
        response = self.post_form(
            "/caregiver-invitations",
            data={"caregiver_email": "caregiver@example.com"},
            follow_redirects=True,
        )
        self.assertIn(b"Caregiver invitation sent", response.data)
        self.post_form("/logout", {}, follow_redirects=True)
        self.post_form(
            "/login",
            data={
                "email": "caregiver@example.com",
                "password": "securepass123",
            },
            follow_redirects=True,
        )
        self.assertNotIn(b"Please call before arriving.", self.client.get("/dashboard").data)
        invitation_id = self._get_caregiver_invitation_id(caregiver_id)
        response = self.post_form(
            f"/caregiver-invitations/{invitation_id}/respond",
            data={"response": "accept"},
            follow_redirects=True,
        )
        self.assertIn(b"Please call before arriving.", response.data)

        response = self.post_form(
            f"/service-visits/{visit_ids[0]}/status",
            data={"status": "confirmed"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)
        self.post_form("/logout", {}, follow_redirects=True)
        self.post_form(
            "/login",
            data={
                "email": "other-caregiver@example.com",
                "password": "securepass123",
            },
            follow_redirects=True,
        )
        self.assertNotIn(b"Please use the side door.", self.client.get("/dashboard").data)
        response = self.post_form(
            f"/service-visits/{visit_ids[1]}/status",
            data={"status": "confirmed"},
        )
        self.assertEqual(response.status_code, 403)

        self.post_form("/logout", {}, follow_redirects=True)
        self.post_form(
            "/login",
            data={
                "email": "caregiver@example.com",
                "password": "securepass123",
            },
            follow_redirects=True,
        )
        response = self.post_form(
            f"/service-visits/{visit_ids[1]}/status",
            data={"status": "confirmed"},
            follow_redirects=True,
        )
        self.assertIn(b"already have a confirmed appointment", response.data)

        response = self.post_form(
            f"/service-visits/{visit_ids[0]}/status",
            data={"status": "cancelled"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)
        response = self.post_form(
            f"/service-visits/{visit_ids[1]}/status",
            data={"status": "confirmed"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)
        response = self.post_form(
            f"/service-visits/{visit_ids[1]}/status",
            data={"status": "completed"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)
        with app.app_context():
            create_service_visit(
                elderly_id,
                "Other Household Help",
                visit_date,
                "10:00 am",
                "Duplicate time slot.",
            )
        duplicate_visit_id = self._get_service_visit_ids(elderly_id)[-1]
        response = self.post_form(
            f"/service-visits/{duplicate_visit_id}/status",
            data={"status": "confirmed"},
            follow_redirects=True,
        )
        self.assertIn(b"already have a confirmed appointment", response.data)
        response = self.post_form(
            f"/service-visits/{visit_ids[2]}/status",
            data={"status": "cancelled"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)
        response = self.post_form(
            f"/service-visits/{visit_ids[3]}/status",
            data={"status": "confirmed"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)

        self.post_form("/logout", {}, follow_redirects=True)
        response = self.post_form(
            "/login",
            data={"email": "ada@example.com", "password": "securepass123"},
            follow_redirects=True,
        )
        self.assertIn(b"Cancelled", response.data)
        response = self.post_form(
            f"/service-visits/{visit_ids[3]}/status",
            data={"status": "cancelled"},
            follow_redirects=True,
        )
        self.assertIn(b"status has been updated", response.data)
        self.assertEqual(
            self._get_service_visit_statuses(elderly_id),
            ["cancelled", "completed", "cancelled", "cancelled", "requested"],
        )

    def _get_service_visit_ids(self, elderly_id):
        with app.app_context():
            connection = get_connection()
            try:
                rows = connection.execute(
                    """
                    SELECT id FROM service_visits
                    WHERE user_id = ? ORDER BY id
                    """,
                    (elderly_id,),
                ).fetchall()
                return [row["id"] for row in rows]
            finally:
                connection.close()

    def _get_service_visit_statuses(self, elderly_id):
        with app.app_context():
            connection = get_connection()
            try:
                rows = connection.execute(
                    """
                    SELECT status FROM service_visits
                    WHERE user_id = ? ORDER BY id
                    """,
                    (elderly_id,),
                ).fetchall()
                return [row["status"] for row in rows]
            finally:
                connection.close()
