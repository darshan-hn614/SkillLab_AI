import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path

from flask import current_app

from config import Config


CHECKIN_NOTIFICATION_MESSAGE = (
    "An elderly user you are registered to support\n"
    "has not completed their scheduled check-in.\n"
    "Please contact them to confirm they are okay."
)


def _database_path():
    try:
        return Path(current_app.config["DATABASE_PATH"])
    except RuntimeError:
        return Config.DATABASE_PATH


def get_connection():
    database_path = _database_path()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def connection_scope():
    connection = get_connection()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _table_exists(connection, table_name):
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(connection, table_name):
    return {
        row["name"]
        for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }


def _create_or_update_users(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            phone TEXT,
            role TEXT NOT NULL DEFAULT 'elderly'
                CHECK (role IN ('elderly', 'caregiver')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    columns = _table_columns(connection, "users")
    if "phone" not in columns:
        connection.execute("ALTER TABLE users ADD COLUMN phone TEXT")
    if "role" not in columns:
        connection.execute(
            """
            ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'elderly'
                CHECK (role IN ('elderly', 'caregiver'))
            """
        )
    connection.execute(
        "UPDATE users SET role = 'elderly' WHERE role NOT IN ('elderly', 'caregiver')"
    )


def _create_or_update_assistance_requests(connection):
    if not _table_exists(connection, "assistance_requests"):
        connection.execute(
            """
            CREATE TABLE assistance_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                service_type TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                preferred_date TEXT,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN (
                        'pending', 'accepted', 'in_progress', 'completed', 'cancelled'
                    )),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                assigned_caregiver_id INTEGER,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
                FOREIGN KEY (assigned_caregiver_id)
                    REFERENCES users (id) ON DELETE SET NULL
            )
            """
        )
        return

    columns = _table_columns(connection, "assistance_requests")
    if "service_type" in columns and "assigned_caregiver_id" in columns:
        return

    connection.execute("DROP TABLE IF EXISTS assistance_requests_new")
    connection.execute(
        """
        CREATE TABLE assistance_requests_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            service_type TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            preferred_date TEXT,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN (
                    'pending', 'accepted', 'in_progress', 'completed', 'cancelled'
                )),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            assigned_caregiver_id INTEGER,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
            FOREIGN KEY (assigned_caregiver_id)
                REFERENCES users (id) ON DELETE SET NULL
        )
        """
    )

    service_type = "request_type" if "request_type" in columns else "'Other household help'"
    description = "notes" if "notes" in columns else "''"
    preferred_date = "preferred_date" if "preferred_date" in columns else "NULL"
    status = (
        """
        CASE status
            WHEN 'approved' THEN 'accepted'
            WHEN 'pending' THEN 'pending'
            WHEN 'accepted' THEN 'accepted'
            WHEN 'in_progress' THEN 'in_progress'
            WHEN 'completed' THEN 'completed'
            WHEN 'cancelled' THEN 'cancelled'
            ELSE 'pending'
        END
        """
        if "status" in columns
        else "'pending'"
    )
    created_at = "created_at" if "created_at" in columns else "CURRENT_TIMESTAMP"
    assigned_caregiver_id = (
        "assigned_caregiver_id" if "assigned_caregiver_id" in columns else "NULL"
    )
    connection.execute(
        f"""
        INSERT INTO assistance_requests_new
            (id, user_id, service_type, description, preferred_date, status, created_at,
             assigned_caregiver_id)
        SELECT id, user_id, {service_type}, {description}, {preferred_date},
               {status}, {created_at}, {assigned_caregiver_id}
        FROM assistance_requests
        """
    )
    connection.execute("DROP TABLE assistance_requests")
    connection.execute(
        "ALTER TABLE assistance_requests_new RENAME TO assistance_requests"
    )


def _create_caregiver_links(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS caregiver_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            elderly_user_id INTEGER NOT NULL,
            caregiver_user_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'accepted', 'declined', 'cancelled')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (elderly_user_id, caregiver_user_id),
            CHECK (elderly_user_id != caregiver_user_id),
            FOREIGN KEY (elderly_user_id) REFERENCES users (id) ON DELETE CASCADE,
            FOREIGN KEY (caregiver_user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """
    )


def _create_or_update_service_visits(connection):
    if not _table_exists(connection, "service_visits"):
        connection.execute(
            """
            CREATE TABLE service_visits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                service_type TEXT NOT NULL,
                visit_date TEXT NOT NULL,
                visit_time TEXT NOT NULL,
                instructions TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'requested'
                    CHECK (status IN ('requested', 'confirmed', 'completed', 'cancelled')),
                caregiver_id INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
                FOREIGN KEY (caregiver_id) REFERENCES users (id) ON DELETE SET NULL
            )
            """
        )
        return

    columns = _table_columns(connection, "service_visits")
    if "service_type" not in columns:
        connection.execute(
            """
            ALTER TABLE service_visits
            ADD COLUMN service_type TEXT NOT NULL DEFAULT 'General household assistance'
            """
        )
    if "instructions" not in columns:
        connection.execute(
            "ALTER TABLE service_visits ADD COLUMN instructions TEXT NOT NULL DEFAULT ''"
        )
        if "notes" in columns:
            connection.execute(
                """
                UPDATE service_visits
                SET instructions = notes
                WHERE notes IS NOT NULL AND notes != ''
                """
            )
    if "caregiver_id" not in columns:
        connection.execute(
            """
            ALTER TABLE service_visits
            ADD COLUMN caregiver_id INTEGER REFERENCES users (id) ON DELETE SET NULL
            """
        )
    if "created_at" not in columns:
        connection.execute(
            "ALTER TABLE service_visits ADD COLUMN created_at TEXT"
        )
        connection.execute(
            "UPDATE service_visits SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL"
        )
    if "status" not in columns:
        connection.execute(
            """
            ALTER TABLE service_visits
            ADD COLUMN status TEXT NOT NULL DEFAULT 'requested'
            """
        )


def _create_or_update_checkins(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS checkins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            scheduled_time TEXT NOT NULL,
            completed_time TEXT,
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'completed', 'missed', 'cancelled')),
            grace_period_minutes INTEGER NOT NULL DEFAULT 30
                CHECK (grace_period_minutes >= 0),
            UNIQUE (user_id, scheduled_time),
            UNIQUE (id, user_id),
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """
    )

    if not _table_exists(connection, "daily_checkins"):
        return

    columns = _table_columns(connection, "daily_checkins")
    if "checkin_date" in columns:
        created_at = (
            "replace(created_at, ' ', 'T')"
            if "created_at" in columns
            else "NULL"
        )
        connection.execute(
            f"""
            INSERT OR IGNORE INTO checkins
                (id, user_id, scheduled_time, completed_time, status, grace_period_minutes)
            SELECT id, user_id, checkin_date || 'T00:00:00',
                   {created_at}, 'completed', 30
            FROM daily_checkins
            """
        )
    connection.execute("DROP TABLE daily_checkins")


def _create_checkin_schedules(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS checkin_schedules (
            user_id INTEGER PRIMARY KEY,
            daily_time TEXT NOT NULL DEFAULT '09:00',
            grace_period_minutes INTEGER NOT NULL DEFAULT 30
                CHECK (grace_period_minutes BETWEEN 5 AND 240),
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """
    )
    connection.execute(
        """
        INSERT OR IGNORE INTO checkin_schedules (user_id, daily_time)
        SELECT id, '09:00' FROM users
        """
    )


def _create_checkin_events(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS checkin_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            checkin_id INTEGER,
            event_type TEXT NOT NULL
                CHECK (event_type IN (
                    'scheduled', 'completed', 'late_completed', 'overdue',
                    'false_alarm_resolved', 'schedule_updated'
                )),
            details TEXT NOT NULL DEFAULT '',
            occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
            FOREIGN KEY (checkin_id, user_id)
                REFERENCES checkins (id, user_id) ON DELETE CASCADE
        )
        """
    )


def _create_emergency_contacts(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS emergency_contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            elderly_user_id INTEGER NOT NULL,
            contact_name TEXT NOT NULL,
            contact_email TEXT,
            contact_phone TEXT,
            relationship TEXT NOT NULL,
            consent_status TEXT NOT NULL DEFAULT 'pending'
                CHECK (consent_status IN ('pending', 'consented', 'declined')),
            consent_updated_at TEXT,
            elderly_authorized_at TEXT,
            CHECK (contact_email IS NOT NULL OR contact_phone IS NOT NULL),
            UNIQUE (id, elderly_user_id),
            FOREIGN KEY (elderly_user_id) REFERENCES users (id) ON DELETE CASCADE
        )
        """
    )
    if "consent_updated_at" not in _table_columns(connection, "emergency_contacts"):
        connection.execute(
            "ALTER TABLE emergency_contacts ADD COLUMN consent_updated_at TEXT"
        )
    if "elderly_authorized_at" not in _table_columns(connection, "emergency_contacts"):
        connection.execute(
            "ALTER TABLE emergency_contacts ADD COLUMN elderly_authorized_at TEXT"
        )


def _create_notifications(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            contact_id INTEGER NOT NULL,
            checkin_id INTEGER,
            message TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'sent', 'failed')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            sent_at TEXT,
            acknowledged_at TEXT,
            cancelled_at TEXT,
            UNIQUE (checkin_id, contact_id),
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
            FOREIGN KEY (contact_id, user_id)
                REFERENCES emergency_contacts (id, elderly_user_id) ON DELETE CASCADE,
            FOREIGN KEY (checkin_id, user_id)
                REFERENCES checkins (id, user_id) ON DELETE CASCADE
        )
        """
    )
    columns = _table_columns(connection, "notifications")
    if "resolved_at" not in columns:
        connection.execute("ALTER TABLE notifications ADD COLUMN resolved_at TEXT")
    for column, definition in (
        ("sent_at", "TEXT"),
        ("acknowledged_at", "TEXT"),
        ("cancelled_at", "TEXT"),
        ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
        ("last_attempt_at", "TEXT"),
        ("next_attempt_at", "TEXT"),
        ("lease_until", "TEXT"),
    ):
        if column not in columns:
            connection.execute(
                f"ALTER TABLE notifications ADD COLUMN {column} {definition}"
            )


def init_db():
    with connection_scope() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _create_or_update_users(connection)
        _create_or_update_assistance_requests(connection)
        _create_caregiver_links(connection)
        _create_or_update_service_visits(connection)
        _create_checkin_schedules(connection)
        _create_or_update_checkins(connection)
        _create_emergency_contacts(connection)
        _create_checkin_events(connection)
        _create_notifications(connection)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_requests_user ON assistance_requests(user_id, id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_caregiver_links_caregiver "
            "ON caregiver_links(caregiver_user_id, status)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_caregiver_links_elderly "
            "ON caregiver_links(elderly_user_id, status)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_visits_user_date ON service_visits(user_id, visit_date, visit_time)"
        )
        connection.execute("DROP INDEX IF EXISTS idx_visits_caregiver_slot")
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_visits_caregiver_slot_v2
            ON service_visits(caregiver_id, visit_date, visit_time)
            WHERE caregiver_id IS NOT NULL
              AND status IN ('confirmed', 'completed')
            """
        )
        connection.execute("DROP INDEX IF EXISTS idx_checkins_user_schedule")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_contacts_user ON emergency_contacts(elderly_user_id, id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, created_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_notifications_outbox "
            "ON notifications(status, next_attempt_at, lease_until)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_checkin_events_user_time "
            "ON checkin_events(user_id, occurred_at)"
        )


def get_user_by_email(email):
    with connection_scope() as connection:
        return connection.execute(
            """
            SELECT id, name, email, password_hash, role
            FROM users
            WHERE email = ?
            """,
            (email,),
        ).fetchone()


def get_user_by_id(user_id):
    with connection_scope() as connection:
        return connection.execute(
            "SELECT id, name, email, role FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()


def create_user(name, email, password_hash, phone=None, role="elderly"):
    if role not in {"elderly", "caregiver"}:
        raise ValueError("role must be 'elderly' or 'caregiver'")
    if role not in {"elderly", "caregiver"}:
        raise ValueError("role must be 'elderly' or 'caregiver'")
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            INSERT INTO users (name, email, password_hash, phone, role)
            VALUES (?, ?, ?, ?, ?)
            """,
            (name, email, password_hash, phone, role),
        )
        user_id = cursor.lastrowid
        connection.execute(
            "INSERT INTO checkin_schedules (user_id) VALUES (?)",
            (user_id,),
        )
        return user_id


