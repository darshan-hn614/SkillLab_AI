import logging
import os
import time
from datetime import datetime

from app import app
from notification_service import (
    process_due_checkins_once,
    send_pending_notifications,
    validate_smtp_configuration,
)


logger = logging.getLogger("notification_worker")


def run_worker():
    poll_interval = app.config["NOTIFICATION_POLL_INTERVAL_SECONDS"]
    if poll_interval < 15:
        raise ValueError("NOTIFICATION_POLL_INTERVAL_SECONDS must be at least 15.")
    secret_key = os.environ.get("SECRET_KEY", "")
    if len(secret_key) < 32:
        raise RuntimeError(
            "Set a stable SECRET_KEY of at least 32 characters before starting "
            "the notification worker so acknowledgement links remain secure "
            "and valid across restarts."
        )

    with app.app_context():
        validate_smtp_configuration()

    logger.info("Designated-contact notification worker started.")
    while True:
        with app.app_context():
            now = datetime.now().astimezone()
            overdue_count = process_due_checkins_once(now=now)
            sent_count = send_pending_notifications(now=now)
            logger.info(
                "Worker cycle complete: %s check-ins overdue, %s emails sent.",
                overdue_count,
                sent_count,
            )
        time.sleep(poll_interval)


if __name__ == "__main__":
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    run_worker()
