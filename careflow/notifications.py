from __future__ import annotations

import json
import smtplib
import sqlite3
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from .calendar import CalendarService
from .config import Config
from .db import connect, now_iso


class EmailService:
    def __init__(self, config: Config):
        self.config = config
        self.outbox_path = config.data_dir / "logs" / "email_outbox.jsonl"
        self.outbox_path.parent.mkdir(parents=True, exist_ok=True)

    def send(self, to_email: str, subject: str, body: str) -> str:
        if self.config.smtp_host:
            message = EmailMessage()
            message["From"] = self.config.smtp_from
            message["To"] = to_email
            message["Subject"] = subject
            message.set_content(body)
            with smtplib.SMTP(self.config.smtp_host, self.config.smtp_port, timeout=20) as server:
                if self.config.smtp_tls:
                    server.starttls()
                if self.config.smtp_user:
                    server.login(self.config.smtp_user, self.config.smtp_password)
                server.send_message(message)
            return "smtp"

        entry = {
            "to": to_email,
            "subject": subject,
            "body": body,
            "created_at": now_iso(),
            "mode": "mock",
        }
        with self.outbox_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
        return "mock"


def enqueue_job(
    connection: sqlite3.Connection,
    *,
    job_type: str,
    channel: str,
    payload: dict,
    recipient_user_id: int | None = None,
    appointment_id: int | None = None,
    run_at: str | None = None,
    max_attempts: int = 5,
) -> int:
    created_at = now_iso()
    cursor = connection.execute(
        """
        INSERT INTO notification_jobs (
            type, channel, recipient_user_id, appointment_id, payload_json,
            status, attempts, max_attempts, run_at, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?)
        """,
        (
            job_type,
            channel,
            recipient_user_id,
            appointment_id,
            json.dumps(payload),
            max_attempts,
            run_at or created_at,
            created_at,
            created_at,
        ),
    )
    return int(cursor.lastrowid)


class NotificationWorker:
    def __init__(self, config: Config):
        self.config = config
        self.email_service = EmailService(config)
        self.calendar_service = CalendarService(config)

    def process_due_jobs(self, limit: int = 25) -> int:
        processed = 0
        with connect(self.config) as connection:
            jobs = connection.execute(
                """
                SELECT * FROM notification_jobs
                WHERE status = 'pending' AND run_at <= ?
                ORDER BY run_at ASC, id ASC
                LIMIT ?
                """,
                (now_iso(), limit),
            ).fetchall()

            for job in jobs:
                processed += 1
                self._process_one(connection, job)
        return processed

    def _process_one(self, connection: sqlite3.Connection, job: sqlite3.Row) -> None:
        payload = json.loads(job["payload_json"])
        try:
            result = self._dispatch(connection, job, payload)
        except Exception as exc:
            attempts = job["attempts"] + 1
            if attempts >= job["max_attempts"]:
                connection.execute(
                    """
                    UPDATE notification_jobs
                    SET status = 'failed', attempts = ?, last_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (attempts, str(exc), now_iso(), job["id"]),
                )
            else:
                delay = min(60 * (2 ** attempts), 3600)
                run_at = (
                    datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=delay)
                ).replace(microsecond=0)
                connection.execute(
                    """
                    UPDATE notification_jobs
                    SET attempts = ?, last_error = ?, run_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (attempts, str(exc), run_at.isoformat() + "Z", now_iso(), job["id"]),
                )
            return

        connection.execute(
            """
            UPDATE notification_jobs
            SET status = 'sent', attempts = attempts + 1, last_error = ?, updated_at = ?
            WHERE id = ?
            """,
            (str(result), now_iso(), job["id"]),
        )

    def _dispatch(self, connection: sqlite3.Connection, job: sqlite3.Row, payload: dict) -> str:
        if job["channel"] in {"email", "medication"}:
            return self.email_service.send(
                payload["to"],
                payload.get("subject", "CareFlow notification"),
                payload.get("body", ""),
            )

        if job["channel"] == "calendar":
            action = payload.get("action", "create")
            if action == "delete":
                event_id = self.calendar_service.delete_event(payload)
            elif action == "update":
                event_id = self.calendar_service.update_event(payload)
            else:
                event_id = self.calendar_service.create_event(payload)

            appointment_id = payload.get("appointment_id")
            audience = payload.get("audience")
            if appointment_id and audience in {"patient", "doctor"} and action != "delete":
                column = "calendar_patient_event_id" if audience == "patient" else "calendar_doctor_event_id"
                connection.execute(
                    f"UPDATE appointments SET {column} = ?, updated_at = ? WHERE id = ?",
                    (event_id, now_iso(), appointment_id),
                )
            return event_id

        raise RuntimeError(f"Unsupported channel {job['channel']}")


def booking_email_payload(
    *,
    to_email: str,
    patient_name: str,
    doctor_name: str,
    slot_start: str,
    status: str,
    summary: str = "",
) -> dict:
    subject = f"CareFlow appointment {status}: {slot_start}"
    body = (
        f"Hello,\n\nYour appointment status is {status}.\n"
        f"Patient: {patient_name}\nDoctor: {doctor_name}\nTime: {slot_start}\n\n"
    )
    if summary:
        body += f"Pre-visit summary:\n{summary}\n\n"
    body += "This message was generated by CareFlow Clinic."
    return {"to": to_email, "subject": subject, "body": body}
