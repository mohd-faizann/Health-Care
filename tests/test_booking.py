from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from careflow.booking import AppError, add_doctor_leave, confirm_hold, create_hold
from careflow.config import Config
from careflow.db import connect, init_db
from careflow.llm import LLMClient


def test_config(path: Path) -> Config:
    return Config(
        app_name="CareFlow Test",
        host="127.0.0.1",
        port=0,
        data_dir=path,
        database_path=path / "test.db",
        worker_enabled=False,
        hold_minutes=5,
        llm_api_url="",
        llm_api_key="",
        llm_model="test-model",
        smtp_host="",
        smtp_port=587,
        smtp_user="",
        smtp_password="",
        smtp_from="test@example.com",
        smtp_tls=True,
        calendar_mode="mock",
        google_client_id="",
        google_client_secret="",
        google_refresh_token="",
    )


def next_weekday(allowed: set[int]) -> date:
    cursor = date.today() + timedelta(days=1)
    while cursor.weekday() not in allowed:
        cursor += timedelta(days=1)
    return cursor


class BookingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.config = test_config(Path(self.tmp.name))
        init_db(self.config)
        self.llm = LLMClient(self.config)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def ids(self) -> tuple[int, int, str]:
        with connect(self.config) as connection:
            patient_id = connection.execute(
                "SELECT id FROM users WHERE email = 'patient@careflow.local'"
            ).fetchone()["id"]
            doctor = connection.execute(
                "SELECT id FROM doctors ORDER BY id LIMIT 1"
            ).fetchone()
        day = next_weekday({0, 1, 2, 3, 4})
        return patient_id, doctor["id"], f"{day.isoformat()}T09:00:00"

    def test_hold_blocks_same_slot(self) -> None:
        patient_id, doctor_id, slot_start = self.ids()
        with connect(self.config) as connection:
            first = create_hold(
                connection,
                patient_id=patient_id,
                doctor_id=doctor_id,
                slot_start_text=slot_start,
                symptoms="Chest pain and shortness of breath since morning",
                hold_minutes=5,
                llm_client=self.llm,
            )
            self.assertEqual(first["urgency"], "High")
            with self.assertRaises(AppError):
                create_hold(
                    connection,
                    patient_id=patient_id,
                    doctor_id=doctor_id,
                    slot_start_text=slot_start,
                    symptoms="Fever and sore throat for two days",
                    hold_minutes=5,
                    llm_client=self.llm,
                )

    def test_confirm_hold_creates_appointment_and_jobs(self) -> None:
        patient_id, doctor_id, slot_start = self.ids()
        with connect(self.config) as connection:
            hold = create_hold(
                connection,
                patient_id=patient_id,
                doctor_id=doctor_id,
                slot_start_text=slot_start,
                symptoms="Fever with dizziness and cough for two days",
                hold_minutes=5,
                llm_client=self.llm,
            )
            appointment = confirm_hold(connection, patient_id=patient_id, hold_id=hold["id"])
            self.assertEqual(appointment["status"], "booked")
            job_count = connection.execute(
                "SELECT COUNT(*) AS count FROM notification_jobs WHERE appointment_id = ?",
                (appointment["id"],),
            ).fetchone()["count"]
            self.assertGreaterEqual(job_count, 4)

    def test_leave_marks_existing_booking_for_reschedule(self) -> None:
        patient_id, doctor_id, slot_start = self.ids()
        leave_day = slot_start[:10]
        with connect(self.config) as connection:
            hold = create_hold(
                connection,
                patient_id=patient_id,
                doctor_id=doctor_id,
                slot_start_text=slot_start,
                symptoms="Palpitation and dizziness after climbing stairs",
                hold_minutes=5,
                llm_client=self.llm,
            )
            appointment = confirm_hold(connection, patient_id=patient_id, hold_id=hold["id"])
            result = add_doctor_leave(
                connection,
                actor_id=1,
                doctor_id=doctor_id,
                leave_date=leave_day,
                reason="Conference",
            )
            self.assertEqual(result["affected_appointments"], 1)
            status = connection.execute(
                "SELECT status FROM appointments WHERE id = ?",
                (appointment["id"],),
            ).fetchone()["status"]
            self.assertEqual(status, "needs_reschedule")


if __name__ == "__main__":
    unittest.main()