def create_emergency_contact(
    elderly_user_id,
    contact_name,
    relationship,
    contact_email=None,
    contact_phone=None,
    consent_status="pending",
):
    consent_timestamp = (
        datetime.now().astimezone().isoformat(timespec="seconds")
        if consent_status == "consented"
        else None
    )
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            INSERT INTO emergency_contacts
                (elderly_user_id, contact_name, contact_email, contact_phone,
                 relationship, consent_status, consent_updated_at,
                 elderly_authorized_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                elderly_user_id,
                contact_name,
                contact_email,
                contact_phone,
                relationship,
                consent_status,
                consent_timestamp,
                consent_timestamp,
            ),
        )
        return cursor.lastrowid


def get_emergency_contacts(elderly_user_id):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT id, contact_name, contact_email, contact_phone,
                   relationship, consent_status, consent_updated_at,
                   elderly_authorized_at
            FROM emergency_contacts
            WHERE elderly_user_id = ?
            ORDER BY id
            """,
            (elderly_user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def update_emergency_contact_consent(contact_id, elderly_user_id, consent_status):
    consent_timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            UPDATE emergency_contacts
            SET consent_status = ?, consent_updated_at = ?,
                elderly_authorized_at = CASE
                    WHEN ? = 'consented' THEN ? ELSE NULL
                END
            WHERE id = ? AND elderly_user_id = ?
            """,
            (
                consent_status,
                consent_timestamp,
                consent_status,
                consent_timestamp if consent_status == "consented" else None,
                contact_id,
                elderly_user_id,
            ),
        )
        if cursor.rowcount == 1 and consent_status != "consented":
            connection.execute(
                """
                UPDATE notifications
                SET cancelled_at = ?, lease_until = NULL
                WHERE contact_id = ? AND user_id = ? AND status = 'pending'
                  AND cancelled_at IS NULL
                """,
                (
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                    contact_id,
                    elderly_user_id,
                ),
            )
        return cursor.rowcount == 1


