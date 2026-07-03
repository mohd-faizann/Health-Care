from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from .auth import hash_password
from .config import Config


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + "Z"


class ManagedConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        result = super().__exit__(exc_type, exc_value, traceback)
        self.close()
        return result


def connect(config: Config) -> sqlite3.Connection:
    config.data_dir.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(
        config.database_path,
        timeout=30,
        isolation_level=None,
        factory=ManagedConnection,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
    except Exception:
        connection.rollback()
        raise
    else:
        connection.commit()


def init_db(config: Config) -> None:
    config.data_dir.mkdir(parents=True, exist_ok=True)
    (config.data_dir / "calendar_exports").mkdir(parents=True, exist_ok=True)
    (config.data_dir / "logs").mkdir(parents=True, exist_ok=True)
    with connect(config) as connection:
        for statement in SCHEMA:
            connection.execute(statement)
        seed_database(connection)


def seed_database(connection: sqlite3.Connection) -> None:
    existing = connection.execute("SELECT COUNT(*) AS count FROM users").fetchone()["count"]
    if existing:
        return

    created_at = now_iso()
    users = [
        ("Aarav Admin", "admin@careflow.local", "admin", "Admin@123"),
        ("Dr. Meera Sharma", "meera@careflow.local", "doctor", "Doctor@123"),
        ("Dr. Rohan Iyer", "rohan@careflow.local", "doctor", "Doctor@123"),
        ("Nisha Patient", "patient@careflow.local", "patient", "Patient@123"),
    ]
    ids: dict[str, int] = {}
    for name, email, role, password in users:
        cursor = connection.execute(
            """
            INSERT INTO users (name, email, password_hash, role, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (name, email, hash_password(password), role, created_at),
        )
        ids[email] = int(cursor.lastrowid)

    doctor_rows = [
        (
            ids["meera@careflow.local"],
            "Cardiology",
            "Heart health, hypertension, preventive care",
            [0, 1, 2, 3, 4],
            "09:00",
            "17:00",
            30,
            "Asia/Kolkata",
        ),
        (
            ids["rohan@careflow.local"],
            "General Medicine",
            "Primary care, fever, infections, chronic follow-up",
            [0, 1, 2, 3, 4, 5],
            "10:00",
            "18:00",
            20,
            "Asia/Kolkata",
        ),
    ]
    for row in doctor_rows:
        connection.execute(
            """
            INSERT INTO doctors (
                user_id, specialisation, bio, working_days, work_start, work_end,
                slot_duration_minutes, timezone, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*row[:3], json.dumps(row[3]), *row[4:], created_at, created_at),
        )

    connection.execute(
        """
        INSERT INTO audit_log (actor_user_id, action, entity_type, entity_id, details_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            ids["admin@careflow.local"],
            "seeded_demo_data",
            "system",
            "bootstrap",
            json.dumps({"message": "Demo accounts created"}),
            created_at,
        ),
    )


SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('patient', 'doctor', 'admin')),
        created_at TEXT NOT NULL,
        last_login_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        token_hash TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS doctors (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
        specialisation TEXT NOT NULL,
        bio TEXT NOT NULL DEFAULT '',
        working_days TEXT NOT NULL DEFAULT '[0,1,2,3,4]',
        work_start TEXT NOT NULL DEFAULT '09:00',
        work_end TEXT NOT NULL DEFAULT '17:00',
        slot_duration_minutes INTEGER NOT NULL DEFAULT 30,
        timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS doctor_leaves (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        doctor_id INTEGER NOT NULL REFERENCES doctors(id) ON DELETE CASCADE,
        leave_date TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        UNIQUE (doctor_id, leave_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS appointment_holds (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        token TEXT NOT NULL UNIQUE,
        patient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        doctor_id INTEGER NOT NULL REFERENCES doctors(id) ON DELETE CASCADE,
        slot_start TEXT NOT NULL,
        slot_end TEXT NOT NULL,
        symptoms TEXT NOT NULL,
        pre_visit_summary TEXT NOT NULL,
        urgency TEXT NOT NULL DEFAULT 'Medium',
        status TEXT NOT NULL CHECK(status IN ('held', 'confirmed', 'expired', 'cancelled')),
        expires_at TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_active_hold_slot
    ON appointment_holds (doctor_id, slot_start)
    WHERE status = 'held'
    """,
    """
    CREATE TABLE IF NOT EXISTS appointments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        doctor_id INTEGER NOT NULL REFERENCES doctors(id) ON DELETE CASCADE,
        slot_start TEXT NOT NULL,
        slot_end TEXT NOT NULL,
        symptoms TEXT NOT NULL,
        pre_visit_summary TEXT NOT NULL,
        pre_visit_urgency TEXT NOT NULL DEFAULT 'Medium',
        post_visit_notes TEXT NOT NULL DEFAULT '',
        prescription TEXT NOT NULL DEFAULT '',
        post_visit_summary TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL CHECK(status IN ('booked', 'completed', 'cancelled', 'needs_reschedule')),
        cancellation_reason TEXT NOT NULL DEFAULT '',
        calendar_patient_event_id TEXT NOT NULL DEFAULT '',
        calendar_doctor_event_id TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_active_appointment_slot
    ON appointments (doctor_id, slot_start)
    WHERE status IN ('booked', 'completed')
    """,
    """
    CREATE TABLE IF NOT EXISTS medications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        appointment_id INTEGER NOT NULL REFERENCES appointments(id) ON DELETE CASCADE,
        patient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        dosage TEXT NOT NULL,
        frequency_per_day INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        duration_days INTEGER NOT NULL,
        instructions TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS notification_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        type TEXT NOT NULL,
        channel TEXT NOT NULL CHECK(channel IN ('email', 'calendar', 'medication')),
        recipient_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        appointment_id INTEGER REFERENCES appointments(id) ON DELETE CASCADE,
        payload_json TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending', 'sent', 'failed')),
        attempts INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 5,
        run_at TEXT NOT NULL,
        last_error TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_notification_due
    ON notification_jobs (status, run_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        action TEXT NOT NULL,
        entity_type TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        details_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    )
    """,
]
