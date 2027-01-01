"""Konten, Sitzungen, Einmal-Links und Login-Bremse.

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
    design: str | None = None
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
    fields = {k: row[k] for k in ("id", "name", "role", "stream_key", "design")}
    return User(**{**fields, **overrides})


def create_user(name: str, password: str | None, role: str) -> int:
    """Ohne Passwort kommt man nur über einen Einmal-Link hinein."""
    pw_hash = hash_password(password) if password else ""
    with db.connect() as con:
        return con.execute(
            "INSERT INTO users (name, pw_hash, role, stream_key, created_at) VALUES (?, ?, ?, ?, ?)",
            (name, pw_hash, role, secrets.token_urlsafe(24), time.time()),
        ).lastrowid


def set_password(user_id: int, password: str) -> None:
    """Meldet das Konto überall ab und macht auch die Stream-Adresse ungültig."""
    with db.connect() as con:
        con.execute(
            "UPDATE users SET pw_hash = ?, stream_key = ? WHERE id = ?",
            (hash_password(password), secrets.token_urlsafe(24), user_id),
        )
        con.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        con.execute("DELETE FROM invites WHERE user_id = ?", (user_id,))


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
    stored = row["pw_hash"] if row else ""
    ok = _verify(password, stored or _DUMMY_HASH)
    return _user(row) if stored and ok else None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _add_session(con, user_id: int, days: float, device: str | None = None, app: bool = False) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    con.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    con.execute(
        "INSERT INTO sessions (token_hash, user_id, expires_at, device, last_seen, app) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (_token_hash(token), user_id, now + days * 86400, device, now, app),
    )
    return token


def open_session(user: User) -> str:
    with db.connect() as con:
        return _add_session(con, user.id, config.SESSION_DAYS)


def open_app(user: User, device: str) -> str:
    """Die App bleibt angemeldet wie ein Gerät mit Einmal-Link und lässt sich genauso sperren."""
    with db.connect() as con:
        return _add_session(con, user.id, config.DEVICE_DAYS, device, app=True)


def close_session(token: str) -> None:
    with db.connect() as con:
        con.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def by_session(token: str) -> User | None:
    with db.connect() as con:
        row = con.execute(
            "SELECT u.*, s.token_hash, s.device, s.last_seen, s.app FROM sessions s "
            "JOIN users u ON u.id = s.user_id WHERE s.token_hash = ? AND s.expires_at > ?",
            (_token_hash(token), now := time.time()),
        ).fetchone()
        if not row:
            return None
        if not row["device"]:
            return _user(row)
        if now - row["last_seen"] > 3600:  # nicht bei jeder Anfrage schreiben
            con.execute(
                "UPDATE sessions SET last_seen = ?, expires_at = ? WHERE token_hash = ?",
                (now, now + config.DEVICE_DAYS * 86400, row["token_hash"]),
            )
    return _user(row, role="listener", via="app") if row["app"] else _user(row, via="link")


def create_invite(user_id: int) -> tuple[str, float]:
    """Neuer Einmal-Link. Gespeichert wird nur der Hash, der Link selbst ist später nicht mehr abrufbar."""
    token = secrets.token_urlsafe(24)
    now = time.time()
    expires_at = now + config.INVITE_DAYS * 86400
    with db.connect() as con:
        con.execute("DELETE FROM invites WHERE expires_at < ?", (now,))
        con.execute(
            "INSERT INTO invites (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (_token_hash(token), user_id, now, expires_at),
        )
    return token, expires_at


def invited_name(token: str) -> str | None:
    """Für wen der Link ist, ohne ihn zu verbrauchen."""
    with db.connect() as con:
        row = con.execute(
            "SELECT u.name FROM invites i JOIN users u ON u.id = i.user_id "
            "WHERE i.token_hash = ? AND i.expires_at > ?",
            (_token_hash(token), time.time()),
        ).fetchone()
    return row["name"] if row else None


def redeem_invite(token: str, device: str, app: bool = False) -> str | None:
    """Verbraucht den Link und liefert die Sitzung des Geräts. Beides geschieht zusammen oder gar nicht."""
    with db.connect() as con:
        row = con.execute(
            "DELETE FROM invites WHERE token_hash = ? AND expires_at > ? RETURNING user_id",
            (_token_hash(token), time.time()),
        ).fetchone()
        return _add_session(con, row["user_id"], config.DEVICE_DAYS, device, app) if row else None


# Reihenfolge zählt: Chrome nennt sich auch Safari, Edge nennt sich auch Chrome.
_SYSTEMS = {"iPhone": "iPhone", "iPad": "iPad", "Android": "Android", "Windows": "Windows",
            "Macintosh": "Mac", "CrOS": "Chromebook", "Linux": "Linux"}  # fmt: skip
_BROWSERS = {"Edg": "Edge", "OPR": "Opera", "SamsungBrowser": "Samsung Internet", "Firefox": "Firefox",
             "FxiOS": "Firefox", "CriOS": "Chrome", "Chrome": "Chrome", "Safari": "Safari"}  # fmt: skip


def device_name(user_agent: str) -> str:
    """„Android, Chrome“, damit man seine Geräte in der Liste wiedererkennt."""
    found = [next((name for mark, name in marks.items() if mark in user_agent), None)
             for marks in (_SYSTEMS, _BROWSERS)]  # fmt: skip
    return ", ".join(filter(None, found)) or "Unbekanntes Gerät"


def by_stream_key(key: str) -> User | None:
    with db.connect() as con:
        row = con.execute(
            "SELECT * FROM users WHERE stream_key = ? AND role != 'listener'", (key,)
        ).fetchone()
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