def create_assistance_request(user_id, service_type, description, preferred_date):
    with connection_scope() as connection:
        connection.execute(
            """
            INSERT INTO assistance_requests
                (user_id, service_type, description, preferred_date)
            VALUES (?, ?, ?, ?)
            """,
            (user_id, service_type, description, preferred_date),
        )


def get_assistance_requests(user_id):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT id, service_type, description, preferred_date, status, created_at
            FROM assistance_requests
            WHERE user_id = ?
            ORDER BY id DESC
            """,
            (user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def get_linked_caregiver_users(caregiver_user_id):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT u.id, u.name
            FROM caregiver_links AS l
            JOIN users AS u ON u.id = l.elderly_user_id
            WHERE l.caregiver_user_id = ? AND l.status = 'accepted'
              AND u.role = 'elderly'
            ORDER BY u.name COLLATE NOCASE, u.id
            """,
            (caregiver_user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def get_linked_caregiver_requests(caregiver_user_id):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT r.id, r.user_id, u.name AS elderly_name, r.service_type,
                   r.description, r.preferred_date, r.status, r.created_at,
                   r.assigned_caregiver_id
            FROM assistance_requests AS r
            JOIN users AS u ON u.id = r.user_id
            JOIN caregiver_links AS l
              ON l.elderly_user_id = r.user_id
             AND l.caregiver_user_id = ?
             AND l.status = 'accepted'
            WHERE r.status = 'pending' OR r.assigned_caregiver_id = ?
            ORDER BY r.id DESC
            """,
            (caregiver_user_id, caregiver_user_id),
        ).fetchall()
        return [dict(row) for row in rows]


def get_pending_caregiver_invitations(caregiver_user_id):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT l.id, u.name AS elderly_name, u.email AS elderly_email, l.created_at
            FROM caregiver_links AS l
            JOIN users AS u ON u.id = l.elderly_user_id
            WHERE l.caregiver_user_id = ? AND l.status = 'pending'
            ORDER BY l.id DESC
            """,
            (caregiver_user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def get_elderly_caregiver_links(elderly_user_id):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT l.id, c.name AS caregiver_name, c.email AS caregiver_email,
                   l.status, l.created_at
            FROM caregiver_links AS l
            JOIN users AS c ON c.id = l.caregiver_user_id
            WHERE l.elderly_user_id = ?
            ORDER BY l.id DESC
            """,
            (elderly_user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def create_caregiver_invitation(elderly_user_id, caregiver_email):
    with connection_scope() as connection:
        elderly_user = connection.execute(
            "SELECT role FROM users WHERE id = ?", (elderly_user_id,)
        ).fetchone()
        caregiver = connection.execute(
            "SELECT id, role FROM users WHERE email = ?", (caregiver_email,)
        ).fetchone()
        if elderly_user is None or elderly_user["role"] != "elderly":
            raise ValueError("Only elderly users can invite caregivers.")
        if caregiver is None or caregiver["role"] != "caregiver":
            raise ValueError("No caregiver account was found with that email address.")

        existing = connection.execute(
            """
            SELECT id, status
            FROM caregiver_links
            WHERE elderly_user_id = ? AND caregiver_user_id = ?
            """,
            (elderly_user_id, caregiver["id"]),
        ).fetchone()
        if existing is not None:
            if existing["status"] in {"pending", "accepted"}:
                raise ValueError("An invitation or caregiver link already exists.")
            connection.execute(
                """
                UPDATE caregiver_links
                SET status = 'pending', created_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (existing["id"],),
            )
            return existing["id"]

        cursor = connection.execute(
            """
            INSERT INTO caregiver_links (elderly_user_id, caregiver_user_id)
            VALUES (?, ?)
            """,
            (elderly_user_id, caregiver["id"]),
        )
        return cursor.lastrowid


def respond_to_caregiver_invitation(invitation_id, caregiver_user_id, accepted):
    new_status = "accepted" if accepted else "declined"
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            UPDATE caregiver_links
            SET status = ?
            WHERE id = ? AND caregiver_user_id = ? AND status = 'pending'
            """,
            (new_status, invitation_id, caregiver_user_id),
        )
        return cursor.rowcount == 1


def update_assistance_request_status(
    request_id, actor_user_id, actor_role, new_status
):
    with connection_scope() as connection:
        if actor_role == "elderly" and new_status == "cancelled":
            cursor = connection.execute(
                """
                UPDATE assistance_requests
                SET status = 'cancelled'
                WHERE id = ? AND user_id = ? AND status = 'pending'
                """,
                (request_id, actor_user_id),
            )
        elif actor_role == "caregiver" and new_status == "accepted":
            cursor = connection.execute(
                """
                UPDATE assistance_requests
                SET status = 'accepted', assigned_caregiver_id = ?
                WHERE id = ? AND status = 'pending' AND assigned_caregiver_id IS NULL
                  AND EXISTS (
                      SELECT 1 FROM caregiver_links
                      WHERE elderly_user_id = assistance_requests.user_id
                        AND caregiver_user_id = ? AND status = 'accepted'
                  )
                """,
                (actor_user_id, request_id, actor_user_id),
            )
        elif actor_role == "caregiver" and new_status == "cancelled":
            cursor = connection.execute(
                """
                UPDATE assistance_requests
                SET status = 'cancelled'
                WHERE id = ? AND (
                    (status = 'pending' AND assigned_caregiver_id IS NULL)
                    OR (status IN ('accepted', 'in_progress')
                        AND assigned_caregiver_id = ?)
                )
                AND EXISTS (
                    SELECT 1 FROM caregiver_links
                    WHERE elderly_user_id = assistance_requests.user_id
                      AND caregiver_user_id = ? AND status = 'accepted'
                )
                """,
                (request_id, actor_user_id, actor_user_id),
            )
        elif actor_role == "caregiver" and new_status == "in_progress":
            cursor = connection.execute(
                """
                UPDATE assistance_requests
                SET status = 'in_progress'
                WHERE id = ? AND status = 'accepted' AND assigned_caregiver_id = ?
                """,
                (request_id, actor_user_id),
            )
        elif actor_role == "caregiver" and new_status == "completed":
            cursor = connection.execute(
                """
                UPDATE assistance_requests
                SET status = 'completed'
                WHERE id = ? AND status = 'in_progress' AND assigned_caregiver_id = ?
                """,
                (request_id, actor_user_id),
            )
        else:
            return False
        return cursor.rowcount == 1


def create_service_visit(
    user_id, service_type, visit_date, visit_time, instructions=""
):
    with connection_scope() as connection:
        connection.execute(
            """
            INSERT INTO service_visits
                (user_id, service_type, visit_date, visit_time, instructions)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, service_type, visit_date, visit_time, instructions),
        )


