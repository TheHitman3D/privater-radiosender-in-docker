"""Konten, Sitzungen und Login-Bremse.

Rollen bauen aufeinander auf: listener (hören) < dj (Musik beisteuern) < admin (alles).
"""

import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from . import config, db

RANK = {"listener": 0, "dj": 1, "admin": 2}
_SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}


@dataclass(frozen=True)
class User:
    id: int
    name: str
    role: str
    stream_key: str
    via: str = "session"

    def can(self, role: str) -> bool:
        return RANK[self.role] >= RANK[role]


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT).hex()}"


def _verify(password: str, stored: str) -> bool:
    salt, digest = stored.split("$")
    candidate = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_SCRYPT)
    return hmac.compare_digest(candidate.hex(), digest)


# Damit ein unbekannter Name genauso lange braucht wie ein falsches Passwort.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


def _user(row, **overrides) -> User:
    fields = {k: row[k] for k in ("id", "name", "role", "stream_key")}
    return User(**{**fields, **overrides})


def create_user(name: str, password: str, role: str) -> int:
    with db.connect() as con:
        return con.execute(
            "INSERT INTO users (name, pw_hash, role, stream_key, created_at) VALUES (?, ?, ?, ?, ?)",
            (name, hash_password(password), role, secrets.token_urlsafe(24), time.time()),
        ).lastrowid


def set_password(user_id: int, password: str) -> None:
    """Meldet das Konto überall ab und macht auch die Stream-Adresse ungültig."""
    with db.connect() as con:
        con.execute(
            "UPDATE users SET pw_hash = ?, stream_key = ? WHERE id = ?",
            (hash_password(password), secrets.token_urlsafe(24), user_id),
        )
        con.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def ensure_admin() -> None:
    """Legt beim allerersten Start das Admin-Konto an."""
    with db.connect() as con:
        if con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return
    name = os.environ.get("ADMIN_USER") or "admin"
    password = os.environ.get("ADMIN_PASSWORD")
    generated = not password
    if generated:
        password = secrets.token_urlsafe(12)
    create_user(name, password, "admin")
    print("=" * 60)
    print(f"  Admin-Konto angelegt: {name}")
    if generated:
        print(f"  Passwort:             {password}")
        print("  Bitte nach dem ersten Anmelden unter „Zugänge“ ändern.")
    print("=" * 60, flush=True)


def check_login(name: str, password: str) -> User | None:
    with db.connect() as con:
        row = con.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
    ok = _verify(password, row["pw_hash"] if row else _DUMMY_HASH)
    return _user(row) if row and ok else None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(user: User) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with db.connect() as con:
        con.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        con.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (_token_hash(token), user.id, now + config.SESSION_DAYS * 86400),
        )
    return token


def close_session(token: str) -> None:
    with db.connect() as con:
        con.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def by_session(token: str) -> User | None:
    with db.connect() as con:
        row = con.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ? AND s.expires_at > ?",
            (_token_hash(token), time.time()),
        ).fetchone()
    return _user(row) if row else None


def by_stream_key(key: str) -> User | None:
    with db.connect() as con:
        row = con.execute("SELECT * FROM users WHERE stream_key = ?", (key,)).fetchone()
    return _user(row, role="listener", via="key") if row else None


def by_cert(serial: str) -> User | None:
    """Ein Zertifikat reicht zum Hören. Für alles andere ist zusätzlich das Passwort nötig."""
    with db.connect() as con:
        row = con.execute(
            "SELECT u.* FROM certs c JOIN users u ON u.id = c.user_id WHERE c.serial = ?", (serial,)
        ).fetchone()
    return _user(row, role="listener", via="cert") if row else None


class LoginThrottle:
    """Höchstens `limit` Fehlversuche je Adresse innerhalb von `window` Sekunden."""

    def __init__(self, limit: int = 8, window: float = 300):
        self.limit, self.window = limit, window
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        for ip in list(self._fails):
            fails = self._fails[ip]
            while fails and fails[0] < now - self.window:
                fails.popleft()
            if not fails:
                del self._fails[ip]

    def blocked(self, ip: str) -> bool:
        with self._lock:
            self._prune(time.monotonic())
            return ip in self._fails and len(self._fails[ip]) >= self.limit

    def failed(self, ip: str) -> None:
        with self._lock:
            self._fails[ip].append(time.monotonic())

    def succeeded(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)
