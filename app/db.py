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
    created_at REAL NOT NULL,
    design TEXT  -- selbst ausgesucht; NULL = das Standard-Design aus den Einstellungen
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL,
    device TEXT,     -- nur bei Geräten, die per Einmal-Link oder in der App freigeschaltet wurden
    last_seen REAL,
    app INTEGER NOT NULL DEFAULT 0  -- Android-App: darf nur hören, egal welche Rolle das Konto hat
);
-- Einmal-Links: Jeder schaltet genau ein Gerät frei und wird dabei gelöscht.
CREATE TABLE IF NOT EXISTS invites (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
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
    full_in REAL,  -- Ränder vor dem Kürzen; NULL = ungekürzt
    full_out REAL,
    gain_db REAL NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    added_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    added_at REAL NOT NULL,
    last_played REAL,
    play_count INTEGER NOT NULL DEFAULT 0,
    round_done INTEGER NOT NULL DEFAULT 0  -- in der laufenden Runde schon gespielt, siehe rotation.py
);
CREATE TABLE IF NOT EXISTS queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    added_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    planned INTEGER NOT NULL DEFAULT 0,  -- Spot nach dem laufenden Titel, vor allen Liedern
    front INTEGER NOT NULL DEFAULT 0  -- „Als Nächstes“: je höher, desto früher
);
-- Fester Plan für Ansagen und Werbung: zu einer Uhrzeit oder immer vor oder nach einem bestimmten Lied.
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    rule TEXT NOT NULL CHECK (rule IN ('time', 'before', 'after')),
    time TEXT,      -- HH:MM, Uhr des Servers
    days TEXT,      -- Wochentage wie „0126“ (0 = Montag)
    date TEXT,      -- JJJJ-MM-TT statt der Wochentage, wenn es nur einmal laufen soll
    mode TEXT CHECK (mode IN ('over', 'now', 'next')),
    song_id INTEGER REFERENCES tracks(id) ON DELETE CASCADE  -- bei before und after
);
-- Feste Auswahl an Liedern, die zu einer Uhrzeit statt des Zufallsprogramms läuft, siehe sets.py
CREATE TABLE IF NOT EXISTS sets (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    time TEXT,      -- wie bei schedules; ohne Uhrzeit läuft das Set nur auf Knopfdruck
    days TEXT,
    date TEXT,
    until TEXT,     -- HH:MM; ohne until und minutes läuft jedes Lied genau einmal
    minutes INTEGER,  -- Dauer statt einer Endzeit
    mode TEXT NOT NULL CHECK (mode IN ('now', 'next')),
    shuffle INTEGER NOT NULL,
    intro_id INTEGER REFERENCES tracks(id) ON DELETE SET NULL,  -- Ansage, mit der das Set beginnt
    pure INTEGER NOT NULL DEFAULT 0,       -- so lange keine Werbung und Ansagen aus der Rotation
    intro_due INTEGER NOT NULL DEFAULT 0,  -- die Ansage kommt noch
    handled REAL,        -- letzter Termin, der schon gestartet oder ausgelassen wurde
    running_since REAL,  -- NULL = läuft gerade nicht
    ends_at REAL
);
CREATE TABLE IF NOT EXISTS set_tracks (
    set_id INTEGER NOT NULL REFERENCES sets(id) ON DELETE CASCADE,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,  -- im laufenden Durchgang schon gespielt
    PRIMARY KEY (set_id, track_id)
);
-- Klang-Fingerabdrücke zum Erkennen doppelter Lieder
CREATE TABLE IF NOT EXISTS fingerprints (
    track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    data BLOB NOT NULL
);
-- Geprüft und für gut befunden: zwei Titel, die beide bleiben sollen, oder (a = b) ein Name, der so stimmt
CREATE TABLE IF NOT EXISTS reviewed (
    a INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    b INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    PRIMARY KEY (a, b)
);
CREATE TABLE IF NOT EXISTS wishes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    artist TEXT NOT NULL,
    title TEXT NOT NULL,
    video TEXT NOT NULL DEFAULT '',  -- YouTube-ID, falls ein Link dabei war
    state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'loading', 'accepted', 'declined')),
    error TEXT NOT NULL DEFAULT '',  -- warum die letzte Annahme gescheitert ist
    created_at REAL NOT NULL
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


def _columns(con, table: str) -> set[str]:
    return {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}


def init() -> None:
    for d in (config.DATA_DIR, config.MEDIA_DIR, config.TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)
    with connect() as con:
        con.execute("PRAGMA journal_mode = WAL")
        if "before_id" in _columns(con, "schedules"):
            # „Nach einem Lied“ gab es noch nicht. Die Liste erlaubter Werte kann SQLite nur mit einer neuen
            # Tabelle ändern; alles in einer Transaktion, damit kein Termin verloren geht.
            con.executescript(
                f"BEGIN; ALTER TABLE schedules RENAME TO old_schedules; {SCHEMA}"
                "INSERT INTO schedules (id, track_id, rule, time, days, date, mode, song_id) "
                "SELECT id, track_id, rule, time, days, date, mode, before_id FROM old_schedules; "
                "DROP TABLE old_schedules; COMMIT;"
            )
        con.executescript(SCHEMA)
        # Spalten, die älteren Datenbanken noch fehlen
        for table, column, kind in (
            ("users", "design", "TEXT"),
            ("tracks", "full_in", "REAL"),
            ("tracks", "full_out", "REAL"),
            ("tracks", "round_done", "INTEGER NOT NULL DEFAULT 0"),
            ("queue", "planned", "INTEGER NOT NULL DEFAULT 0"),
            ("queue", "front", "INTEGER NOT NULL DEFAULT 0"),
            ("sets", "minutes", "INTEGER"),
            ("sets", "intro_id", "INTEGER REFERENCES tracks(id) ON DELETE SET NULL"),
            ("sets", "pure", "INTEGER NOT NULL DEFAULT 0"),
            ("sets", "intro_due", "INTEGER NOT NULL DEFAULT 0"),
            ("sessions", "device", "TEXT"),
            ("sessions", "last_seen", "REAL"),
            ("sessions", "app", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if column not in _columns(con, table):
                con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