def get_upcoming_service_visits(user_id):
    today = date.today().isoformat()
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT v.id, v.service_type, v.visit_date, v.visit_time,
                   v.instructions, v.status, c.name AS caregiver_name
            FROM service_visits AS v
            LEFT JOIN users AS c ON c.id = v.caregiver_id
            WHERE v.user_id = ? AND v.visit_date >= ?
              AND v.status IN ('requested', 'confirmed', 'cancelled')
            ORDER BY visit_date, visit_time
            LIMIT 10
            """,
            (user_id, today),
        ).fetchall()
        return [dict(row) for row in rows]


def get_linked_caregiver_service_visits(caregiver_user_id):
    today = date.today().isoformat()
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT v.id, v.user_id, u.name AS elderly_name, v.service_type,
                   v.visit_date, v.visit_time, v.instructions, v.status,
                   v.caregiver_id, v.created_at
            FROM service_visits AS v
            JOIN users AS u ON u.id = v.user_id
            JOIN caregiver_links AS l
              ON l.elderly_user_id = v.user_id
             AND l.caregiver_user_id = ?
             AND l.status = 'accepted'
            WHERE v.visit_date >= ?
              AND (
                  (v.status = 'requested' AND v.caregiver_id IS NULL)
                  OR (v.status = 'confirmed' AND v.caregiver_id = ?)
              )
            ORDER BY v.visit_date, v.visit_time
            """,
            (caregiver_user_id, today, caregiver_user_id),
        ).fetchall()
        return [dict(row) for row in rows]


