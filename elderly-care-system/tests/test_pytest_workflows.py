from html.parser import HTMLParser
from datetime import date, datetime, timedelta
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from werkzeug.security import check_password_hash, generate_password_hash

from app import app
from database import (
    CHECKIN_NOTIFICATION_MESSAGE,
    create_checkin,
    create_emergency_contact,
    create_user,
    get_connection,
    get_user_by_email,
    init_db,
    process_due_checkins,
)
from notification_service import send_pending_notifications


class NavigationParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if "id" in attributes:
            self.ids.add(attributes["id"])
        if tag == "a" and "href" in attributes:
            self.hrefs.append(attributes["href"])


@pytest.fixture
def database(tmp_path):
    config_keys = (
        "DATABASE_PATH",
        "SECRET_KEY",
        "TESTING",
        "SESSION_COOKIE_SECURE",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USERNAME",
        "SMTP_PASSWORD",
        "SMTP_FROM_EMAIL",
        "SMTP_USE_TLS",
        "SMTP_TIMEOUT_SECONDS",
        "PUBLIC_BASE_URL",
    )
    original_config = {key: app.config[key] for key in config_keys}
    app.config.update(
        TESTING=True,
        SECRET_KEY="pytest-integration-secret-key",
        SESSION_COOKIE_SECURE=False,
        DATABASE_PATH=tmp_path / "pytest.sqlite3",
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

    try:
        yield app
    finally:
        app.config.update(original_config)


@pytest.fixture
def client(database):
    return database.test_client()


def post_form(client, path, data, **kwargs):
    client.get("/")
    with client.session_transaction() as browser_session:
        form_data = {**data, "_csrf_token": browser_session["_csrf_token"]}
    return client.post(path, data=form_data, **kwargs)


def assert_navigation_links_work(client, path):
    response = client.get(path)
    assert response.status_code == 200
    parser = NavigationParser()
    parser.feed(response.get_data(as_text=True))
    assert "main-content" in parser.ids

    for href in parser.hrefs:
        if href.startswith("#"):
            assert href[1:] in parser.ids
        elif href.startswith("/"):
            assert client.get(urlsplit(href).path).status_code < 500


def test_routes_render_and_protect_dashboard(client):
    for path in ("/", "/login", "/register"):
        response = client.get(path)
        assert response.status_code == 200

    response = client.get("/dashboard")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]

    methods_by_endpoint = {
        rule.endpoint: rule.methods for rule in app.url_map.iter_rules()
    }
    assert methods_by_endpoint["dashboard"] == {"GET", "HEAD", "OPTIONS"}
    assert "POST" in methods_by_endpoint["assistance_requests"]
    assert "POST" in methods_by_endpoint["service_visits"]
    assert "POST" in methods_by_endpoint["daily_check_in"]
    assert "GET" in methods_by_endpoint["acknowledge_contact_notification"]
    assert "POST" in methods_by_endpoint["acknowledge_contact_notification"]


def test_navigation_targets_on_public_and_role_dashboards(client, database):
    for path in ("/", "/login", "/register"):
        assert_navigation_links_work(client, path)

    post_form(
        client,
        "/register",
        {
            "name": "Eden Elder",
            "email": "eden@example.test",
            "phone": "+1 (555) 010-1234",
            "password": "secure-password-123",
            "role": "elderly",
        },
    )
    post_form(
        client,
        "/login",
        {"email": "eden@example.test", "password": "secure-password-123"},
    )
    assert_navigation_links_work(client, "/dashboard")

    caregiver_client = database.test_client()
    post_form(
        caregiver_client,
        "/register",
        {
            "name": "Caregiver Example",
            "email": "caregiver@example.test",
            "phone": "+1 (555) 010-5678",
            "password": "secure-password-123",
            "role": "caregiver",
        },
    )
    post_form(
        caregiver_client,
        "/login",
        {
            "email": "caregiver@example.test",
            "password": "secure-password-123",
        },
    )
    assert_navigation_links_work(caregiver_client, "/dashboard")


