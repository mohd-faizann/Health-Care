from __future__ import annotations

import sqlite3
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "careflow.db"


DEMO_ACCOUNTS = [
    {
        "role": "Admin",
        "current_email": "admin@careflow.local",
        "default_name": "Aarav Admin",
    },
    {
        "role": "Doctor",
        "current_email": "meera@careflow.local",
        "default_name": "Dr. Meera Sharma",
    },
    {
        "role": "Patient",
        "current_email": "patient@careflow.local",
        "default_name": "Nisha Patient",
    },
]


def prompt(label: str, default: str) -> str:
    value = input(f"{label} [{default}]: ").strip()
    return value or default


def main() -> None:
    if not DB_PATH.exists():
        print("Database not found. Run `python server.py` once first, then stop the server.")
        return

    print("Update demo account names and emails.")
    print("Press Enter to keep the current/default value.\n")

    with sqlite3.connect(DB_PATH) as connection:
        connection.row_factory = sqlite3.Row
        for account in DEMO_ACCOUNTS:
            row = connection.execute(
                "SELECT name, email FROM users WHERE email = ?",
                (account["current_email"],),
            ).fetchone()
            if not row:
                row = connection.execute(
                    "SELECT name, email FROM users WHERE role = ? ORDER BY id LIMIT 1",
                    (account["role"].lower(),),
                ).fetchone()
            if not row:
                print(f"Skipping {account['role']}: no matching account found.")
                continue

            print(f"{account['role']} account")
            new_name = prompt("  Name", row["name"] or account["default_name"])
            new_email = prompt("  Email", row["email"])
            connection.execute(
                "UPDATE users SET name = ?, email = ? WHERE email = ?",
                (new_name, new_email, row["email"]),
            )
            account["current_email"] = new_email
            print()

    print("Done. Restart `python server.py` and log in with the updated emails.")
    print("Passwords stay the same unless you change them in code:")
    print("  Admin: Admin@123")
    print("  Doctor: Doctor@123")
    print("  Patient: Patient@123")


if __name__ == "__main__":
    main()