def get_linked_caregiver_checkins(caregiver_user_id, checkin_date):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT u.id AS user_id, u.name AS elderly_name,
                   daily.status AS today_status,
                   daily.scheduled_time AS today_scheduled_time,
                   daily.completed_time AS today_completed_time,
                   latest.completed_time AS latest_completed_time
            FROM caregiver_links AS l
            JOIN users AS u ON u.id = l.elderly_user_id
            LEFT JOIN checkins AS daily
              ON daily.id = (
                  SELECT c.id
                  FROM checkins AS c
                  WHERE c.user_id = u.id AND date(c.scheduled_time) = ?
                  ORDER BY c.scheduled_time DESC
                  LIMIT 1
              )
            LEFT JOIN checkins AS latest
              ON latest.id = (
                  SELECT c.id
                  FROM checkins AS c
                  WHERE c.user_id = u.id AND c.status = 'completed'
                    AND c.completed_time IS NOT NULL
                  ORDER BY datetime(c.completed_time) DESC, c.id DESC
                  LIMIT 1
              )
            WHERE l.caregiver_user_id = ? AND l.status = 'accepted'
              AND u.role = 'elderly'
            ORDER BY u.name COLLATE NOCASE, u.id
            """,
            (checkin_date, caregiver_user_id),
        ).fetchall()
        return [dict(row) for row in rows]


def get_linked_caregiver_notifications(caregiver_user_id):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT n.id, n.user_id, u.name AS elderly_name, n.status,
                   n.created_at, n.sent_at, n.acknowledged_at, n.resolved_at,
                   n.cancelled_at
            FROM notifications AS n
            JOIN users AS u ON u.id = n.user_id
            JOIN caregiver_links AS l
              ON l.elderly_user_id = n.user_id
             AND l.caregiver_user_id = ?
             AND l.status = 'accepted'
            WHERE u.role = 'elderly'
            ORDER BY n.created_at DESC, n.id DESC
            """,
            (caregiver_user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def _visit_starts_in_future(visit_date, visit_time):
    start_date = date.fromisoformat(visit_date)
    start_time = datetime.strptime(visit_time.upper(), "%I:%M %p").time()
    return datetime.combine(start_date, start_time) > datetime.now()


def update_service_visit_status(visit_id, actor_user_id, actor_role, new_status):
    with connection_scope() as connection:
        if actor_role == "caregiver" and new_status == "confirmed":
            connection.execute("BEGIN IMMEDIATE")
            visit = connection.execute(
                """
                SELECT visit_date, visit_time
                FROM service_visits
                WHERE id = ? AND status = 'requested' AND caregiver_id IS NULL
                  AND EXISTS (
                      SELECT 1 FROM caregiver_links
                      WHERE elderly_user_id = service_visits.user_id
                        AND caregiver_user_id = ? AND status = 'accepted'
                  )
                """,
                (visit_id, actor_user_id),
            ).fetchone()
            if visit is None or not _visit_starts_in_future(
                visit["visit_date"], visit["visit_time"]
            ):
                return "unavailable"
            conflict = connection.execute(
                """
                SELECT 1
                FROM service_visits
                WHERE caregiver_id = ? AND visit_date = ? AND visit_time = ?
                  AND status IN ('confirmed', 'completed')
                LIMIT 1
                """,
                (actor_user_id, visit["visit_date"], visit["visit_time"]),
            ).fetchone()
            if conflict is not None:
                return "conflict"
            cursor = connection.execute(
                """
                UPDATE service_visits
                SET status = 'confirmed', caregiver_id = ?
                WHERE id = ? AND status = 'requested' AND caregiver_id IS NULL
                """,
                (actor_user_id, visit_id),
            )
            return "updated" if cursor.rowcount == 1 else "unavailable"

        if actor_role == "elderly" and new_status == "cancelled":
            visit = connection.execute(
                """
                SELECT visit_date, visit_time, status
                FROM service_visits
                WHERE id = ? AND user_id = ?
                """,
                (visit_id, actor_user_id),
            ).fetchone()
            if (
                visit is None
                or visit["status"] not in {"requested", "confirmed"}
                or not _visit_starts_in_future(
                    visit["visit_date"], visit["visit_time"]
                )
            ):
                return "unavailable"
            cursor = connection.execute(
                """
                UPDATE service_visits
                SET status = 'cancelled'
                WHERE id = ? AND user_id = ? AND status IN ('requested', 'confirmed')
                """,
                (visit_id, actor_user_id),
            )
            return "updated" if cursor.rowcount == 1 else "unavailable"

        if actor_role == "caregiver" and new_status == "completed":
            cursor = connection.execute(
                """
                UPDATE service_visits
                SET status = 'completed'
                WHERE id = ? AND caregiver_id = ? AND status = 'confirmed'
                  AND EXISTS (
                      SELECT 1 FROM caregiver_links
                      WHERE elderly_user_id = service_visits.user_id
                        AND caregiver_user_id = ? AND status = 'accepted'
                  )
                """,
                (visit_id, actor_user_id, actor_user_id),
            )
            return "updated" if cursor.rowcount == 1 else "unavailable"

        if actor_role == "caregiver" and new_status == "cancelled":
            visit = connection.execute(
                """
                SELECT visit_date, visit_time
                FROM service_visits
                WHERE id = ?
                  AND (
                      (status = 'requested' AND caregiver_id IS NULL)
                      OR (status = 'confirmed' AND caregiver_id = ?)
                  )
                  AND EXISTS (
                      SELECT 1 FROM caregiver_links
                      WHERE elderly_user_id = service_visits.user_id
                        AND caregiver_user_id = ? AND status = 'accepted'
                  )
                """,
                (visit_id, actor_user_id, actor_user_id),
            ).fetchone()
            if visit is None or not _visit_starts_in_future(
                visit["visit_date"], visit["visit_time"]
            ):
                return "unavailable"
            cursor = connection.execute(
                """
                UPDATE service_visits
                SET status = 'cancelled'
                WHERE id = ? AND (
                    (status = 'requested' AND caregiver_id IS NULL)
                    OR (status = 'confirmed' AND caregiver_id = ?)
                )
                """,
                (visit_id, actor_user_id),
            )
            return "updated" if cursor.rowcount == 1 else "unavailable"

        return "unavailable"


def create_checkin(user_id, scheduled_time, grace_period_minutes=30):
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            INSERT INTO checkins (user_id, scheduled_time, grace_period_minutes)
            VALUES (?, ?, ?)
            """,
            (user_id, scheduled_time, grace_period_minutes),
        )
        return cursor.lastrowid


def _local_datetime(value=None):
    if value is None:
        return datetime.now()
    if value.tzinfo is not None:
        return value.astimezone().replace(tzinfo=None)
    return value


def _event_timestamp(value=None):
    if value is None:
        return datetime.now().astimezone().isoformat(timespec="seconds")
    return value.isoformat(timespec="seconds")


def _record_checkin_event(
    connection, user_id, checkin_id, event_type, details="", occurred_at=None
):
    connection.execute(
        """
        INSERT INTO checkin_events
            (user_id, checkin_id, event_type, details, occurred_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, checkin_id, event_type, details, occurred_at or _event_timestamp()),
    )


