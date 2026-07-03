# CareFlow Clinic

CareFlow Clinic is a complete Healthcare Appointment and Follow-up Manager built for the Unthinkable selection assignment. It is intentionally dependency-light: Python standard library, SQLite, HTML, CSS, and vanilla JavaScript. The app includes patient, doctor, and admin portals; role-based auth; transactional slot holds; double-booking protection; doctor leave conflict handling; LLM summaries with graceful fallback; retryable email/calendar jobs; medication reminders; and audit logs.

## Quick Start

```bash
python server.py
```

Open `http://127.0.0.1:8000`.

Demo accounts:

| Role | Email | Password |
| --- | --- | --- |
| Admin | `admin@careflow.local` | `Admin@123` |
| Doctor | `meera@careflow.local` | `Doctor@123` |
| Patient | `patient@careflow.local` | `Patient@123` |

The first run creates `data/careflow.db`, mock email logs in `data/logs/email_outbox.jsonl`, and mock calendar `.ics` files in `data/calendar_exports`.

## Project Structure

```text
careflow/
  auth.py             Password hashing and session auth
  booking.py          Slot holds, bookings, leave handling, notes, reminders
  calendar.py         Mock ICS and Google Calendar adapter
  config.py           .env loading and runtime config
  db.py               SQLite schema and seed data
  llm.py              LLM prompts, remote call, safe fallback
  notifications.py    Retryable email/calendar/medication queue
static/
  index.html
  styles.css
  app.js
tests/
  test_booking.py
server.py             HTTP API and static frontend server
SYSTEM_DESIGN.md      Required design write-up
.env.example
```

## Configuration

Copy `.env.example` to `.env` and fill only what you need. The app runs without external services by default.

Email:

- If `SMTP_HOST` is empty, outgoing email is written to `data/logs/email_outbox.jsonl`.
- If SMTP fields are configured, the background worker sends real email with `smtplib`.
- Test SMTP before booking with `python tools/test_email.py`.

Changing demo account names or emails:

- Run the app once so `data/careflow.db` exists.
- Stop the server.
- Run `python tools/update_demo_accounts.py`.
- Restart the server. Passwords stay the same unless changed in code.

LLM:

- If `LLM_API_URL` and `LLM_API_KEY` are set, the app calls an OpenAI-compatible chat completions API.
- If the remote LLM fails or is missing, the booking and visit flow still succeeds using deterministic fallback summaries.

Google Calendar:

1. Create a Google Cloud project.
2. Enable Google Calendar API.
3. Configure OAuth consent.
4. Create OAuth 2.0 client credentials.
5. Generate a refresh token with calendar event scope.
6. Set `CALENDAR_MODE=google`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REFRESH_TOKEN`.

With `CALENDAR_MODE=mock`, every booking/reschedule produces downloadable `.ics` files, and cancellations create deletion tombstones.

## API Docs

All protected endpoints use `Authorization: Bearer <token>`.

| Method | Endpoint | Role | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/auth/register` | Public | Register patient |
| `POST` | `/api/auth/login` | Public | Login and receive token |
| `POST` | `/api/auth/logout` | Any | Delete current session |
| `GET` | `/api/me` | Any | Current user |
| `GET` | `/api/doctors` | Any | Search/list doctors |
| `POST` | `/api/doctors` | Admin | Create doctor profile |
| `PATCH` | `/api/doctors/{id}` | Admin | Update doctor profile |
| `GET` | `/api/doctors/{id}/leaves` | Any | List leave days |
| `POST` | `/api/doctors/{id}/leaves` | Admin | Mark leave and notify affected patients |
| `GET` | `/api/slots?doctor_id=&date=` | Any | Available/held/booked slot grid |
| `POST` | `/api/holds` | Patient | Hold a slot and generate pre-visit summary |
| `POST` | `/api/holds/{id}/confirm` | Patient | Confirm held slot |
| `GET` | `/api/appointments` | Any | Role-filtered appointments |
| `POST` | `/api/appointments/{id}/cancel` | Patient/Doctor/Admin | Cancel appointment |
| `POST` | `/api/appointments/{id}/reschedule` | Patient/Doctor/Admin | Move appointment to a safe slot |
| `POST` | `/api/appointments/{id}/visit-notes` | Doctor | Save notes, prescription, post-visit summary, reminders |
| `GET` | `/api/notifications` | Any | Notification jobs for current role |
| `POST` | `/api/jobs/run` | Admin | Manually process due jobs |
| `GET` | `/api/audit` | Admin | Audit log |
| `GET` | `/api/stats` | Any | Dashboard counts |

## Database Schema

Core tables:

- `users`: role-based accounts for patients, doctors, and admins.
- `sessions`: hashed bearer-token sessions.
- `doctors`: specialisation, working days, hours, slot duration, timezone.
- `doctor_leaves`: leave dates with unique doctor/date protection.
- `appointment_holds`: short-lived slot holds with pre-visit LLM output.
- `appointments`: booked/completed/cancelled/needs_reschedule visits.
- `medications`: prescription reminder source data.
- `notification_jobs`: retryable email, calendar, and medication jobs.
- `audit_log`: important state changes for reviewer visibility.

Important indexes:

- `uq_active_hold_slot`: one active hold per doctor/slot.
- `uq_active_appointment_slot`: one booked/completed appointment per doctor/slot.
- `idx_notification_due`: fast background job polling.

## LLM Prompts

Pre-visit:

```text
Analyse these symptoms and return: urgency level (Low / Medium / High), chief complaint, and three suggested questions for the doctor. Symptoms: <symptoms>
```

Post-visit:

```text
Convert these clinical notes into a patient-friendly summary with medication schedule and follow-up steps: <notes>
```

The code stores summaries in the database and tags fallback summaries when remote LLM configuration is absent.

## Tests

```bash
python -m unittest discover -s tests
```

The tests cover slot conflict prevention, hold confirmation, leave conflict handling, queued notifications, and LLM fallback urgency.

## Submission Notes

- Submit the repository on branch `main`.
- Do not commit `.env`, `data/`, build artifacts, or dependency folders.
- The application is ready for free hosting platforms that support Python processes and persistent SQLite storage.
