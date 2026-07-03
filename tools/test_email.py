from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from careflow.config import get_config
from careflow.db import init_db
from careflow.notifications import EmailService


def main() -> None:
    to_email = input("Send test email to: ").strip()
    if "@" not in to_email:
        print("Please enter a valid email address.")
        return

    config = get_config()
    init_db(config)
    mode = EmailService(config).send(
        to_email,
        "CareFlow SMTP test",
        (
            "Hello,\n\n"
            "This is a test email from CareFlow Clinic. "
            "If you received this, SMTP is configured correctly.\n\n"
            "CareFlow Clinic"
        ),
    )
    if mode == "smtp":
        print("SMTP email sent. Check inbox and spam folder.")
    else:
        print("SMTP is not configured. Test email was written to data/logs/email_outbox.jsonl.")


if __name__ == "__main__":
    main()