def get_checkin_schedule(user_id):
    with connection_scope() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO checkin_schedules (user_id) VALUES (?)",
            (user_id,),
        )
        row = connection.execute(
            """
            SELECT daily_time, grace_period_minutes, updated_at
            FROM checkin_schedules
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
        return dict(row)


def update_checkin_schedule(user_id, daily_time, grace_period_minutes):
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            UPDATE checkin_schedules
            SET daily_time = ?, grace_period_minutes = ?, updated_at = CURRENT_TIMESTAMP
            WHERE user_id = ?
            """,
            (daily_time, grace_period_minutes, user_id),
        )
        if cursor.rowcount != 1:
            return False
        today = date.today().isoformat()
        row = connection.execute(
            """
            SELECT id FROM checkins
            WHERE user_id = ? AND date(scheduled_time) = ?
            ORDER BY scheduled_time DESC LIMIT 1
            """,
            (user_id, today),
        ).fetchone()
        _record_checkin_event(
            connection,
            user_id,
            row["id"] if row is not None else None,
            "schedule_updated",
            f"Daily time: {daily_time}; grace period: {grace_period_minutes} minutes.",
        )
        return True


def ensure_today_checkin(user_id, now=None):
    current_time = _local_datetime(now)
    schedule = get_checkin_schedule(user_id)
    scheduled_time = datetime.combine(
        current_time.date(), time.fromisoformat(schedule["daily_time"])
    ).isoformat(timespec="seconds")
    with connection_scope() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT id, user_id, scheduled_time, completed_time, status,
                   grace_period_minutes
            FROM checkins
            WHERE user_id = ? AND date(scheduled_time) = ?
            ORDER BY scheduled_time DESC
            LIMIT 1
            """,
            (user_id, current_time.date().isoformat()),
        ).fetchone()
        if row is None:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO checkins
                    (user_id, scheduled_time, status, grace_period_minutes)
                VALUES (?, ?, 'scheduled', ?)
                """,
                (user_id, scheduled_time, schedule["grace_period_minutes"]),
            )
            if cursor.rowcount == 1:
                _record_checkin_event(
                    connection,
                    user_id,
                    cursor.lastrowid,
                    "scheduled",
                    f"Daily check-in scheduled for {schedule['daily_time']}.",
                    _event_timestamp(now),
                )
            row = connection.execute(
                """
                SELECT id, user_id, scheduled_time, completed_time, status,
                       grace_period_minutes
                FROM checkins
                WHERE user_id = ? AND date(scheduled_time) = ?
                ORDER BY scheduled_time DESC
                LIMIT 1
                """,
                (user_id, current_time.date().isoformat()),
            ).fetchone()
        return dict(row)


def get_today_checkin(user_id, now=None):
    current_date = _local_datetime(now).date().isoformat()
    with connection_scope() as connection:
        row = connection.execute(
            """
            SELECT id, user_id, scheduled_time, completed_time, status,
                   grace_period_minutes
            FROM checkins
            WHERE user_id = ? AND date(scheduled_time) = ?
            ORDER BY scheduled_time DESC
            LIMIT 1
            """,
            (user_id, current_date),
        ).fetchone()
        return dict(row) if row is not None else None


