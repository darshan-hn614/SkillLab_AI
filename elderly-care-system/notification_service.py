import logging
import smtplib
import ssl
from email.message import EmailMessage

from flask import current_app
from itsdangerous import BadSignature, URLSafeTimedSerializer

from database import (
    CHECKIN_NOTIFICATION_MESSAGE,
    claim_pending_notifications,
    get_elderly_user_ids,
    ensure_today_checkin,
    mark_notification_sent,
    notification_is_sendable,
    process_due_checkins,
    record_notification_failure,
)


logger = logging.getLogger(__name__)
ACKNOWLEDGEMENT_TOKEN_SALT = "designated-contact-notification-acknowledgement"
EMAIL_SUBJECT = "Check-in Reminder"
MAX_DELIVERY_ATTEMPTS = 5


def _token_serializer():
    return URLSafeTimedSerializer(
        current_app.config["SECRET_KEY"],
        salt=ACKNOWLEDGEMENT_TOKEN_SALT,
    )


def create_acknowledgement_token(notification_id, contact_id):
    return _token_serializer().dumps(
        {"notification_id": notification_id, "contact_id": contact_id}
    )


def verify_acknowledgement_token(token, notification_id, contact_id):
    try:
        claims = _token_serializer().loads(
            token,
            max_age=current_app.config["NOTIFICATION_ACK_TOKEN_MAX_AGE_SECONDS"],
        )
    except BadSignature:
        return False
    return claims == {
        "notification_id": notification_id,
        "contact_id": contact_id,
    }


def validate_smtp_configuration():
    required_settings = ("SMTP_HOST", "SMTP_FROM_EMAIL")
    missing_settings = [
        setting
        for setting in required_settings
        if not current_app.config.get(setting)
    ]
    if missing_settings:
        raise RuntimeError(
            "Set the following email environment variables before starting the "
            f"notification worker: {', '.join(missing_settings)}."
        )

    username = current_app.config.get("SMTP_USERNAME")
    password = current_app.config.get("SMTP_PASSWORD")
    if bool(username) != bool(password):
        raise RuntimeError(
            "SMTP_USERNAME and SMTP_PASSWORD must either both be set or both be empty."
        )
    if username and not current_app.config["SMTP_USE_TLS"]:
        raise RuntimeError("Enable SMTP_USE_TLS when authenticating with SMTP.")


def _acknowledgement_url(notification_id, contact_id):
    token = create_acknowledgement_token(notification_id, contact_id)
    base_url = current_app.config["PUBLIC_BASE_URL"].rstrip("/")
    return (
        f"{base_url}/notifications/{notification_id}/acknowledge/"
        f"{contact_id}/{token}"
    )


def build_notification_email(notification):
    message = EmailMessage()
    message["Subject"] = EMAIL_SUBJECT
    message["From"] = current_app.config["SMTP_FROM_EMAIL"]
    message["To"] = notification["contact_email"]
    acknowledgement_url = _acknowledgement_url(
        notification["id"], notification["contact_id"]
    )
    message.set_content(
        f"{CHECKIN_NOTIFICATION_MESSAGE}\n\n"
        f"Acknowledge receiving this alert: {acknowledgement_url}\n"
        "Email delivery does not confirm that the alert has been read."
    )
    return message


def send_notification_email(notification):
    validate_smtp_configuration()
    message = build_notification_email(notification)
    with smtplib.SMTP(
        current_app.config["SMTP_HOST"],
        current_app.config["SMTP_PORT"],
        timeout=current_app.config["SMTP_TIMEOUT_SECONDS"],
    ) as smtp:
        if current_app.config["SMTP_USE_TLS"]:
            smtp.starttls(context=ssl.create_default_context())
        username = current_app.config.get("SMTP_USERNAME")
        if username:
            smtp.login(username, current_app.config["SMTP_PASSWORD"])
        smtp.send_message(message)


def process_due_checkins_once(now=None):
    processed_count = 0
    for user_id in get_elderly_user_ids():
        ensure_today_checkin(user_id, now=now)
        processed_count += process_due_checkins(user_id, now=now)
    return processed_count


def send_pending_notifications(now=None):
    claimed_notifications = claim_pending_notifications(now=now)
    sent_count = 0
    for notification in claimed_notifications:
        if not notification_is_sendable(notification["id"]):
            continue
        try:
            send_notification_email(notification)
        except (OSError, smtplib.SMTPException) as error:
            retry_delay = min(
                3600, 60 * (2 ** notification["attempt_count"])
            )
            record_notification_failure(
                notification["id"],
                now=now,
                retry_after_seconds=retry_delay,
                max_attempts=MAX_DELIVERY_ATTEMPTS,
            )
            logger.warning(
                "Email delivery failed for notification %s (%s).",
                notification["id"],
                type(error).__name__,
            )
        else:
            if mark_notification_sent(notification["id"], now=now):
                sent_count += 1
    return sent_count
