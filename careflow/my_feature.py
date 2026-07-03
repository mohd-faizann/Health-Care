from __future__ import annotations

from .config import Config


def run_feature(payload: dict, config: Config) -> dict:
    name = str(payload.get("name", "friend")).strip() or "friend"
    message = str(payload.get("message", "connected")).strip() or "connected"
    return {
        "ok": True,
        "feature": "my_feature",
        "app": config.app_name,
        "received": {"name": name, "message": message},
        "response": f"Hello {name}! Your feature is now connected to the main app.",
    }