def process_due_checkins(user_id, now=None):
    current_time = _local_datetime(now)
    event_time = _event_timestamp(now)
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT id, scheduled_time, grace_period_minutes
            FROM checkins
            WHERE user_id = ? AND status = 'scheduled'
            ORDER BY scheduled_time
            """,
            (user_id,),
        ).fetchall()
        contacts = connection.execute(
            """
            SELECT id
            FROM emergency_contacts
            WHERE elderly_user_id = ? AND consent_status = 'consented'
              AND contact_email IS NOT NULL AND contact_email != ''
              AND elderly_authorized_at IS NOT NULL
            """,
            (user_id,),
        ).fetchall()
        overdue_count = 0
        for row in rows:
            scheduled_time = datetime.fromisoformat(row["scheduled_time"])
            if scheduled_time.tzinfo is not None:
                scheduled_time = scheduled_time.astimezone().replace(tzinfo=None)
            deadline = scheduled_time + timedelta(
                minutes=row["grace_period_minutes"]
            )
            if deadline > current_time:
                continue
            cursor = connection.execute(
                """
                UPDATE checkins
                SET status = 'missed'
                WHERE id = ? AND user_id = ? AND status = 'scheduled'
                """,
                (row["id"], user_id),
            )
            if cursor.rowcount != 1:
                continue
            overdue_count += 1
            _record_checkin_event(
                connection,
                user_id,
                row["id"],
                "overdue",
                "The grace period ended without a completed check-in.",
                event_time,
            )
            for contact in contacts:
                connection.execute(
                    """
                    INSERT INTO notifications (user_id, contact_id, checkin_id, message)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT (checkin_id, contact_id) DO NOTHING
                    """,
                    (
                        user_id,
                        contact["id"],
                        row["id"],
                        CHECKIN_NOTIFICATION_MESSAGE,
                    ),
                )
        return overdue_count


def complete_daily_checkin(user_id, now=None):
    current_time = _local_datetime(now)
    completed_time = _event_timestamp(now)
    with connection_scope() as connection:
        row = connection.execute(
            """
            SELECT id, status
            FROM checkins
            WHERE user_id = ? AND date(scheduled_time) = ?
            ORDER BY scheduled_time DESC
            LIMIT 1
            """,
            (user_id, current_time.date().isoformat()),
        ).fetchone()
        if row is None:
            return "unavailable"
        if row["status"] == "completed":
            return "already_completed"
        if row["status"] not in {"scheduled", "missed"}:
            return "unavailable"
        was_overdue = row["status"] == "missed"
        cursor = connection.execute(
            """
            UPDATE checkins
            SET completed_time = ?, status = 'completed'
            WHERE id = ? AND user_id = ?
              AND status IN ('scheduled', 'missed')
              AND completed_time IS NULL
            """,
            (completed_time, row["id"], user_id),
        )
        if cursor.rowcount != 1:
            return "already_completed"
        _record_checkin_event(
            connection,
            user_id,
            row["id"],
            "late_completed" if was_overdue else "completed",
            (
                "The user checked in after the grace period."
                if was_overdue
                else "The user completed the daily check-in."
            ),
            completed_time,
        )
        if was_overdue:
            resolved = connection.execute(
                """
                UPDATE notifications
                SET resolved_at = ?, lease_until = NULL
                WHERE user_id = ? AND checkin_id = ? AND resolved_at IS NULL
                """,
                (completed_time, user_id, row["id"]),
            )
            if resolved.rowcount:
                _record_checkin_event(
                    connection,
                    user_id,
                    row["id"],
                    "false_alarm_resolved",
                    "The late check-in was recorded and its alert was acknowledged.",
                    completed_time,
                )
            return "late"
        return "completed"


def get_next_checkin_time(user_id, now=None):
    current_time = _local_datetime(now)
    today_checkin = get_today_checkin(user_id, current_time)
    if today_checkin is not None and today_checkin["status"] == "scheduled":
        scheduled_time = datetime.fromisoformat(today_checkin["scheduled_time"])
        if scheduled_time.tzinfo is not None:
            scheduled_time = scheduled_time.astimezone().replace(tzinfo=None)
        if scheduled_time > current_time:
            return scheduled_time
    schedule = get_checkin_schedule(user_id)
    tomorrow = current_time.date() + timedelta(days=1)
    return datetime.combine(tomorrow, time.fromisoformat(schedule["daily_time"]))


def get_latest_checkin_time(user_id):
    with connection_scope() as connection:
        row = connection.execute(
            """
            SELECT completed_time
            FROM checkins
            WHERE user_id = ? AND completed_time IS NOT NULL
            ORDER BY datetime(completed_time) DESC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        return row["completed_time"] if row is not None else None