def test_form_feedback_uses_accessible_error_and_success_announcements(client):
    error_response = post_form(
        client,
        "/login",
        {"email": "", "password": ""},
    )
    assert b"Enter both your email address and password." in error_response.data
    assert b'role="alert" aria-live="assertive"' in error_response.data

    success_response = post_form(
        client,
        "/register",
        {
            "name": "Taylor Example",
            "email": "taylor@example.test",
            "phone": "+1 (555) 010-1234",
            "password": "secure-password-123",
            "role": "elderly",
        },
        follow_redirects=True,
    )
    assert b"Your account has been created" in success_response.data
    assert b'role="status" aria-live="polite"' in success_response.data


def test_registration_login_assistance_visits_and_checkin(client):
    registration = post_form(
        client,
        "/register",
        {
            "name": "Alex Example",
            "email": "alex@example.test",
            "phone": "+1 (555) 010-1234",
            "password": "secure-password-123",
            "role": "elderly",
        },
        follow_redirects=True,
    )
    assert registration.status_code == 200
    assert b"Your account has been created" in registration.data

    with app.app_context():
        user = get_user_by_email("alex@example.test")
    assert user is not None
    assert check_password_hash(user["password_hash"], "secure-password-123")

    login = post_form(
        client,
        "/login",
        {"email": "alex@example.test", "password": "secure-password-123"},
        follow_redirects=True,
    )
    assert login.status_code == 200
    assert b"Welcome back, Alex" in login.data

    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    request_response = post_form(
        client,
        "/assistance-requests",
        {
            "type": "Grocery Shopping",
            "description": "Please bring groceries.",
            "preferred_date": tomorrow,
        },
        follow_redirects=True,
    )
    assert b"Your assistance request has been submitted" in request_response.data

    visit_response = post_form(
        client,
        "/service-visits",
        {
            "service_type": "Cleaning Assistance",
            "date": tomorrow,
            "time": "10:00 am",
            "instructions": "Please ring the bell.",
        },
        follow_redirects=True,
    )
    assert b"Your visit request has been saved" in visit_response.data
    assert b"Please ring the bell." in visit_response.data

    with app.app_context():
        connection = get_connection()
        try:
            assert connection.execute(
                "PRAGMA foreign_keys"
            ).fetchone()[0] == 1
            assert connection.execute(
                "SELECT COUNT(*) FROM assistance_requests"
            ).fetchone()[0] == 1
            assert connection.execute(
                "SELECT COUNT(*) FROM service_visits"
            ).fetchone()[0] == 1
        finally:
            connection.close()

    checkin_response = post_form(
        client, "/daily-check-in", {}, follow_redirects=True
    )
    assert checkin_response.status_code == 200
    assert (
        b"Your daily check-in has been recorded" in checkin_response.data
        or b"Your check-in for today is already recorded" in checkin_response.data
        or b"Thanks for checking in" in checkin_response.data
    )


def test_overdue_checkin_email_delivery_uses_mock_smtp(database):
    now = datetime.now().replace(microsecond=0)
    scheduled_time = now - timedelta(minutes=31)
    with database.app_context():
        user_id = create_user(
            "Morgan Example",
            "morgan@example.test",
            generate_password_hash("secure-password-123"),
        )
        create_emergency_contact(
            user_id,
            "Casey Example",
            "Friend",
            contact_email="casey@example.test",
            consent_status="consented",
        )
        create_checkin(
            user_id,
            scheduled_time.isoformat(timespec="seconds"),
            grace_period_minutes=30,
        )
        assert process_due_checkins(user_id, now=now) == 1

        with patch("notification_service.smtplib.SMTP") as smtp:
            smtp_connection = smtp.return_value.__enter__.return_value
            assert send_pending_notifications(now=now) == 1

    smtp.assert_called_once_with("smtp.example.test", 587, timeout=5)
    smtp_connection.starttls.assert_called_once()
    smtp_connection.send_message.assert_called_once()
    message = smtp_connection.send_message.call_args.args[0]
    assert message["Subject"] == "Check-in Reminder"
    assert message["To"] == "casey@example.test"
    assert CHECKIN_NOTIFICATION_MESSAGE in message.get_content()
