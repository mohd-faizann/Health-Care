from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import date, datetime, time, timedelta, timezone

from .db import now_iso, transaction
from .llm import LLMClient
from .notifications import booking_email_payload, enqueue_job


class AppError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "bad_request"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def iso_now_datetime() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)


def parse_slot(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", ""))
    except ValueError as exc:
        raise AppError("Invalid slot time", 400, "invalid_slot") from exc


def parse_day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise AppError("Invalid date", 400, "invalid_date") from exc


def cleanup_expired_holds(connection: sqlite3.Connection) -> None:
    connection.execute(
        "UPDATE appointment_holds SET status = 'expired' WHERE status = 'held' AND expires_at <= ?",
        (now_iso(),),
    )


def doctor_by_id(connection: sqlite3.Connection, doctor_id: int) -> sqlite3.Row:
    doctor = connection.execute(
        """
        SELECT doctors.*, users.name AS doctor_name, users.email AS doctor_email
        FROM doctors
        JOIN users ON users.id = doctors.user_id
        WHERE doctors.id = ?
        """,
        (doctor_id,),
    ).fetchone()
    if not doctor:
        raise AppError("Doctor not found", 404, "doctor_not_found")
    return doctor


def slot_end_for_doctor(doctor: sqlite3.Row, slot_start: datetime) -> datetime:
    return slot_start + timedelta(minutes=int(doctor["slot_duration_minutes"]))


def validate_slot(connection: sqlite3.Connection, doctor: sqlite3.Row, slot_start: datetime) -> datetime:
    day = slot_start.date()
    working_days = set(json.loads(doctor["working_days"]))
    if slot_start.weekday() not in working_days:
        raise AppError("Doctor is not available on this day", 409, "outside_working_days")

    leave = connection.execute(
        "SELECT id FROM doctor_leaves WHERE doctor_id = ? AND leave_date = ?",
        (doctor["id"], day.isoformat()),
    ).fetchone()
    if leave:
        raise AppError("Doctor is on leave for this date", 409, "doctor_on_leave")

    start_time = time.fromisoformat(doctor["work_start"])
    end_time = time.fromisoformat(doctor["work_end"])
    slot_end = slot_end_for_doctor(doctor, slot_start)
    if slot_start.time() < start_time or slot_end.time() > end_time:
        raise AppError("Slot is outside working hours", 409, "outside_working_hours")

    minutes_from_start = (
        datetime.combine(day, slot_start.time()) - datetime.combine(day, start_time)
    ).total_seconds() / 60
    if minutes_from_start % int(doctor["slot_duration_minutes"]) != 0:
        raise AppError("Slot does not match doctor slot duration", 409, "invalid_slot_step")

    return slot_end


def has_active_conflict(
    connection: sqlite3.Connection,
    doctor_id: int,
    slot_start: str,
    *,
    exclude_hold_id: int | None = None,
    exclude_appointment_id: int | None = None,
) -> bool:
    booked = connection.execute(
        """
        SELECT id FROM appointments
        WHERE doctor_id = ?
          AND slot_start = ?
          AND status IN ('booked', 'completed')
          AND (? IS NULL OR id <> ?)
        """,
        (doctor_id, slot_start, exclude_appointment_id, exclude_appointment_id),
    ).fetchone()
    if booked:
        return True
    held = connection.execute(
        """
        SELECT id FROM appointment_holds
        WHERE doctor_id = ?
          AND slot_start = ?
          AND status = 'held'
          AND expires_at > ?
          AND (? IS NULL OR id <> ?)
        """,
        (doctor_id, slot_start, now_iso(), exclude_hold_id, exclude_hold_id),
    ).fetchone()
    return bool(held)


def generate_slots(connection: sqlite3.Connection, doctor_id: int, day_text: str) -> list[dict]:
    day = parse_day(day_text)
    cleanup_expired_holds(connection)
    doctor = doctor_by_id(connection, doctor_id)
    working_days = set(json.loads(doctor["working_days"]))
    if day.weekday() not in working_days:
        return []
    if connection.execute(
        "SELECT id FROM doctor_leaves WHERE doctor_id = ? AND leave_date = ?",
        (doctor_id, day.isoformat()),
    ).fetchone():
        return []

    start_dt = datetime.combine(day, time.fromisoformat(doctor["work_start"]))
    end_dt = datetime.combine(day, time.fromisoformat(doctor["work_end"]))
    step = timedelta(minutes=int(doctor["slot_duration_minutes"]))
    slots: list[dict] = []
    cursor = start_dt
    active_bookings = {
        row["slot_start"]: row["status"]
        for row in connection.execute(
            """
            SELECT slot_start, status FROM appointments
            WHERE doctor_id = ? AND date(slot_start) = ? AND status IN ('booked', 'completed')
            """,
            (doctor_id, day.isoformat()),
        )
    }
    active_holds = {
        row["slot_start"]
        for row in connection.execute(
            """
            SELECT slot_start FROM appointment_holds
            WHERE doctor_id = ? AND date(slot_start) = ? AND status = 'held' AND expires_at > ?
            """,
            (doctor_id, day.isoformat(), now_iso()),
        )
    }
    while cursor + step <= end_dt:
        start = cursor.isoformat()
        status = "available"
        if start in active_bookings:
            status = "booked"
        elif start in active_holds:
            status = "held"
        slots.append(
            {
                "start": start,
                "end": (cursor + step).isoformat(),
                "status": status,
                "duration_minutes": int(doctor["slot_duration_minutes"]),
            }
        )
        cursor += step
    return slots


def create_hold(
    connection: sqlite3.Connection,
    *,
    patient_id: int,
    doctor_id: int,
    slot_start_text: str,
    symptoms: str,
    hold_minutes: int,
    llm_client: LLMClient,
) -> dict:
    if len(symptoms.strip()) < 10:
        raise AppError("Please add at least 10 characters of symptoms", 400, "symptoms_required")

    slot_start = parse_slot(slot_start_text)
    with transaction(connection):
        cleanup_expired_holds(connection)
        doctor = doctor_by_id(connection, doctor_id)
        slot_end = validate_slot(connection, doctor, slot_start)
        normalized_start = slot_start.isoformat()
        if has_active_conflict(connection, doctor_id, normalized_start):
            raise AppError("This slot has just been taken. Please pick another slot.", 409, "slot_conflict")

        llm_result = llm_client.pre_visit_summary(symptoms)
        created_at = now_iso()
        expires_at = (iso_now_datetime() + timedelta(minutes=hold_minutes)).isoformat() + "Z"
        token = secrets.token_urlsafe(24)
        try:
            cursor = connection.execute(
                """
                INSERT INTO appointment_holds (
                    token, patient_id, doctor_id, slot_start, slot_end, symptoms,
                    pre_visit_summary, urgency, status, expires_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'held', ?, ?)
                """,
                (
                    token,
                    patient_id,
                    doctor_id,
                    normalized_start,
                    slot_end.isoformat(),
                    symptoms.strip(),
                    llm_result.summary,
                    llm_result.urgency,
                    expires_at,
                    created_at,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("This slot is currently held by another patient", 409, "slot_conflict") from exc

        hold_id = int(cursor.lastrowid)
        audit(
            connection,
            patient_id,
            "created_slot_hold",
            "appointment_hold",
            str(hold_id),
            {"doctor_id": doctor_id, "slot_start": normalized_start, "llm_provider": llm_result.provider},
        )
        return {
            "id": hold_id,
            "token": token,
            "doctor_id": doctor_id,
            "slot_start": normalized_start,
            "slot_end": slot_end.isoformat(),
            "expires_at": expires_at,
            "pre_visit_summary": llm_result.summary,
            "urgency": llm_result.urgency,
            "llm_provider": llm_result.provider,
        }


def confirm_hold(connection: sqlite3.Connection, *, patient_id: int, hold_id: int) -> dict:
    with transaction(connection):
        cleanup_expired_holds(connection)
        hold = connection.execute(
            """
            SELECT * FROM appointment_holds
            WHERE id = ? AND patient_id = ? AND status = 'held' AND expires_at > ?
            """,
            (hold_id, patient_id, now_iso()),
        ).fetchone()
        if not hold:
            raise AppError("Hold expired or not found", 404, "hold_not_found")
        if has_active_conflict(
            connection,
            hold["doctor_id"],
            hold["slot_start"],
            exclude_hold_id=hold_id,
        ):
            raise AppError("This slot is no longer available", 409, "slot_conflict")

        created_at = now_iso()
        try:
            cursor = connection.execute(
                """
                INSERT INTO appointments (
                    patient_id, doctor_id, slot_start, slot_end, symptoms, pre_visit_summary,
                    pre_visit_urgency, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'booked', ?, ?)
                """,
                (
                    patient_id,
                    hold["doctor_id"],
                    hold["slot_start"],
                    hold["slot_end"],
                    hold["symptoms"],
                    hold["pre_visit_summary"],
                    hold["urgency"],
                    created_at,
                    created_at,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("This slot has just been booked", 409, "slot_conflict") from exc
        appointment_id = int(cursor.lastrowid)
        connection.execute(
            "UPDATE appointment_holds SET status = 'confirmed' WHERE id = ?",
            (hold_id,),
        )
        enqueue_booking_notifications(connection, appointment_id, status="booked")
        audit(
            connection,
            patient_id,
            "confirmed_appointment",
            "appointment",
            str(appointment_id),
            {"hold_id": hold_id},
        )
        return get_appointment(connection, appointment_id)


def cancel_appointment(
    connection: sqlite3.Connection,
    *,
    actor_id: int,
    actor_role: str,
    appointment_id: int,
    reason: str,
) -> dict:
    with transaction(connection):
        appointment = get_appointment(connection, appointment_id)
        if actor_role == "patient" and appointment["patient_id"] != actor_id:
            raise AppError("Patients can only cancel their own appointments", 403, "forbidden")
        if actor_role == "doctor" and appointment["doctor_user_id"] != actor_id:
            raise AppError("Doctors can only cancel their own appointments", 403, "forbidden")
        if appointment["status"] in {"cancelled", "completed"}:
            raise AppError("Appointment cannot be cancelled", 409, "invalid_status")
        connection.execute(
            """
            UPDATE appointments
            SET status = 'cancelled', cancellation_reason = ?, updated_at = ?
            WHERE id = ?
            """,
            (reason.strip() or "Cancelled by user", now_iso(), appointment_id),
        )
        enqueue_booking_notifications(connection, appointment_id, status="cancelled")
        enqueue_calendar_delete(connection, appointment)
        audit(
            connection,
            actor_id,
            "cancelled_appointment",
            "appointment",
            str(appointment_id),
            {"reason": reason},
        )
        return get_appointment(connection, appointment_id)


def reschedule_appointment(
    connection: sqlite3.Connection,
    *,
    actor_id: int,
    actor_role: str,
    appointment_id: int,
    new_slot_start: str,
) -> dict:
    slot_start = parse_slot(new_slot_start)
    with transaction(connection):
        appointment = get_appointment(connection, appointment_id)
        if actor_role == "patient" and appointment["patient_id"] != actor_id:
            raise AppError("Patients can only reschedule their own appointments", 403, "forbidden")
        if actor_role == "doctor" and appointment["doctor_user_id"] != actor_id:
            raise AppError("Doctors can only reschedule their own appointments", 403, "forbidden")
        if appointment["status"] == "completed":
            raise AppError("Completed appointments cannot be rescheduled", 409, "invalid_status")
        doctor = doctor_by_id(connection, appointment["doctor_id"])
        slot_end = validate_slot(connection, doctor, slot_start)
        normalized_start = slot_start.isoformat()
        conflict = connection.execute(
            """
            SELECT id FROM appointments
            WHERE doctor_id = ? AND slot_start = ? AND id <> ? AND status IN ('booked', 'completed')
            """,
            (appointment["doctor_id"], normalized_start, appointment_id),
        ).fetchone()
        if conflict:
            raise AppError("The new slot is already booked", 409, "slot_conflict")
        if has_active_conflict(
            connection,
            appointment["doctor_id"],
            normalized_start,
            exclude_appointment_id=appointment_id,
        ):
            raise AppError("The new slot is currently held", 409, "slot_conflict")
        connection.execute(
            """
            UPDATE appointments
            SET slot_start = ?, slot_end = ?, status = 'booked', cancellation_reason = '', updated_at = ?
            WHERE id = ?
            """,
            (normalized_start, slot_end.isoformat(), now_iso(), appointment_id),
        )
        updated = get_appointment(connection, appointment_id)
        enqueue_booking_notifications(connection, appointment_id, status="rescheduled")
        enqueue_calendar_update(connection, updated)
        audit(
            connection,
            actor_id,
            "rescheduled_appointment",
            "appointment",
            str(appointment_id),
            {"new_slot_start": normalized_start},
        )
        return updated


def add_doctor_leave(
    connection: sqlite3.Connection,
    *,
    actor_id: int,
    doctor_id: int,
    leave_date: str,
    reason: str,
) -> dict:
    day = parse_day(leave_date)
    with transaction(connection):
        doctor_by_id(connection, doctor_id)
        try:
            cursor = connection.execute(
                """
                INSERT INTO doctor_leaves (doctor_id, leave_date, reason, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (doctor_id, day.isoformat(), reason.strip(), now_iso()),
            )
        except sqlite3.IntegrityError:
            raise AppError("Leave already exists for this date", 409, "leave_exists")
        affected = connection.execute(
            """
            SELECT * FROM appointments
            WHERE doctor_id = ? AND date(slot_start) = ? AND status = 'booked'
            """,
            (doctor_id, day.isoformat()),
        ).fetchall()
        for appointment in affected:
            connection.execute(
                """
                UPDATE appointments
                SET status = 'needs_reschedule', cancellation_reason = ?, updated_at = ?
                WHERE id = ?
                """,
                ("Doctor marked unavailable for this date", now_iso(), appointment["id"]),
            )
            full = get_appointment(connection, appointment["id"])
            enqueue_booking_notifications(connection, appointment["id"], status="needs reschedule")
            enqueue_calendar_delete(connection, full)
        audit(
            connection,
            actor_id,
            "created_doctor_leave",
            "doctor_leave",
            str(cursor.lastrowid),
            {"doctor_id": doctor_id, "leave_date": day.isoformat(), "affected": len(affected)},
        )
        return {"id": int(cursor.lastrowid), "affected_appointments": len(affected)}


def submit_visit_notes(
    connection: sqlite3.Connection,
    *,
    doctor_user_id: int,
    appointment_id: int,
    notes: str,
    prescription: str,
    medications: list[dict],
    llm_client: LLMClient,
) -> dict:
    if not notes.strip():
        raise AppError("Clinical notes are required", 400, "notes_required")
    with transaction(connection):
        appointment = get_appointment(connection, appointment_id)
        if appointment["doctor_user_id"] != doctor_user_id:
            raise AppError("Doctors can only update their own visits", 403, "forbidden")
        if appointment["status"] == "cancelled":
            raise AppError("Cancelled appointments cannot be completed", 409, "invalid_status")
        result = llm_client.post_visit_summary(notes, prescription)
        connection.execute(
            """
            UPDATE appointments
            SET post_visit_notes = ?, prescription = ?, post_visit_summary = ?,
                status = 'completed', updated_at = ?
            WHERE id = ?
            """,
            (notes.strip(), prescription.strip(), result.summary, now_iso(), appointment_id),
        )
        connection.execute("DELETE FROM medications WHERE appointment_id = ?", (appointment_id,))
        for item in medications:
            add_medication(connection, appointment_id, appointment["patient_id"], item)
        enqueue_booking_notifications(connection, appointment_id, status="completed")
        audit(
            connection,
            doctor_user_id,
            "submitted_visit_notes",
            "appointment",
            str(appointment_id),
            {"llm_provider": result.provider, "medication_count": len(medications)},
        )
        return get_appointment(connection, appointment_id)


def add_medication(
    connection: sqlite3.Connection,
    appointment_id: int,
    patient_id: int,
    item: dict,
) -> None:
    name = str(item.get("name", "")).strip()
    if not name:
        return
    dosage = str(item.get("dosage", "")).strip() or "As directed"
    frequency = max(1, min(6, int(item.get("frequency_per_day") or 1)))
    duration = max(1, min(180, int(item.get("duration_days") or 1)))
    start_date = str(item.get("start_date") or date.today().isoformat())
    instructions = str(item.get("instructions", "")).strip()
    created_at = now_iso()
    cursor = connection.execute(
        """
        INSERT INTO medications (
            appointment_id, patient_id, name, dosage, frequency_per_day,
            start_date, duration_days, instructions, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (appointment_id, patient_id, name, dosage, frequency, start_date, duration, instructions, created_at),
    )
    medication_id = int(cursor.lastrowid)
    patient = connection.execute("SELECT email, name FROM users WHERE id = ?", (patient_id,)).fetchone()
    for offset in range(duration):
        run_day = date.fromisoformat(start_date) + timedelta(days=offset)
        hours = reminder_hours(frequency)
        for hour in hours:
            run_at = datetime.combine(run_day, time(hour=hour)).isoformat()
            enqueue_job(
                connection,
                job_type="medication_reminder",
                channel="medication",
                recipient_user_id=patient_id,
                appointment_id=appointment_id,
                run_at=run_at,
                payload={
                    "to": patient["email"],
                    "subject": f"Medication reminder: {name}",
                    "body": (
                        f"Hello {patient['name']},\n\n"
                        f"Reminder to take {name} ({dosage}).\n"
                        f"Instructions: {instructions or 'As directed by your doctor.'}\n\n"
                        "CareFlow Clinic"
                    ),
                    "medication_id": medication_id,
                },
            )


def reminder_hours(frequency: int) -> list[int]:
    schedules = {
        1: [9],
        2: [9, 21],
        3: [8, 14, 21],
        4: [8, 12, 18, 22],
        5: [7, 11, 15, 19, 22],
        6: [6, 10, 14, 18, 21, 23],
    }
    return schedules.get(frequency, [9])


def enqueue_booking_notifications(connection: sqlite3.Connection, appointment_id: int, status: str) -> None:
    appointment = get_appointment(connection, appointment_id)
    for audience in ["patient", "doctor"]:
        if audience == "patient":
            to_email = appointment["patient_email"]
            user_id = appointment["patient_id"]
        else:
            to_email = appointment["doctor_email"]
            user_id = appointment["doctor_user_id"]
        payload = booking_email_payload(
            to_email=to_email,
            patient_name=appointment["patient_name"],
            doctor_name=appointment["doctor_name"],
            slot_start=appointment["slot_start"],
            status=status,
            summary=appointment["pre_visit_summary"] if audience == "doctor" else "",
        )
        enqueue_job(
            connection,
            job_type=f"appointment_{status.replace(' ', '_')}",
            channel="email",
            recipient_user_id=user_id,
            appointment_id=appointment_id,
            payload=payload,
        )

    if status in {"booked", "rescheduled"}:
        enqueue_calendar_update(connection, appointment, action="create" if status == "booked" else "update")


def enqueue_calendar_update(
    connection: sqlite3.Connection,
    appointment: dict,
    action: str = "update",
) -> None:
    for audience in ["patient", "doctor"]:
        user_email = appointment["patient_email"] if audience == "patient" else appointment["doctor_email"]
        existing_event = (
            appointment["calendar_patient_event_id"]
            if audience == "patient"
            else appointment["calendar_doctor_event_id"]
        )
        enqueue_job(
            connection,
            job_type=f"calendar_{action}",
            channel="calendar",
            recipient_user_id=appointment["patient_id"] if audience == "patient" else appointment["doctor_user_id"],
            appointment_id=appointment["id"],
            payload={
                "action": action,
                "audience": audience,
                "appointment_id": appointment["id"],
                "event_id": existing_event,
                "title": f"Clinic visit with {appointment['doctor_name']}",
                "description": f"Patient: {appointment['patient_name']}\nStatus: {appointment['status']}",
                "start": appointment["slot_start"],
                "end": appointment["slot_end"],
                "timezone": appointment["doctor_timezone"],
                "attendee_email": user_email,
            },
        )


def enqueue_calendar_delete(connection: sqlite3.Connection, appointment: dict) -> None:
    for audience in ["patient", "doctor"]:
        event_id = (
            appointment["calendar_patient_event_id"]
            if audience == "patient"
            else appointment["calendar_doctor_event_id"]
        )
        enqueue_job(
            connection,
            job_type="calendar_delete",
            channel="calendar",
            recipient_user_id=appointment["patient_id"] if audience == "patient" else appointment["doctor_user_id"],
            appointment_id=appointment["id"],
            payload={
                "action": "delete",
                "audience": audience,
                "appointment_id": appointment["id"],
                "event_id": event_id,
                "start": appointment["slot_start"],
                "end": appointment["slot_end"],
            },
        )


def get_appointment(connection: sqlite3.Connection, appointment_id: int) -> dict:
    row = connection.execute(
        """
        SELECT
            appointments.*,
            patients.name AS patient_name,
            patients.email AS patient_email,
            doctors.id AS doctor_profile_id,
            doctors.timezone AS doctor_timezone,
            doctor_users.id AS doctor_user_id,
            doctor_users.name AS doctor_name,
            doctor_users.email AS doctor_email,
            doctors.specialisation
        FROM appointments
        JOIN users AS patients ON patients.id = appointments.patient_id
        JOIN doctors ON doctors.id = appointments.doctor_id
        JOIN users AS doctor_users ON doctor_users.id = doctors.user_id
        WHERE appointments.id = ?
        """,
        (appointment_id,),
    ).fetchone()
    if not row:
        raise AppError("Appointment not found", 404, "appointment_not_found")
    return dict(row)


def audit(
    connection: sqlite3.Connection,
    actor_user_id: int | None,
    action: str,
    entity_type: str,
    entity_id: str,
    details: dict,
) -> None:
    connection.execute(
        """
        INSERT INTO audit_log (actor_user_id, action, entity_type, entity_id, details_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (actor_user_id, action, entity_type, entity_id, json.dumps(details), now_iso()),
    )
