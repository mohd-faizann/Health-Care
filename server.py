from __future__ import annotations

import json
import mimetypes
import re
import sqlite3
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from careflow.auth import create_session, delete_session, public_user, user_for_token, verify_password
from careflow.auth import hash_password
from careflow.booking import (
    AppError,
    add_doctor_leave,
    audit,
    cancel_appointment,
    confirm_hold,
    create_hold,
    generate_slots,
    reschedule_appointment,
    submit_visit_notes,
)
from careflow.config import BASE_DIR, Config, get_config
from careflow.db import connect, init_db, now_iso, transaction
from careflow.llm import LLMClient
from careflow.my_feature import run_feature
from careflow.notifications import NotificationWorker


STATIC_DIR = BASE_DIR / "static"


class CareFlowHandler(BaseHTTPRequestHandler):
    config: Config
    llm_client: LLMClient
    worker: NotificationWorker

    server_version = "CareFlowClinic/1.0"

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._common_headers()
        self.end_headers()

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def log_message(self, format: str, *args: object) -> None:
        print(f"[{now_iso()}] {self.address_string()} {format % args}")

    def _handle(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            if path.startswith("/api"):
                self._route_api(method, path, query)
            else:
                self._serve_static(path)
        except AppError as exc:
            self._json({"error": exc.message, "code": exc.code}, status=exc.status)
        except json.JSONDecodeError:
            self._json({"error": "Invalid JSON body", "code": "invalid_json"}, status=400)
        except Exception as exc:
            self._json(
                {"error": "Unexpected server error", "code": "server_error", "detail": str(exc)},
                status=500,
            )

    def _route_api(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        if method == "GET" and path == "/api/health":
            self._json({"status": "ok", "time": now_iso(), "app": self.config.app_name})
            return

        if method == "GET" and path == "/api/demo-accounts":
            self._demo_accounts()
            return

        if method == "POST" and path == "/api/my-feature":
            self._my_feature()
            return

        if method == "POST" and path == "/api/auth/register":
            self._register_patient()
            return

        if method == "POST" and path == "/api/auth/login":
            self._login()
            return

        if method == "POST" and path == "/api/auth/logout":
            token = self._token()
            if token:
                with connect(self.config) as connection:
                    delete_session(connection, token)
            self._json({"ok": True})
            return

        if method == "GET" and path == "/api/me":
            user = self._require_user()
            self._json({"user": public_user(user)})
            return

        if method == "GET" and path == "/api/doctors":
            self._list_doctors(query)
            return

        if method == "POST" and path == "/api/doctors":
            self._create_doctor()
            return

        match = re.fullmatch(r"/api/doctors/(\d+)", path)
        if match and method == "PATCH":
            self._update_doctor(int(match.group(1)))
            return

        match = re.fullmatch(r"/api/doctors/(\d+)/leaves", path)
        if match and method == "GET":
            self._doctor_leaves(int(match.group(1)))
            return
        if match and method == "POST":
            self._add_leave(int(match.group(1)))
            return

        if method == "GET" and path == "/api/slots":
            self._slots(query)
            return

        if method == "POST" and path == "/api/holds":
            self._create_hold()
            return

        match = re.fullmatch(r"/api/holds/(\d+)/confirm", path)
        if match and method == "POST":
            self._confirm_hold(int(match.group(1)))
            return

        if method == "GET" and path == "/api/appointments":
            self._appointments()
            return

        match = re.fullmatch(r"/api/appointments/(\d+)/cancel", path)
        if match and method == "POST":
            self._cancel_appointment(int(match.group(1)))
            return

        match = re.fullmatch(r"/api/appointments/(\d+)/reschedule", path)
        if match and method == "POST":
            self._reschedule_appointment(int(match.group(1)))
            return

        match = re.fullmatch(r"/api/appointments/(\d+)/visit-notes", path)
        if match and method == "POST":
            self._visit_notes(int(match.group(1)))
            return

        if method == "GET" and path == "/api/notifications":
            self._notifications()
            return

        if method == "GET" and path == "/api/audit":
            self._audit()
            return

        if method == "GET" and path == "/api/stats":
            self._stats()
            return

        if method == "POST" and path == "/api/jobs/run":
            user = self._require_role("admin")
            processed = self.worker.process_due_jobs()
            with connect(self.config) as connection:
                audit(connection, user["id"], "ran_jobs_manually", "notification_jobs", "*", {"count": processed})
            self._json({"processed": processed})
            return

        raise AppError("Route not found", 404, "route_not_found")

    def _register_patient(self) -> None:
        body = self._body()
        name = str(body.get("name", "")).strip()
        email = str(body.get("email", "")).strip().lower()
        password = str(body.get("password", ""))
        if not name or "@" not in email or len(password) < 8:
            raise AppError("Name, valid email, and 8 character password are required", 400, "invalid_signup")
        created_at = now_iso()
        with connect(self.config) as connection:
            try:
                with transaction(connection):
                    cursor = connection.execute(
                        """
                        INSERT INTO users (name, email, password_hash, role, created_at)
                        VALUES (?, ?, ?, 'patient', ?)
                        """,
                        (name, email, hash_password(password), created_at),
                    )
                    token = create_session(connection, int(cursor.lastrowid))
            except sqlite3.IntegrityError as exc:
                raise AppError("Email is already registered", 409, "email_exists") from exc
            user = user_for_token(connection, token)
        self._json({"token": token, "user": public_user(user)}, status=201)

    def _login(self) -> None:
        body = self._body()
        email = str(body.get("email", "")).strip().lower()
        password = str(body.get("password", ""))
        with connect(self.config) as connection:
            row = connection.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if not row or not verify_password(password, row["password_hash"]):
                raise AppError("Invalid email or password", 401, "invalid_login")
            with transaction(connection):
                token = create_session(connection, row["id"])
            user = user_for_token(connection, token)
        self._json({"token": token, "user": public_user(user)})

    def _my_feature(self) -> None:
        body = self._body()
        result = run_feature(body, self.config)
        self._json(result)

    def _demo_accounts(self) -> None:
        accounts = []
        password_by_role = {
            "admin": "Admin@123",
            "doctor": "Doctor@123",
            "patient": "Patient@123",
        }
        with connect(self.config) as connection:
            for role in ["admin", "doctor", "patient"]:
                row = connection.execute(
                    """
                    SELECT id, name, email, role
                    FROM users
                    WHERE role = ?
                    ORDER BY id
                    LIMIT 1
                    """,
                    (role,),
                ).fetchone()
                if row:
                    account = public_user(row)
                    account["password"] = password_by_role[role]
                    accounts.append(account)
        self._json({"accounts": accounts})

    def _list_doctors(self, query: dict[str, list[str]]) -> None:
        specialisation = (query.get("specialisation") or [""])[0].strip()
        sql = """
            SELECT doctors.*, users.name, users.email
            FROM doctors
            JOIN users ON users.id = doctors.user_id
        """
        params: list[object] = []
        if specialisation:
            sql += " WHERE lower(doctors.specialisation) LIKE ?"
            params.append(f"%{specialisation.lower()}%")
        sql += " ORDER BY doctors.specialisation, users.name"
        with connect(self.config) as connection:
            doctors = [dict(row) for row in connection.execute(sql, params).fetchall()]
        self._json({"doctors": doctors})

    def _create_doctor(self) -> None:
        user = self._require_role("admin")
        body = self._body()
        name = str(body.get("name", "")).strip()
        email = str(body.get("email", "")).strip().lower()
        password = str(body.get("password", "Doctor@123"))
        specialisation = str(body.get("specialisation", "")).strip()
        if not name or "@" not in email or not specialisation:
            raise AppError("Doctor name, email, and specialisation are required", 400, "invalid_doctor")
        now = now_iso()
        with connect(self.config) as connection:
            try:
                with transaction(connection):
                    cursor = connection.execute(
                        """
                        INSERT INTO users (name, email, password_hash, role, created_at)
                        VALUES (?, ?, ?, 'doctor', ?)
                        """,
                        (name, email, hash_password(password), now),
                    )
                    doctor_user_id = int(cursor.lastrowid)
                    doctor_cursor = connection.execute(
                        """
                        INSERT INTO doctors (
                            user_id, specialisation, bio, working_days, work_start, work_end,
                            slot_duration_minutes, timezone, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doctor_user_id,
                            specialisation,
                            str(body.get("bio", "")).strip(),
                            json.dumps(body.get("working_days") or [0, 1, 2, 3, 4]),
                            str(body.get("work_start", "09:00")),
                            str(body.get("work_end", "17:00")),
                            int(body.get("slot_duration_minutes") or 30),
                            str(body.get("timezone", "Asia/Kolkata")),
                            now,
                            now,
                        ),
                    )
                    audit(
                        connection,
                        user["id"],
                        "created_doctor",
                        "doctor",
                        str(doctor_cursor.lastrowid),
                        {"email": email, "specialisation": specialisation},
                    )
            except sqlite3.IntegrityError as exc:
                raise AppError("Doctor email already exists", 409, "email_exists") from exc
        self._json({"ok": True}, status=201)

    def _update_doctor(self, doctor_id: int) -> None:
        user = self._require_role("admin")
        body = self._body()
        fields = {
            "specialisation": body.get("specialisation"),
            "bio": body.get("bio"),
            "working_days": json.dumps(body["working_days"]) if "working_days" in body else None,
            "work_start": body.get("work_start"),
            "work_end": body.get("work_end"),
            "slot_duration_minutes": body.get("slot_duration_minutes"),
            "timezone": body.get("timezone"),
        }
        updates = [f"{key} = ?" for key, value in fields.items() if value is not None]
        values = [value for value in fields.values() if value is not None]
        if not updates:
            raise AppError("No doctor fields to update", 400, "empty_update")
        updates.append("updated_at = ?")
        values.append(now_iso())
        values.append(doctor_id)
        with connect(self.config) as connection:
            with transaction(connection):
                cursor = connection.execute(
                    f"UPDATE doctors SET {', '.join(updates)} WHERE id = ?",
                    values,
                )
                if cursor.rowcount == 0:
                    raise AppError("Doctor not found", 404, "doctor_not_found")
                audit(connection, user["id"], "updated_doctor", "doctor", str(doctor_id), body)
        self._json({"ok": True})

    def _doctor_leaves(self, doctor_id: int) -> None:
        self._require_user()
        with connect(self.config) as connection:
            rows = connection.execute(
                "SELECT * FROM doctor_leaves WHERE doctor_id = ? ORDER BY leave_date DESC",
                (doctor_id,),
            ).fetchall()
        self._json({"leaves": [dict(row) for row in rows]})

    def _add_leave(self, doctor_id: int) -> None:
        user = self._require_role("admin")
        body = self._body()
        with connect(self.config) as connection:
            result = add_doctor_leave(
                connection,
                actor_id=user["id"],
                doctor_id=doctor_id,
                leave_date=str(body.get("leave_date", "")),
                reason=str(body.get("reason", "")),
            )
        self._json(result, status=201)

    def _slots(self, query: dict[str, list[str]]) -> None:
        self._require_user()
        doctor_id = int((query.get("doctor_id") or ["0"])[0])
        day = (query.get("date") or [""])[0]
        with connect(self.config) as connection:
            slots = generate_slots(connection, doctor_id, day)
        self._json({"slots": slots})

    def _create_hold(self) -> None:
        user = self._require_role("patient")
        body = self._body()
        with connect(self.config) as connection:
            hold = create_hold(
                connection,
                patient_id=user["id"],
                doctor_id=int(body.get("doctor_id") or 0),
                slot_start_text=str(body.get("slot_start", "")),
                symptoms=str(body.get("symptoms", "")),
                hold_minutes=self.config.hold_minutes,
                llm_client=self.llm_client,
            )
        self._json({"hold": hold}, status=201)

    def _confirm_hold(self, hold_id: int) -> None:
        user = self._require_role("patient")
        with connect(self.config) as connection:
            appointment = confirm_hold(connection, patient_id=user["id"], hold_id=hold_id)
        self._json({"appointment": appointment}, status=201)

    def _appointments(self) -> None:
        user = self._require_user()
        with connect(self.config) as connection:
            rows = self._appointment_rows(connection, user)
            appointments = [dict(row) for row in rows]
            for appointment in appointments:
                appointment["medications"] = [
                    dict(row)
                    for row in connection.execute(
                        "SELECT * FROM medications WHERE appointment_id = ? ORDER BY id",
                        (appointment["id"],),
                    )
                ]
        self._json({"appointments": appointments})

    def _cancel_appointment(self, appointment_id: int) -> None:
        user = self._require_user()
        body = self._body()
        with connect(self.config) as connection:
            appointment = cancel_appointment(
                connection,
                actor_id=user["id"],
                actor_role=user["role"],
                appointment_id=appointment_id,
                reason=str(body.get("reason", "")),
            )
        self._json({"appointment": appointment})

    def _reschedule_appointment(self, appointment_id: int) -> None:
        user = self._require_user()
        body = self._body()
        with connect(self.config) as connection:
            appointment = reschedule_appointment(
                connection,
                actor_id=user["id"],
                actor_role=user["role"],
                appointment_id=appointment_id,
                new_slot_start=str(body.get("slot_start", "")),
            )
        self._json({"appointment": appointment})

    def _visit_notes(self, appointment_id: int) -> None:
        user = self._require_role("doctor")
        body = self._body()
        with connect(self.config) as connection:
            appointment = submit_visit_notes(
                connection,
                doctor_user_id=user["id"],
                appointment_id=appointment_id,
                notes=str(body.get("notes", "")),
                prescription=str(body.get("prescription", "")),
                medications=list(body.get("medications") or []),
                llm_client=self.llm_client,
            )
        self._json({"appointment": appointment})

    def _notifications(self) -> None:
        user = self._require_user()
        with connect(self.config) as connection:
            if user["role"] == "admin":
                rows = connection.execute(
                    "SELECT * FROM notification_jobs ORDER BY id DESC LIMIT 80"
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM notification_jobs
                    WHERE recipient_user_id = ?
                    ORDER BY id DESC LIMIT 50
                    """,
                    (user["id"],),
                ).fetchall()
        self._json({"jobs": [dict(row) for row in rows]})

    def _audit(self) -> None:
        self._require_role("admin")
        with connect(self.config) as connection:
            rows = connection.execute(
                """
                SELECT audit_log.*, users.name AS actor_name
                FROM audit_log
                LEFT JOIN users ON users.id = audit_log.actor_user_id
                ORDER BY audit_log.id DESC LIMIT 80
                """
            ).fetchall()
        self._json({"audit": [dict(row) for row in rows]})

    def _stats(self) -> None:
        user = self._require_user()
        with connect(self.config) as connection:
            if user["role"] == "doctor":
                doctor = connection.execute("SELECT id FROM doctors WHERE user_id = ?", (user["id"],)).fetchone()
                doctor_filter = "WHERE doctor_id = ?" if doctor else "WHERE 1 = 0"
                params = (doctor["id"],) if doctor else ()
                appointment_count = connection.execute(
                    f"SELECT COUNT(*) AS count FROM appointments {doctor_filter}", params
                ).fetchone()["count"]
            elif user["role"] == "patient":
                appointment_count = connection.execute(
                    "SELECT COUNT(*) AS count FROM appointments WHERE patient_id = ?", (user["id"],)
                ).fetchone()["count"]
            else:
                appointment_count = connection.execute(
                    "SELECT COUNT(*) AS count FROM appointments"
                ).fetchone()["count"]
            pending_jobs = connection.execute(
                "SELECT COUNT(*) AS count FROM notification_jobs WHERE status = 'pending'"
            ).fetchone()["count"]
            doctors = connection.execute("SELECT COUNT(*) AS count FROM doctors").fetchone()["count"]
        self._json({"appointments": appointment_count, "pending_jobs": pending_jobs, "doctors": doctors})

    def _appointment_rows(self, connection: sqlite3.Connection, user: sqlite3.Row) -> list[sqlite3.Row]:
        sql = """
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
        """
        params: list[object] = []
        if user["role"] == "patient":
            sql += " WHERE appointments.patient_id = ?"
            params.append(user["id"])
        elif user["role"] == "doctor":
            sql += " WHERE doctors.user_id = ?"
            params.append(user["id"])
        sql += " ORDER BY appointments.slot_start DESC"
        return connection.execute(sql, params).fetchall()

    def _serve_static(self, path: str) -> None:
        if path == "/":
            file_path = STATIC_DIR / "index.html"
        else:
            file_path = (STATIC_DIR / path.lstrip("/")).resolve()
            if STATIC_DIR.resolve() not in file_path.parents and file_path != STATIC_DIR.resolve():
                self.send_error(403)
                return
        if not file_path.exists() or not file_path.is_file():
            self.send_error(404)
            return
        content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        data = file_path.read_bytes()
        self.send_response(200)
        self._common_headers(content_type=content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _require_user(self) -> sqlite3.Row:
        token = self._token()
        with connect(self.config) as connection:
            user = user_for_token(connection, token)
        if not user:
            raise AppError("Authentication required", 401, "auth_required")
        return user

    def _require_role(self, role: str) -> sqlite3.Row:
        user = self._require_user()
        if user["role"] != role:
            raise AppError(f"{role.title()} role required", 403, "forbidden")
        return user

    def _token(self) -> str:
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth.split(" ", 1)[1].strip()
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            key, _, value = part.strip().partition("=")
            if key == "cf_session":
                return value
        return ""

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw or "{}")

    def _json(self, payload: dict, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._common_headers()
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _common_headers(self, content_type: str = "application/json; charset=utf-8") -> None:
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, OPTIONS")


def worker_loop(worker: NotificationWorker, stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            worker.process_due_jobs()
        except Exception as exc:
            print(f"[{now_iso()}] worker error: {exc}")
        stop_event.wait(15)


def run() -> None:
    config = get_config()
    init_db(config)
    worker = NotificationWorker(config)
    CareFlowHandler.config = config
    CareFlowHandler.llm_client = LLMClient(config)
    CareFlowHandler.worker = worker
    stop_event = threading.Event()
    if config.worker_enabled:
        thread = threading.Thread(target=worker_loop, args=(worker, stop_event), daemon=True)
        thread.start()
    server = ThreadingHTTPServer((config.host, config.port), CareFlowHandler)
    print(f"CareFlow Clinic running at http://{config.host}:{config.port}")
    print("Demo logins: admin@careflow.local/Admin@123, meera@careflow.local/Doctor@123, patient@careflow.local/Patient@123")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping CareFlow Clinic...")
    finally:
        stop_event.set()
        server.server_close()


if __name__ == "__main__":
    run()
