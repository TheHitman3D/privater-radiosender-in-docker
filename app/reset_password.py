"""Notausgang: docker compose exec radio python -m app.reset_password admin"""

import secrets
import sys

from . import auth, db


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("Aufruf: python -m app.reset_password <Name>")
    with db.connect() as con:
        row = con.execute("SELECT id, name FROM users WHERE name = ?", (sys.argv[1],)).fetchone()
    if not row:
        sys.exit(f"Kein Konto mit dem Namen „{sys.argv[1]}“.")
    password = secrets.token_urlsafe(12)
    auth.set_password(row["id"], password)
    print(f"Neues Passwort für {row['name']}: {password}")


if __name__ == "__main__":
    main()
