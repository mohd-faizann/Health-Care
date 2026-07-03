from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .config import Config


def _ics_escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(",", "\\,")
        .replace(";", "\\;")
        .replace("\n", "\\n")
    )


def _calendar_datetime(value: str) -> str:
    return re.sub(r"[-:]", "", value.replace("Z", "")) + "Z"


def _utc_now_text() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None).isoformat()


class CalendarService:
    def __init__(self, config: Config):
        self.config = config
        self.export_dir = config.data_dir / "calendar_exports"
        self.export_dir.mkdir(parents=True, exist_ok=True)

    def create_event(self, payload: dict) -> str:
        if self.config.calendar_mode == "google":
            return self._create_google_event(payload)
        return self._create_mock_event(payload)

    def update_event(self, payload: dict) -> str:
        if self.config.calendar_mode == "google" and payload.get("event_id"):
            return self._update_google_event(payload)
        return self._create_mock_event(payload)

    def delete_event(self, payload: dict) -> str:
        if self.config.calendar_mode == "google" and payload.get("event_id"):
            self._delete_google_event(payload)
        event_id = str(payload.get("event_id") or "mock-delete")
        tombstone = self.export_dir / f"{safe_filename(event_id)}.deleted.txt"
        tombstone.write_text(
            f"Deleted calendar event {event_id} at {_utc_now_text()}Z\n",
            encoding="utf-8",
        )
        return event_id

    def _create_mock_event(self, payload: dict) -> str:
        event_id = "mock-" + safe_filename(
            f"{payload.get('appointment_id', 'event')}-{payload.get('audience', 'user')}-{payload.get('start')}"
        )
        path = self.export_dir / f"{event_id}.ics"
        title = payload.get("title", "Clinic appointment")
        description = payload.get("description", "")
        start = payload.get("start", "")
        end = payload.get("end", "")
        ics = "\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "PRODID:-//CareFlow Clinic//Appointment//EN",
                "BEGIN:VEVENT",
                f"UID:{event_id}@careflow.local",
                f"DTSTAMP:{_calendar_datetime(_utc_now_text())}",
                f"DTSTART:{_calendar_datetime(start)}",
                f"DTEND:{_calendar_datetime(end)}",
                f"SUMMARY:{_ics_escape(title)}",
                f"DESCRIPTION:{_ics_escape(description)}",
                "END:VEVENT",
                "END:VCALENDAR",
                "",
            ]
        )
        path.write_text(ics, encoding="utf-8")
        return event_id

    def _access_token(self) -> str:
        if not (
            self.config.google_client_id
            and self.config.google_client_secret
            and self.config.google_refresh_token
        ):
            raise RuntimeError("Google Calendar credentials are incomplete")

        data = urllib.parse.urlencode(
            {
                "client_id": self.config.google_client_id,
                "client_secret": self.config.google_client_secret,
                "refresh_token": self.config.google_refresh_token,
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            "https://oauth2.googleapis.com/token",
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            token_body = json.loads(response.read().decode("utf-8"))
        token = token_body.get("access_token")
        if not token:
            raise RuntimeError("Google did not return an access token")
        return token

    def _google_headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._access_token()}",
            "Content-Type": "application/json",
        }

    def _google_event_body(self, payload: dict) -> dict:
        return {
            "summary": payload.get("title", "Clinic appointment"),
            "description": payload.get("description", ""),
            "start": {"dateTime": payload["start"], "timeZone": payload.get("timezone", "Asia/Kolkata")},
            "end": {"dateTime": payload["end"], "timeZone": payload.get("timezone", "Asia/Kolkata")},
            "attendees": [{"email": payload["attendee_email"]}] if payload.get("attendee_email") else [],
        }

    def _create_google_event(self, payload: dict) -> str:
        body = self._google_event_body(payload)
        request = urllib.request.Request(
            "https://www.googleapis.com/calendar/v3/calendars/primary/events?sendUpdates=all",
            data=json.dumps(body).encode("utf-8"),
            headers=self._google_headers(),
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            event = json.loads(response.read().decode("utf-8"))
        return str(event.get("id") or "")

    def _update_google_event(self, payload: dict) -> str:
        body = self._google_event_body(payload)
        event_id = urllib.parse.quote(payload["event_id"], safe="")
        request = urllib.request.Request(
            f"https://www.googleapis.com/calendar/v3/calendars/primary/events/{event_id}?sendUpdates=all",
            data=json.dumps(body).encode("utf-8"),
            headers=self._google_headers(),
            method="PUT",
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            event = json.loads(response.read().decode("utf-8"))
        return str(event.get("id") or payload["event_id"])

    def _delete_google_event(self, payload: dict) -> None:
        event_id = urllib.parse.quote(payload["event_id"], safe="")
        request = urllib.request.Request(
            f"https://www.googleapis.com/calendar/v3/calendars/primary/events/{event_id}?sendUpdates=all",
            headers=self._google_headers(),
            method="DELETE",
        )
        urllib.request.urlopen(request, timeout=20).close()


def safe_filename(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-")
    return safe[:120] or "event"
