"""SQLite-Zugriff. Jede Verwendung öffnet eine eigene Verbindung, damit Threads sich nicht stören."""

import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    pw_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('listener', 'dj', 'admin')),
    stream_key TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS certs (
    serial TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('music', 'ad', 'jingle')),
    title TEXT NOT NULL,
    artist TEXT NOT NULL DEFAULT '',
    file TEXT NOT NULL,
    source TEXT NOT NULL UNIQUE,
    duration REAL NOT NULL,
    cue_in REAL NOT NULL,
    cue_out REAL NOT NULL,
    gain_db REAL NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    added_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    added_at REAL NOT NULL,
    last_played REAL,
    play_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    added_by INTEGER REFERENCES users(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS plays (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    artist TEXT NOT NULL,
    started_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@contextmanager
def connect():
    """Transaktion: Commit bei Erfolg, Rollback bei Ausnahme, Verbindung wird immer geschlossen."""
    con = sqlite3.connect(config.DATA_DIR / "radio.db", timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        with con:
            yield con
    finally:
        con.close()


def init() -> None:
    for d in (config.DATA_DIR, config.MEDIA_DIR, config.TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)
    with connect() as con:
        con.execute("PRAGMA journal_mode = WAL")
        con.executescript(SCHEMA)