def get_checkin_events(user_id, limit=8):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT event_type, details, occurred_at
            FROM checkin_events
            WHERE user_id = ?
            ORDER BY occurred_at DESC, id DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def complete_checkin(checkin_id, user_id, completed_time=None):
    if completed_time is None:
        completed_time = datetime.now().astimezone().isoformat(timespec="seconds")
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            UPDATE checkins
            SET completed_time = ?, status = 'completed'
            WHERE id = ? AND user_id = ?
              AND status IN ('scheduled', 'missed')
              AND completed_time IS NULL
            """,
            (completed_time, checkin_id, user_id),
        )
        return cursor.rowcount == 1


def get_checkins(user_id):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT id, scheduled_time, completed_time, status, grace_period_minutes
            FROM checkins
            WHERE user_id = ?
            ORDER BY scheduled_time DESC
            """,
            (user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def record_daily_checkin(user_id, checkin_date):
    scheduled_time = f"{checkin_date}T00:00:00"
    completed_time = datetime.now().astimezone().isoformat(timespec="seconds")
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO checkins
                (user_id, scheduled_time, completed_time, status, grace_period_minutes)
            VALUES (?, ?, ?, 'completed', 30)
            """,
            (user_id, scheduled_time, completed_time),
        )
        if cursor.rowcount == 1:
            return True

        row = connection.execute(
            """
            SELECT id, completed_time
            FROM checkins
            WHERE user_id = ? AND scheduled_time = ?
            """,
            (user_id, scheduled_time),
        ).fetchone()
        if row["completed_time"] is not None:
            return False

        connection.execute(
            """
            UPDATE checkins
            SET completed_time = ?, status = 'completed'
            WHERE id = ?
            """,
            (completed_time, row["id"]),
        )
        return True


def has_checked_in_today(user_id):
    today = date.today().isoformat()
    with connection_scope() as connection:
        row = connection.execute(
            """
            SELECT 1
            FROM checkins
            WHERE user_id = ? AND date(scheduled_time) = ? AND status = 'completed'
            """,
            (user_id, today),
        ).fetchone()
        return row is not None


def create_notification(user_id, contact_id, message, checkin_id=None):
    with connection_scope() as connection:
        contact = connection.execute(
            """
            SELECT 1
            FROM emergency_contacts
            WHERE id = ? AND elderly_user_id = ? AND consent_status = 'consented'
              AND contact_email IS NOT NULL AND contact_email != ''
              AND elderly_authorized_at IS NOT NULL
            """,
            (contact_id, user_id),
        ).fetchone()
        if contact is None:
            raise ValueError(
                "The contact must belong to this user and have explicit email "
                "authorization."
            )

        cursor = connection.execute(
            """
            INSERT INTO notifications (user_id, contact_id, checkin_id, message)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (checkin_id, contact_id) DO NOTHING
            """,
            (user_id, contact_id, checkin_id, message),
        )
        return cursor.rowcount == 1


def get_notifications(user_id):
    with connection_scope() as connection:
        rows = connection.execute(
            """
            SELECT n.id, n.contact_id, n.checkin_id, n.message, n.status,
                   n.created_at, n.sent_at, n.acknowledged_at, n.resolved_at,
                   n.cancelled_at, n.attempt_count, c.contact_name, c.contact_email
            FROM notifications AS n
            JOIN emergency_contacts AS c
              ON c.id = n.contact_id AND c.elderly_user_id = n.user_id
            WHERE n.user_id = ?
            ORDER BY n.created_at DESC, n.id DESC
            """,
            (user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def get_elderly_user_ids():
    with connection_scope() as connection:
        rows = connection.execute(
            "SELECT id FROM users WHERE role = 'elderly' ORDER BY id"
        ).fetchall()
        return [row["id"] for row in rows]


def notification_is_sendable(notification_id):
    with connection_scope() as connection:
        row = connection.execute(
            """
            SELECT 1
            FROM notifications AS n
            JOIN emergency_contacts AS c
              ON c.id = n.contact_id AND c.elderly_user_id = n.user_id
            WHERE n.id = ? AND n.status = 'pending'
              AND n.resolved_at IS NULL AND n.cancelled_at IS NULL
              AND c.consent_status = 'consented'
              AND c.elderly_authorized_at IS NOT NULL
              AND c.contact_email IS NOT NULL AND c.contact_email != ''
            """,
            (notification_id,),
        ).fetchone()
        return row is not None


def claim_pending_notifications(now=None, lease_seconds=180, limit=50):
    current_time = _local_datetime(now)
    current_stamp = _event_timestamp(current_time)
    lease_until = _event_timestamp(current_time + timedelta(seconds=lease_seconds))
    with connection_scope() as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            """
            SELECT n.id
            FROM notifications AS n
            JOIN emergency_contacts AS c
              ON c.id = n.contact_id AND c.elderly_user_id = n.user_id
            WHERE n.status = 'pending'
              AND n.resolved_at IS NULL
              AND n.cancelled_at IS NULL
              AND c.consent_status = 'consented'
              AND c.elderly_authorized_at IS NOT NULL
              AND c.contact_email IS NOT NULL AND c.contact_email != ''
              AND n.attempt_count < 5
              AND (n.next_attempt_at IS NULL OR n.next_attempt_at <= ?)
              AND (n.lease_until IS NULL OR n.lease_until <= ?)
            ORDER BY n.created_at, n.id
            LIMIT ?
            """,
            (current_stamp, current_stamp, limit),
        ).fetchall()
        notification_ids = [row["id"] for row in rows]
        for notification_id in notification_ids:
            connection.execute(
                """
                UPDATE notifications
                SET lease_until = ?
                WHERE id = ? AND status = 'pending'
                  AND resolved_at IS NULL AND cancelled_at IS NULL
                  AND (lease_until IS NULL OR lease_until <= ?)
                """,
                (lease_until, notification_id, current_stamp),
            )
        if not notification_ids:
            return []
        placeholders = ",".join("?" for _ in notification_ids)
        claimed = connection.execute(
            f"""
            SELECT n.id, n.user_id, n.contact_id, n.checkin_id, n.message,
                   n.attempt_count, c.contact_name, c.contact_email
            FROM notifications AS n
            JOIN emergency_contacts AS c
              ON c.id = n.contact_id AND c.elderly_user_id = n.user_id
            WHERE n.id IN ({placeholders})
              AND n.lease_until = ?
              AND n.status = 'pending'
              AND n.resolved_at IS NULL AND n.cancelled_at IS NULL
              AND c.consent_status = 'consented'
            ORDER BY n.created_at, n.id
            """,
            (*notification_ids, lease_until),
        ).fetchall()
        return [dict(row) for row in claimed]


def mark_notification_sent(notification_id, now=None):
    sent_at = _event_timestamp(now)
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            UPDATE notifications
            SET status = 'sent', sent_at = ?, last_attempt_at = ?,
                attempt_count = attempt_count + 1, next_attempt_at = NULL,
                lease_until = NULL
            WHERE id = ? AND status = 'pending'
              AND resolved_at IS NULL AND cancelled_at IS NULL
            """,
            (sent_at, sent_at, notification_id),
        )
        return cursor.rowcount == 1


def record_notification_failure(
    notification_id, now=None, retry_after_seconds=60, max_attempts=5
):
    failed_at = _event_timestamp(now)
    current_time = _local_datetime(now)
    next_attempt = _event_timestamp(
        current_time + timedelta(seconds=retry_after_seconds)
    )
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            UPDATE notifications
            SET attempt_count = attempt_count + 1,
                last_attempt_at = ?,
                next_attempt_at = CASE
                    WHEN attempt_count + 1 >= ? THEN NULL ELSE ?
                END,
                status = CASE
                    WHEN attempt_count + 1 >= ? THEN 'failed' ELSE 'pending'
                END,
                lease_until = NULL
            WHERE id = ? AND status = 'pending'
              AND resolved_at IS NULL AND cancelled_at IS NULL
            """,
            (
                failed_at,
                max_attempts,
                next_attempt,
                max_attempts,
                notification_id,
            ),
        )
        return cursor.rowcount == 1


def get_notification_for_acknowledgement(notification_id, contact_id):
    with connection_scope() as connection:
        row = connection.execute(
            """
            SELECT n.id, n.user_id, n.contact_id, n.status, n.created_at,
                   n.sent_at, n.acknowledged_at, n.resolved_at,
                   c.contact_name, c.contact_email
            FROM notifications AS n
            JOIN emergency_contacts AS c
              ON c.id = n.contact_id AND c.elderly_user_id = n.user_id
            WHERE n.id = ? AND n.contact_id = ?
            """,
            (notification_id, contact_id),
        ).fetchone()
        return dict(row) if row is not None else None


def acknowledge_notification(notification_id, contact_id, now=None):
    acknowledged_at = _event_timestamp(now)
    with connection_scope() as connection:
        cursor = connection.execute(
            """
            UPDATE notifications
            SET acknowledged_at = ?
            WHERE id = ? AND contact_id = ? AND status = 'sent'
              AND acknowledged_at IS NULL
            """,
            (acknowledged_at, notification_id, contact_id),
        )
        return cursor.rowcount == 1
