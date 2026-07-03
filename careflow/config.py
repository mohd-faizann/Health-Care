from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path | None = None) -> None:
    env_path = path or BASE_DIR / ".env"
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    app_name: str
    host: str
    port: int
    data_dir: Path
    database_path: Path
    worker_enabled: bool
    hold_minutes: int

    llm_api_url: str
    llm_api_key: str
    llm_model: str

    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from: str
    smtp_tls: bool

    calendar_mode: str
    google_client_id: str
    google_client_secret: str
    google_refresh_token: str


def get_config() -> Config:
    load_dotenv()
    data_dir = Path(os.getenv("DATA_DIR", BASE_DIR / "data")).resolve()
    return Config(
        app_name=os.getenv("APP_NAME", "CareFlow Clinic"),
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        data_dir=data_dir,
        database_path=Path(os.getenv("DATABASE_PATH", data_dir / "careflow.db")).resolve(),
        worker_enabled=env_bool("WORKER_ENABLED", True),
        hold_minutes=int(os.getenv("HOLD_MINUTES", "5")),
        llm_api_url=os.getenv("LLM_API_URL", ""),
        llm_api_key=os.getenv("LLM_API_KEY", ""),
        llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini"),
        smtp_host=os.getenv("SMTP_HOST", ""),
        smtp_port=int(os.getenv("SMTP_PORT", "587")),
        smtp_user=os.getenv("SMTP_USER", ""),
        smtp_password=os.getenv("SMTP_PASSWORD", ""),
        smtp_from=os.getenv("SMTP_FROM", "noreply@careflow.local"),
        smtp_tls=env_bool("SMTP_TLS", True),
        calendar_mode=os.getenv("CALENDAR_MODE", "mock").lower(),
        google_client_id=os.getenv("GOOGLE_CLIENT_ID", ""),
        google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET", ""),
        google_refresh_token=os.getenv("GOOGLE_REFRESH_TOKEN", ""),
    )

